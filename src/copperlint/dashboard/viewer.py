"""Serve the static report viewer plus one report on loopback, guarded by a per-run token."""

from __future__ import annotations

import json
import mimetypes
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATIC_DIR = Path(__file__).parent / "static"
REPORT_NAME = "report.json"
LOOPBACK = "127.0.0.1"
_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, report_bytes: bytes, token: str | None = None, port: int = 0) -> None:
        self.report_bytes = report_bytes
        self.token = token or secrets.token_urlsafe(24)
        super().__init__((LOOPBACK, port), _Handler)

    @property
    def base_url(self) -> str:
        return f"http://{LOOPBACK}:{self.server_address[1]}/{self.token}/"

    def allowed_hosts(self) -> set[str]:
        port = self.server_address[1]
        return {f"{LOOPBACK}:{port}", f"localhost:{port}"}


class _Handler(BaseHTTPRequestHandler):
    server: ViewerServer  # type: ignore[assignment]
    server_version = "copperlint-viewer"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass

    def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.headers.get("Host", "") not in self.server.allowed_hosts():
            self._send(421, b"bad host")
            return
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        prefix = f"/{self.server.token}/"
        if not secrets.compare_digest(path[: len(prefix)].encode(), prefix.encode()):
            self._send(403, b"forbidden")
            return
        name = path[len(prefix) :] or "index.html"
        if name == REPORT_NAME:
            self._send(200, self.server.report_bytes, "application/json; charset=utf-8")
            return
        target = (STATIC_DIR / name).resolve()
        if STATIC_DIR.resolve() not in target.parents or not target.is_file():
            self._send(404, b"not found")
            return
        guess = mimetypes.guess_type(target.name)[0]
        ctype = _TYPES.get(target.suffix) or guess or "application/octet-stream"
        self._send(200, target.read_bytes(), ctype)

    def do_POST(self) -> None:  # noqa: N802
        self._send(405, b"read only")

    do_PUT = do_DELETE = do_PATCH = do_POST  # noqa: N815


def load_report(path: Path) -> bytes:
    data = path.read_bytes()
    doc = json.loads(data)
    if not isinstance(doc, dict) or not str(doc.get("schema", "")).startswith("copperlint/report@"):  # type: ignore[reportUnknownMemberType]
        raise ValueError(f"{path} is not a copperlint report (schema copperlint/report@N expected)")
    return data


def view(report: Path, open_browser: bool = True) -> int:
    try:
        data = load_report(report)
    except (OSError, ValueError) as err:
        print(f"copperlint view: {err}")
        return 2
    server = ViewerServer(data)
    url = f"{server.base_url}?report={REPORT_NAME}"
    print(f"Serving {report} at {url}\nPress Ctrl+C to stop.", flush=True)
    if open_browser:
        threading.Timer(0.2, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
