"""Host and Origin checks, bearer token, launch codes, cookie logins, CSRF, response headers, client paths."""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http.cookies import CookieError, SimpleCookie
from pathlib import Path, PureWindowsPath
from typing import Any

from copperlint.daemon.errors import ServiceError

LAUNCH_CODE_TTL_S = 20.0
"""A code the daemon put in a browser it opened itself: the browser redeems it within seconds."""
CONSOLE_CODE_TTL_S = 60.0
"""A code printed on the daemon's own console (``serve --launch-url-on-console``): a person copies it."""
WINDOW_LINK_TTL_S = 120.0
"""A code an open window made for another browser: a person copies it there."""
MAX_LAUNCH_CODES = 8
MAX_LOGINS = 16
MAX_BODY = 1024 * 1024
MAX_FILE_BYTES = 256 * 1024 * 1024
CSRF_HEADER = "X-Copperlint-CSRF"

ORIGIN_DAEMON = "daemon-opened"
ORIGIN_LINK = "window-link"
ORIGIN_CONSOLE = "console"
CODE_TTL_S = {
    ORIGIN_DAEMON: LAUNCH_CODE_TTL_S,
    ORIGIN_CONSOLE: CONSOLE_CODE_TTL_S,
    ORIGIN_LINK: WINDOW_LINK_TTL_S,
}

WINDOW_MIN_GAP_S = 2.0
WINDOW_PER_MINUTE = 6

HTML_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; object-src 'none'"
)
SVG_CSP = "default-src 'none'; style-src 'unsafe-inline'"
FIXED_HEADERS: tuple[tuple[str, str], ...] = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("X-Frame-Options", "DENY"),
)


def allowed_hosts(port: int) -> frozenset[str]:
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


def host_ok(host: str | None, port: int) -> bool:
    """DNS-rebinding guard: the Host header must name this loopback listener exactly."""
    return host is not None and host.lower() in allowed_hosts(port)


def origin_ok(origin: str | None, port: int) -> bool:
    """No Origin header is fine (not a browser fetch); a present one must be this server."""
    if origin is None:
        return True
    return origin.lower() in {f"http://{h}" for h in allowed_hosts(port)}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Login:
    """One browser login: the cookie value and its CSRF value (secrets), and a short random id that names the
    login in the daemon log, in the window's Active logins and in the step log of the person's answers (not a
    secret: it opens nothing). ``origin`` says how its code came to the browser: ``daemon-opened`` (the daemon
    opened the browser), ``window-link`` (an open window made a link for another browser) or ``console`` (the
    daemon printed it on its own console). Times are wall clock, for display only."""

    cookie: str
    csrf: str
    id: str = ""
    origin: str = ORIGIN_DAEMON
    session: str | None = None
    started: float = 0.0
    last_seen: float = 0.0
    actions: int = 0
    """Person actions this login took on window-only routes (answers, approvals, hold decisions)."""

    def view(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "origin": self.origin,
            "session": self.session,
            "started": _iso(self.started),
            "last_seen": _iso(self.last_seen),
            "actions": self.actions,
        }


@dataclass
class _Code:
    expires: float
    session: str | None
    origin: str = ORIGIN_DAEMON
    used_by: str | None = None
    """The login id that redeemed it. A used code is kept until it expires, so a second use is told apart
    from an unknown code (and logged)."""


@dataclass(frozen=True)
class Redeemed:
    """What presenting a code gave: a new login, or (``login`` None) the id of the login that already used
    it, or neither (unknown or expired)."""

    login: Login | None
    session: str | None = None
    used_by: str | None = None


LoginListener = Callable[[str, Login, str], None]
"""Told ``("revoked", login, reason)`` when a login ends (revoked by a window, or dropped for a newer one)."""


