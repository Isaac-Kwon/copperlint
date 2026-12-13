"""Helpers of the plugin tests: the plugin files loaded by path, the contract files and a fake daemon."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

PLUGIN = Path(__file__).resolve().parents[3] / "plugin"
TOKEN = "SECRET-BEARER-TOKEN"


class HostsSys:
    """``sys`` as hosts.py sees it. Its ``platform`` can be set for a test without touching the real one,
    which would send the standard library down another system's branches (``ssl`` does so for any urllib
    opener)."""

    platform = sys.platform

    def __getattr__(self, name: str) -> Any:
        return getattr(sys, name)


HOSTS_SYS = HostsSys()
_exec_module = importlib.machinery.SourceFileLoader.exec_module


def _exec_with_hosts_sys(loader: Any, module: ModuleType) -> None:
    """The plugin loads hosts.py by path, many times over: every copy gets the same ``HOSTS_SYS``."""
    _exec_module(loader, module)
    if module.__file__ == str(PLUGIN / "hosts.py"):
        module.__dict__["sys"] = HOSTS_SYS


importlib.machinery.SourceFileLoader.exec_module = _exec_with_hosts_sys  # type: ignore[method-assign]

# The contract examples, verbatim (the daemon and the desktop app test against the same ones).
C2_DESKTOP = r"""{
  "exe": "C:\\Users\\me\\AppData\\Local\\copperlint\\copperlint-desktop.exe",
  "schema": "copperlint/desktop@0",
  "sidecar": "C:\\Users\\me\\AppData\\Local\\copperlint\\copperlint\\copperlint.exe",
  "updated_at": "2026-12-13T10:00:00Z",
  "version": "0.2.0"
}
"""
C3_HOST = (
    '{"chosen_at": "2026-12-13T10:00:00Z", "chosen_by": "app", "host": "app", '
    '"schema": "copperlint/daemon-host@0"}'
)
C4_SETTINGS = '{"pending_update": null, "schema": "copperlint/desktop-settings@0", "update_check": true}'
C5_DAEMON = r"""{"exe": "C:\\...\\copperlint\\copperlint.exe", "host": "app",
 "instance_id": "7f2a03657e662dc4", "pid": 16004,
 "port": 52311, "schema": "copperlint/daemon@0", "started_at": "2026-12-13T10:00:00Z", "token": "<secret>",
 "url": "http://127.0.0.1:52311", "version": "0.2.0"}"""
C7_STATUS = r"""{"busy": false, "busy_sessions": [], "exe": "C:\\...\\copperlint.exe", "host": "app",
 "instance_id": "7f2a03657e662dc4", "live_sessions": 1, "mcp_chats": 0, "mcp_clients": 2,
 "open_in": "auto", "pid": 16004,
 "port": 52311,
 "sessions": [{"board": "demo", "connection": "connected", "mode": "live", "session": "s1"}],
 "setting_host": "app", "started_at": "2026-12-13T10:00:00Z", "this_kicad_session": "s1", "version": "0.2.0",
 "window_logins": 1}"""


def load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"cl_test_{name}", PLUGIN / f"{name}.py")
    assert spec and spec.loader
    mod: ModuleType = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def isolate(tmp_path: Path) -> dict[str, str]:
    return {
        "COPPERLINT_DATA_DIR": str(tmp_path / "data"),
        "COPPERLINT_RUN_DIR": str(tmp_path / "run"),
    }


def put(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")


def register_app(tmp_path: Path, version: str = "0.2.0") -> dict[str, Any]:
    """desktop.json of C2, pointing at two files that exist."""
    exe = tmp_path / "app" / "copperlint-desktop.exe"
    sidecar = tmp_path / "app" / "copperlint" / "copperlint.exe"
    put(exe, "x")
    put(sidecar, "x")
    doc = {**json.loads(C2_DESKTOP), "exe": str(exe), "sidecar": str(sidecar), "version": version}
    put(tmp_path / "data" / "desktop.json", doc)
    return doc


def choose(tmp_path: Path, host: str) -> None:
    put(tmp_path / "data" / "daemon-host.json", {**json.loads(C3_HOST), "host": host})


class FakeDaemon:
    """Answers health, status, window and shutdown, and writes the daemon.json that leads to it."""

    def __init__(
        self,
        tmp_path: Path,
        host: str | None = "app",
        version: str = "0.2.0",
        status_route: bool = True,
        busy: bool = False,
    ) -> None:
        self.posts: list[tuple[str, Any]] = []
        self.busy = busy
        self.alive = True
        self.info_path = tmp_path / "run" / "daemon.json"
        base = {**json.loads(C5_DAEMON), "token": TOKEN, "version": version}
        status = {**json.loads(C7_STATUS), "version": version, "busy": busy}
        if host is None:
            del base["host"], base["exe"]
        else:
            base["host"] = status["host"] = host
        health = {"instance_id": base["instance_id"], "version": version}
        if host is not None:
            health["host"] = host
        daemon = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def answer(self, code: int, doc: Any) -> None:
                body = json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def allowed(self) -> bool:
                ok = daemon.alive and self.headers.get("Authorization") == f"Bearer {TOKEN}"
                if not ok:
                    self.answer(401, {})
                return ok

            def do_GET(self) -> None:
                if not self.allowed():
                    return
                path = urlsplit(self.path).path
                if path == "/api/v1/health":
                    self.answer(200, health)
                elif path == "/api/v1/status" and status_route:
                    self.answer(200, status)
                else:
                    self.answer(404, {})

            def do_POST(self) -> None:
                if not self.allowed():
                    return
                doc = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                daemon.posts.append((self.path, doc))
                if self.path == "/api/v1/shutdown" and daemon.busy:
                    error = {"code": "daemon_busy", "details": {"busy_sessions": ["s1"]}}
                    self.answer(409, {"error": error})
                    return
                self.answer(200, {"opened": True})
                if self.path == "/api/v1/shutdown":
                    daemon.alive = False

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        base["port"] = self.server.server_address[1]
        put(self.info_path, base)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
