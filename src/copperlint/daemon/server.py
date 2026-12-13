"""The loopback HTTP server: routing, security checks, limits, static files, launch flow, SSE, MCP hook."""

from __future__ import annotations

import hmac
import logging
import logging.handlers
import re
import socket
import sys
import threading
import time
import traceback
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO
from urllib.parse import parse_qs

from copperlint.daemon import api, browser
from copperlint.daemon.browser import Opener
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.events import BusClosed, Event, TooManyStreams
from copperlint.daemon.security import (
    CSRF_HEADER,
    FIXED_HEADERS,
    HTML_CSP,
    MAX_BODY,
    ORIGIN_CONSOLE,
    ORIGIN_DAEMON,
    AuthState,
    Login,
    WindowRateLimit,
    host_ok,
    origin_ok,
)
from copperlint.daemon.service import Daemon
from copperlint.daemon.wire import Request, Response

if TYPE_CHECKING:
    from copperlint.chat.manager import ChatManager

LOOPBACK = "127.0.0.1"
_LINGER_MAX = 8 * 1024 * 1024  # most unread request body drained before closing
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
_SID_RE = re.compile(r"s[1-9][0-9]*\Z")
_JSON_CT = re.compile(r"application/json\s*(;.*)?\Z", re.I)
MCP_PATH = "/mcp"
LOGIN_EVENTS = frozenset({"login", "login_revoked"})
"""Event types that name window logins: sent to the windows' streams only, never to a bearer stream."""
CONSOLE_PRINTED = "daemon console"

McpHandler = Callable[[Request], Response]


def _default_mcp_handler(daemon: Daemon) -> McpHandler:
    from copperlint.mcp.protocol import McpEndpoint

    return McpEndpoint(daemon)


def build_static_manifest(static_dir: Path) -> dict[str, tuple[bytes, str]]:
    """Every file of the static folder, read once. Served by exact path match, never by joining a URL."""
    manifest: dict[str, tuple[bytes, str]] = {}
    for f in sorted(static_dir.iterdir()):
        ctype = STATIC_TYPES.get(f.suffix.lower())
        if f.is_file() and ctype:
            manifest["/" + f.name] = (f.read_bytes(), ctype)
    if "/index.html" in manifest:
        manifest["/"] = manifest["/index.html"]
    return manifest


class DaemonServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows SO_REUSEADDR would let a second process bind the same port
    request_queue_size = 32

    def __init__(
        self,
        daemon: Daemon,
        token: str,
        *,
        port: int = 0,
        static_dir: Path | None = None,
        mcp_handler: McpHandler | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        opener: Opener | None = None,
        launch_url_on_console: bool = False,
        console: TextIO | None = None,
    ) -> None:
        super().__init__((LOOPBACK, port), _Handler)
        self.daemon = daemon
        self.port: int = self.server_address[1]
        self.auth = AuthState(token, self.port, clock, wall)
        self.auth.listener = self._login_ended
        self.window_limit = WindowRateLimit(clock)
        self.opener = opener
        """None: the OS opener (``browser.open_in_browser``). Tests inject a fake."""
        self.launch_url_on_console = launch_url_on_console
        self._console = console
        self.mcp_handler: McpHandler = mcp_handler or _default_mcp_handler(daemon)
        if static_dir is None:
            from copperlint.dashboard.viewer import STATIC_DIR

            static_dir = STATIC_DIR
        self.static = build_static_manifest(static_dir)
        self.sse_ping_s = daemon.config.sse_ping_s
        self.routes = api.ROUTES
        self.logger = logging.getLogger(f"copperlint.daemon.{daemon.instance_id}")
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        daemon.paths.ensure_run_dir()
        self._log_handler = logging.handlers.RotatingFileHandler(
            daemon.paths.log_path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
        )
        self._log_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        self.logger.addHandler(self._log_handler)
        if launch_url_on_console:
            self.logger.info(
                "launch: launch links go to the daemon console (serve --launch-url-on-console); the daemon "
                "opens no browser"
            )
        daemon.on_shutdown = self._stop_serving
        self._idle_stop = threading.Event()
        self._chats: ChatManager | None = None
        self._chats_lock = threading.Lock()

    @property
    def chats(self) -> ChatManager:
        """The chat panel's chats, made on first use (tests may set their own)."""
        with self._chats_lock:
            if self._chats is None:
                from copperlint.chat.manager import ChatManager

                self._chats = ChatManager(self.daemon)
            return self._chats

    @chats.setter
    def chats(self, manager: ChatManager) -> None:
        with self._chats_lock:
            self._chats = manager

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A failed connection goes to the daemon log, never to stderr: a request thread that writes there
        while the interpreter exits aborts the process, which then lingers and keeps its files locked."""
        if isinstance(sys.exc_info()[1], OSError):
            return  # the client went away
        self.logger.info("request failed: %s", traceback.format_exc())

    # ---- windows and logins
    @property
    def launch_mode(self) -> str:
        return "console" if self.launch_url_on_console else "browser"

    def launch_url(self, code: str) -> str:
        return f"http://127.0.0.1:{self.port}/launch?code={code}"

    def open_window(self, session: str | None, open_in: str | None = None) -> dict[str, Any]:
        """Put a fresh launch link in the person's browser or desktop app (or on the daemon's console).
        ``open_in`` overrides the setting. The answer never
        holds the code, the link or a login id: a bearer client asks for a window, it never gets the login."""
        self.window_limit.take()
        if self.launch_url_on_console:
            code = self.auth.new_launch_code(session, ORIGIN_CONSOLE)
            out = self._console or sys.stderr
            print(
                f"copperlint: open the copperlint window with this one-time link: {self.launch_url(code)}",
                file=out,
                flush=True,
            )
            self.logger.info(
                "launch: a launch link was printed on the daemon console (session %s)", session or "-"
            )
            return {"opened": False, "printed": CONSOLE_PRINTED}
        code = self.auth.new_launch_code(session, ORIGIN_DAEMON)
        try:
            where, used, unused = browser.open_link(
                self.launch_url(code),
                self.daemon.paths,
                open_in or self.daemon.config.window_open_in,
                browser=self.opener,
            )
        except OSError as exc:
            self.auth.drop_code(code)
            self.logger.info("launch: the browser could not be opened: %s", type(exc).__name__)
            raise ServiceError(
                "unavailable",
                "copperlint could not open your browser. Press Logins in an open copperlint window and "
                "make a Link for another browser there; or run copperlint serve --launch-url-on-console in a "
                "terminal and open the link it prints there",
            ) from None
        # an audit line per window opened for a bearer client (never the code)
        if unused:
            self.logger.info("launch: the desktop app was not used (%s); opened the browser instead", unused)
        if where == "app":
            self.logger.info("launch: opened a window in the desktop app (session %s)", session or "-")
        else:
            self.logger.info("launch: opened a browser window with %s (session %s)", used, session or "-")
        return {"opened": True, "in": where}

    def _login_ended(self, what: str, login: Login, reason: str) -> None:
        self.logger.info("launch: window login %s ended (%s)", login.id, reason)
        self.daemon.bus.publish("login_revoked", {"login": login.id, "reason": reason})

    # ---- lifecycle
    def _stop_serving(self) -> None:
        self._idle_stop.set()
        self.shutdown()

    def run(self, idle_check_s: float = 1.0) -> None:
        """Serve until the shutdown sequence stops the loop; then release the socket and the log file."""
        idle_min = self.daemon.config.idle_exit_minutes
        if idle_min > 0:
            threading.Thread(
                target=self._idle_loop,
                args=(idle_min * 60.0, idle_check_s),
                name="copperlint-idle",
                daemon=True,
            ).start()
        try:
            self.serve_forever(poll_interval=0.1)
        finally:
            self._idle_stop.set()
            self.server_close()
            self.logger.removeHandler(self._log_handler)
            self._log_handler.close()

    def _idle_loop(self, limit_s: float, check_s: float) -> None:
        interval = min(check_s, max(0.05, limit_s / 4))
        while not self._idle_stop.wait(interval):
            if self.daemon.idle_seconds() >= limit_s:
                self.logger.info("idle exit")
                self.daemon.request_shutdown()
                return

    def start_in_thread(self) -> threading.Thread:
        t = threading.Thread(target=self.run, name="copperlint-http", daemon=True)
        t.start()
        return t


class _Handler(BaseHTTPRequestHandler):
    server: DaemonServer  # type: ignore[assignment]
    protocol_version = "HTTP/1.1"
    server_version = "copperlint"
    sys_version = ""
    timeout = 60

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    # ---- entry points
    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._handle("OPTIONS")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle("HEAD")

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Parse-level failures (bad request line, oversize header) get the same JSON and headers."""
        self.close_connection = True
        err = ServiceError("bad_request", message or "bad request", http_status=code)
        self._write(Response.error(err), method="GET")

    # ---- writing
    def _write(self, resp: Response, method: str | None = None) -> None:
        body = resp.body
        self._status = resp.status
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in FIXED_HEADERS:
            self.send_header(k, v)
        if resp.csp:
            self.send_header("Content-Security-Policy", resp.csp)
        for k, v in resp.headers:
            self.send_header(k, v)
        if self.close_connection or getattr(self, "_unread", False):
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        if (method or self.command) != "HEAD":
            self.wfile.write(body)

    def _linger(self) -> None:
        """Lingering close: the answer went out before the request body was read.

        Closing a socket that still has unread input makes Windows (and Linux) reset the
        connection, and the client can lose the response with ConnectionAbortedError. Send FIN,
        then drain a bounded amount of the body so the close is graceful.
        """
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(5.0)
            left = min(max(length, 0), _LINGER_MAX)
            while left > 0:
                chunk = self.connection.recv(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    # ---- request handling
    def _handle(self, method: str) -> None:
        t0 = time.perf_counter()
        self._status = 0
        self._unread = False
        path = self.path.split("?", 1)[0]
        try:
            resp = self._process(method)
        except ServiceError as err:
            resp = Response.error(err)
        except Exception:  # noqa: BLE001
            self.server.logger.error("internal error\n%s", traceback.format_exc())
            resp = Response.error(ServiceError("internal", "internal error"))
        if resp is not None:
            try:
                self._write(resp)
            except OSError:
                self.close_connection = True
            else:
                if self._unread:
                    self._linger()
        ms = (time.perf_counter() - t0) * 1000
        self.server.logger.info("%s %s %s %.0fms", method, path, self._status, ms)

    def _process(self, method: str) -> Response | None:
        srv = self.server
        target = self.path
        if not target.startswith("/"):
            raise ServiceError("bad_request", "request target must be an absolute path")
        raw_path, _, raw_query = target.partition("?")
        raw_path = raw_path.split("#", 1)[0]
        query = parse_qs(raw_query, keep_blank_values=True)
        has_body = bool(self.headers.get("Content-Length", "0").strip() not in ("", "0")) or (
            "Transfer-Encoding" in self.headers
        )
        self._unread = has_body

        # 1 Host, 2 Origin
        if not host_ok(self.headers.get("Host"), srv.port):
            raise ServiceError("bad_host", "unexpected Host header")
        if not origin_ok(self.headers.get("Origin"), srv.port):
            raise ServiceError("forbidden", "unexpected Origin")
        if srv.daemon.shutting_down:
            raise ServiceError("shutting_down", "the daemon is shutting down")
        if method == "OPTIONS":
            raise ServiceError("method_not_allowed", "OPTIONS is not supported")

        # route lookup
        route: api.Route | None = None
        match: re.Match[str] | None = None
        kind: str
        if raw_path == "/launch":
            kind = "launch"
            self._only(method, ("GET",))
        elif raw_path == "/events":
            kind = "events"
            self._only(method, ("GET",))
        elif raw_path == MCP_PATH:
            kind = "mcp"
            self._only(method, ("GET", "POST", "DELETE"))
        elif raw_path in srv.static:
            kind = "static"
            self._only(method, ("GET", "HEAD"))
        elif raw_path.startswith("/api/v1/"):
            kind = "api"
            matches = [(r, r.pattern.match(raw_path)) for r in srv.routes]
            matches = [(r, m) for r, m in matches if m]
            if not matches:
                raise ServiceError("not_found", "no such endpoint")
            hit = next(((r, m) for r, m in matches if r.method == method), None)
            if hit is None:
                allow = ", ".join(sorted({r.method for r, _ in matches}))
                raise ServiceError("method_not_allowed", f"allowed: {allow}")
            route, match = hit
        else:
            raise ServiceError("not_found", "not found")

        if kind == "static":
            body, ctype = srv.static[raw_path]
            return Response(200, body, ctype, csp=HTML_CSP if ctype.startswith("text/html") else None)
        if kind == "launch":
            return self._launch(query)

        # 3 auth
        bearer_only = kind == "mcp" or (route is not None and route.auth == "bearer")
        auth_kind, login = self._authenticate(bearer_only)
        if route is not None and route.auth == "window" and auth_kind != "cookie":
            raise ServiceError("forbidden", "only the copperlint window may do this: it is a person's action")
        srv.daemon.touch()
        if kind == "events":
            return self._events(query, login)

        mutating = method in ("POST", "DELETE")
        if mutating and auth_kind == "cookie":
            if self.headers.get("Origin") is None:
                raise ServiceError("forbidden", "Origin header required")
            sent = self.headers.get(CSRF_HEADER)
            if not sent or login is None or not hmac.compare_digest(sent.encode(), login.csrf.encode()):
                raise ServiceError("forbidden", "CSRF header missing or wrong")

        body = b""
        if has_body or method == "POST":
            limit = route.max_body if route is not None else MAX_BODY
            body = self._read_body(require_json=kind == "api" and mutating, limit=limit)
        req = Request(
            method=method,
            path=raw_path,
            query=query,
            headers=self.headers,  # pyright: ignore[reportArgumentType]
            body=body,
            auth=auth_kind,
            csrf=login.csrf if login else None,
            login_id=login.id if login else None,
        )
        if kind == "mcp":
            return srv.mcp_handler(req)
        assert route is not None and match is not None
        resp = route.handler(srv, req, match)
        if (
            route.auth == "window"
            and mutating
            and login is not None
            and resp.status < 400
            and route.handler not in api.LOGIN_ROUTES
        ):
            srv.auth.count_action(login)
        return resp

    @staticmethod
    def _only(method: str, allowed: tuple[str, ...]) -> None:
        if method not in allowed:
            raise ServiceError("method_not_allowed", f"allowed: {', '.join(allowed)}")

    def _authenticate(self, bearer_only: bool) -> tuple[str, Login | None]:
        auth = self.server.auth
        header = self.headers.get("Authorization")
        if header is not None:
            if auth.bearer_ok(header):
                return "bearer", None
            raise self._unauthorized()
        if not bearer_only:
            login = auth.login_from_cookie(self.headers.get("Cookie"))
            if login is not None:
                return "cookie", login
        raise self._unauthorized()

    @staticmethod
    def _unauthorized() -> ServiceError:
        return ServiceError(
            "unauthorized", "authentication required", headers=[("WWW-Authenticate", "Bearer")]
        )

    def _read_body(self, require_json: bool, limit: int = MAX_BODY) -> bytes:
        if "Transfer-Encoding" in self.headers:
            self.close_connection = True
            raise ServiceError("bad_request", "chunked request bodies are not supported")
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self.close_connection = True
            raise ServiceError("bad_request", "bad Content-Length") from None
        if length < 0:
            self.close_connection = True
            raise ServiceError("bad_request", "bad Content-Length")
        if require_json and not _JSON_CT.match(self.headers.get("Content-Type", "")):
            raise ServiceError("unsupported_media_type", "Content-Type must be application/json")
        if length > limit:
            self.close_connection = True
            raise ServiceError("payload_too_large", f"body is larger than {limit} bytes")
        data = self.rfile.read(length) if length else b""
        self._unread = False
        return data

    def _launch(self, query: dict[str, list[str]]) -> Response:
        srv = self.server
        auth = srv.auth
        code = (query.get("code") or [""])[-1]
        hit = auth.present(code) if code else None
        if hit is None or hit.login is None:
            if hit is not None and hit.used_by is not None:
                # the same code twice: the first browser to present it holds the login. Logged, not revoked:
                # the person sees the login in Active logins and decides
                srv.logger.info("launch: launch code presented twice (login %s)", hit.used_by)
                page = (
                    b"<!DOCTYPE html><title>copperlint</title>"
                    b"<p>This link was already used. If you did not open another copperlint window, "
                    b"check Active logins.</p>"
                )
                return Response(403, page, "text/html; charset=utf-8", csp=HTML_CSP)
            # an audit line, never the code itself
            srv.logger.info("launch: a launch code was refused (unknown or expired)")
            page = (
                b"<!DOCTYPE html><title>copperlint</title>"
                b"<p>This launch link is not valid or has expired. Start again from copperlint.</p>"
            )
            return Response(403, page, "text/html; charset=utf-8", csp=HTML_CSP)
        login, session = hit.login, hit.session
        # an audit line per window login: its id (also kept on each answer the login gives as the person),
        # never the code, the cookie or the CSRF value
        srv.logger.info(
            "launch: window login %s started from a launch code (%s, session %s)",
            login.id, login.origin, session or "-",
        )  # fmt: skip
        # every open window shows a notice with a Sign out button
        srv.daemon.bus.publish("login", login.view())
        location = "/"
        if session and _SID_RE.match(session):
            location = f"/?session={session}"
        return Response(
            303,
            b"",
            "text/plain; charset=utf-8",
            headers=[("Location", location), ("Set-Cookie", auth.set_cookie_header(login))],
        )

    def _events(self, query: dict[str, list[str]], login: Login | None) -> None:
        srv = self.server
        sid = (query.get("session") or [None])[-1]
        if sid is not None and not _SID_RE.match(sid):
            raise ServiceError("invalid_arguments", "bad session id")
        last: int | None = None
        raw_last = self.headers.get("Last-Event-ID")
        if raw_last:
            try:
                last = int(raw_last)
            except ValueError:
                last = -1  # forces a resync
        try:
            sub = srv.daemon.bus.subscribe(sid, last)
        except TooManyStreams:
            raise ServiceError("too_many_streams", "at most 8 event streams at once") from None
        except BusClosed:
            raise ServiceError("shutting_down", "the daemon is shutting down") from None
        self.close_connection = True
        self._status = 200
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            for k, v in FIXED_HEADERS:
                self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            hello = Event(
                None,
                "hello",
                {
                    "instance_id": srv.daemon.instance_id,
                    "sessions": srv.daemon.session_ids(),
                    "session": None,
                    "t": srv.daemon.bus._clock(),  # pyright: ignore[reportPrivateUsage]
                },
            )
            self.wfile.write(hello.encode())
            self.wfile.flush()
            while True:
                try:
                    ev = sub.get(srv.sse_ping_s)
                except BusClosed:
                    break
                if ev is not None and login is not None and ev.type == "login_revoked":
                    if ev.data.get("login") == login.id:
                        self.wfile.write(
                            ev.encode()
                        )  # this window's login ended: tell it, then end the stream
                        self.wfile.flush()
                        break
                if login is not None and not srv.auth.active(login):
                    break  # revoked meanwhile (its event may have been dropped): the stream ends too
                if ev is None:
                    self.wfile.write(b": ping\n\n")
                elif ev.type in LOGIN_EVENTS and login is None:
                    continue  # login ids are for the windows, not for a bearer client
                else:
                    self.wfile.write(ev.encode())
                    if ev.type == "bye":
                        self.wfile.flush()
                        break
                self.wfile.flush()
        except OSError:
            pass
        finally:
            sub.close()
        return None