class AuthState:
    """Secrets of one daemon run. Thread safe."""

    def __init__(
        self,
        token: str,
        port: int,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.token = token
        self.port = port
        self.cookie_name = f"cl_ui_{port}"
        self._clock = clock
        self._wall = wall
        self._lock = threading.Lock()
        self._codes: OrderedDict[str, _Code] = OrderedDict()
        self._logins: OrderedDict[str, Login] = OrderedDict()
        self.listener: LoginListener | None = None

    # ---- bearer
    def bearer_ok(self, header: str | None) -> bool:
        if not header:
            return False
        scheme, _, value = header.strip().partition(" ")
        if scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(value.strip().encode("utf-8"), self.token.encode("utf-8"))

    # ---- launch codes
    def new_launch_code(self, session: str | None = None, origin: str = ORIGIN_DAEMON) -> str:
        code = secrets.token_urlsafe(16)
        now = self._clock()
        with self._lock:
            for known in [k for k, c in self._codes.items() if now > c.expires]:
                del self._codes[known]
            self._codes[code] = _Code(now + CODE_TTL_S.get(origin, LAUNCH_CODE_TTL_S), session, origin)
            while len(self._codes) > MAX_LAUNCH_CODES:
                self._codes.popitem(last=False)
        return code

    def drop_code(self, code: str) -> None:
        """Forget a code that never reached a browser (the opener failed)."""
        with self._lock:
            self._codes.pop(code, None)

    def present(self, code: str) -> Redeemed:
        """Single use: a code makes one login. A used code stays known until it expires, so presenting it
        again names the login that used it (``used_by``)."""
        evicted: list[Login] = []
        with self._lock:
            key: str | None = None
            for known in list(self._codes):
                if hmac.compare_digest(known.encode("utf-8"), code.encode("utf-8")):
                    key = known
            found = self._codes.get(key) if key is not None else None
            if found is None or key is None or self._clock() > found.expires:
                if key is not None:
                    del self._codes[key]
                return Redeemed(None)
            if found.used_by is not None:
                return Redeemed(None, found.session, found.used_by)
            now = self._wall()
            login = Login(
                secrets.token_urlsafe(32),
                secrets.token_urlsafe(24),
                secrets.token_hex(4),
                origin=found.origin,
                session=found.session,
                started=now,
                last_seen=now,
            )
            found.used_by = login.id
            self._logins[login.cookie] = login
            while len(self._logins) > MAX_LOGINS:
                evicted.append(self._logins.popitem(last=False)[1])
        for old in evicted:
            self._tell(old, "dropped for a newer login")
        return Redeemed(login, found.session)

    def redeem(self, code: str) -> tuple[Login, str | None] | None:
        """``present`` for callers that only want a new login: the login and the session the code was made
        for, or None."""
        hit = self.present(code)
        return (hit.login, hit.session) if hit.login is not None else None

    # ---- cookies
    def login_from_cookie(self, cookie_header: str | None) -> Login | None:
        if not cookie_header:
            return None
        jar: SimpleCookie = SimpleCookie()
        try:
            jar.load(cookie_header)
        except CookieError:
            return None
        morsel = jar.get(self.cookie_name)
        if morsel is None:
            return None
        value = morsel.value
        with self._lock:
            hit: Login | None = None
            for known, login in self._logins.items():
                if hmac.compare_digest(known.encode("utf-8"), value.encode("utf-8")):
                    hit = login
            if hit is not None:
                hit.last_seen = self._wall()
            return hit

    def set_cookie_header(self, login: Login) -> str:
        return f"{self.cookie_name}={login.cookie}; HttpOnly; SameSite=Strict; Path=/"

    # ---- active logins
    def logins(self) -> list[dict[str, Any]]:
        """The active logins, oldest first (no secrets)."""
        with self._lock:
            return [login.view() for login in self._logins.values()]

    def active(self, login: Login) -> bool:
        with self._lock:
            return self._logins.get(login.cookie) is login

    def count_action(self, login: Login) -> None:
        with self._lock:
            login.actions += 1

    def revoke(self, login_id: str, reason: str = "revoked") -> Login | None:
        """End the login with this id: its cookie stops working at once. None when no such login is active."""
        with self._lock:
            key = next((k for k, v in self._logins.items() if v.id == login_id), None)
            gone = self._logins.pop(key) if key is not None else None
        if gone is not None:
            self._tell(gone, reason)
        return gone

    def _tell(self, login: Login, reason: str) -> None:
        if self.listener is not None:
            self.listener("revoked", login, reason)


class WindowRateLimit:
    """At most one window opening per ``gap_s`` and ``per_minute`` per minute (a bearer client must not flood
    the person's screen with browser tabs). Thread safe."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        gap_s: float = WINDOW_MIN_GAP_S,
        per_minute: int = WINDOW_PER_MINUTE,
    ) -> None:
        self._clock = clock
        self._gap = gap_s
        self._per_minute = per_minute
        self._lock = threading.Lock()
        self._times: deque[float] = deque()

    def take(self) -> None:
        """Count one opening, or raise ``rate_limited`` (HTTP 429) without counting it."""
        now = self._clock()
        with self._lock:
            while self._times and now - self._times[0] >= 60.0:
                self._times.popleft()
            if self._times and now - self._times[-1] < self._gap:
                raise ServiceError(
                    "rate_limited",
                    f"a copperlint window was opened moments ago; wait {self._gap:g} seconds and try again",
                )
            if len(self._times) >= self._per_minute:
                raise ServiceError(
                    "rate_limited",
                    f"at most {self._per_minute} copperlint windows open per minute; wait a minute and try "
                    "again",
                )
            self._times.append(now)


# ---- client supplied paths ---------------------------------------------------------------------------


def _bad(message: str, code: str = "bad_path") -> ServiceError:
    return ServiceError(code, message)


def _check_text(raw: object, what: str) -> str:
    if not isinstance(raw, str) or not raw:
        raise _bad(f"{what} must be a non-empty string")
    if "\x00" in raw:
        raise _bad(f"{what} contains a NUL character")
    if raw.startswith(("\\\\", "//")):
        raise _bad(f"{what}: UNC and device paths are not accepted")
    if not os.path.isabs(raw) or (
        os.name == "nt" and not (PureWindowsPath(raw).drive and PureWindowsPath(raw).root)
    ):
        raise _bad(f"{what} must be an absolute path")
    if ".." in Path(raw).parts:
        raise _bad(f"{what} must not contain '..'")
    return raw


def validate_client_path(
    raw: object, suffixes: tuple[str, ...], what: str = "path", max_bytes: int = MAX_FILE_BYTES
) -> Path:
    """An existing regular file given by a client: absolute, resolved, expected suffix, bounded size."""
    text = _check_text(raw, what)
    real = Path(os.path.realpath(text))
    if str(real).startswith(("\\\\", "//")):
        raise _bad(f"{what}: UNC and device paths are not accepted")
    if real.suffix.lower() not in suffixes:
        raise _bad(f"{what} must end with {' or '.join(suffixes)}")
    if not real.is_file():
        raise _bad(f"{what} is not an existing file")
    try:
        if real.stat().st_size > max_bytes:
            raise _bad(f"{what} is larger than {max_bytes // (1024 * 1024)} MiB")
    except OSError as exc:
        raise _bad(f"{what} cannot be read: {exc}") from exc
    return real


def validate_export_dest(raw: object, board_path: Path) -> Path:
    """An export destination: absolute, not the board's own folder, empty or absent."""
    text = _check_text(raw, "dest_dir")
    dest = Path(os.path.realpath(text))
    board_dir = Path(os.path.realpath(board_path)).parent
    if os.path.normcase(str(dest)) == os.path.normcase(str(board_dir)):
        raise _bad("dest_dir must not be the board's own folder", "unsafe_path")
    if dest.exists():
        if not dest.is_dir() or any(dest.iterdir()):
            raise _bad("dest_dir must be empty or absent", "unsafe_path")
    return dest
