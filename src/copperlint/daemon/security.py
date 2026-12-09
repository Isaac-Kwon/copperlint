"""Host and Origin checks, bearer token, launch codes, cookie logins, CSRF, response headers, client paths."""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie
from pathlib import Path, PureWindowsPath

from copperlint.daemon.errors import ServiceError

LAUNCH_CODE_TTL_S = 60.0
MAX_LAUNCH_CODES = 8
MAX_LOGINS = 16
MAX_BODY = 1024 * 1024
MAX_FILE_BYTES = 256 * 1024 * 1024
CSRF_HEADER = "X-Copperlint-CSRF"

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


@dataclass
class Login:
    """One browser login: the cookie value and its CSRF value (secrets), and a short random id that names the
    login in the daemon log and in the step log of the person's answers (not a secret: it opens nothing)."""

    cookie: str
    csrf: str
    id: str = ""


@dataclass
class _Code:
    expires: float
    session: str | None


class AuthState:
    """Secrets of one daemon run. Thread safe."""

    def __init__(self, token: str, port: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.token = token
        self.port = port
        self.cookie_name = f"cl_ui_{port}"
        self._clock = clock
        self._lock = threading.Lock()
        self._codes: OrderedDict[str, _Code] = OrderedDict()
        self._logins: OrderedDict[str, Login] = OrderedDict()

    # ---- bearer
    def bearer_ok(self, header: str | None) -> bool:
        if not header:
            return False
        scheme, _, value = header.strip().partition(" ")
        if scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(value.strip().encode("utf-8"), self.token.encode("utf-8"))

    # ---- launch codes
    def new_launch_code(self, session: str | None = None) -> str:
        code = secrets.token_urlsafe(16)
        with self._lock:
            self._codes[code] = _Code(self._clock() + LAUNCH_CODE_TTL_S, session)
            while len(self._codes) > MAX_LAUNCH_CODES:
                self._codes.popitem(last=False)
        return code

    def redeem(self, code: str) -> tuple[Login, str | None] | None:
        """Single use: the code is gone after the first call, valid or not. Returns the new login and the
        session the code was made for."""
        with self._lock:
            found: _Code | None = None
            for known in list(self._codes):
                if hmac.compare_digest(known.encode("utf-8"), code.encode("utf-8")):
                    found = self._codes.pop(known)
            if found is None or self._clock() > found.expires:
                return None
            login = Login(secrets.token_urlsafe(32), secrets.token_urlsafe(24), secrets.token_hex(4))
            self._logins[login.cookie] = login
            while len(self._logins) > MAX_LOGINS:
                self._logins.popitem(last=False)
            return login, found.session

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
            return hit

    def set_cookie_header(self, login: Login) -> str:
        return f"{self.cookie_name}={login.cookie}; HttpOnly; SameSite=Strict; Path=/"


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
