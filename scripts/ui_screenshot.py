"""Screenshot the live window against the fake KiCad session, with headless Edge or Chrome over the DevTools
protocol, and report console errors and CSP violations.

Usage: py -m uv run python scripts/ui_screenshot.py [OUT_DIR]   (default: %TEMP%/copperlint-ui)

Standard library only (a minimal WebSocket client below). Nothing it writes is committed.
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "msedge",
    "chromium",
    "google-chrome",
)


# ---- a minimal WebSocket client ---------------------------------------------------------------------------


class Ws:
    def __init__(self, url: str) -> None:
        host, _, rest = url.removeprefix("ws://").partition("/")
        h, _, p = host.partition(":")
        self.sock = socket.create_connection((h, int(p)), timeout=30)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        self.sock.sendall(
            f"GET /{rest} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        self.buf = buf.split(b"\r\n\r\n", 1)[1]
        self.n = 0

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, doc: dict[str, Any]) -> None:
        data = json.dumps(doc).encode()
        mask = secrets.token_bytes(4)
        head = bytes([0x81])
        if len(data) < 126:
            head += bytes([0x80 | len(data)])
        elif len(data) < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", len(data))
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", len(data))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self) -> dict[str, Any]:
        payload = b""
        while True:
            b0, b1 = self._read(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload += self._read(n)
            if b0 & 0x80:
                return json.loads(payload)

    def call(
        self, method: str, params: dict[str, Any] | None = None, sink: list[dict[str, Any]] | None = None
    ) -> Any:
        self.n += 1
        self.send({"id": self.n, "method": method, "params": params or {}})
        while True:
            msg = self.recv()
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            if sink is not None:
                sink.append(msg)

    def pump(self, seconds: float, sink: list[dict[str, Any]]) -> None:
        self.sock.settimeout(0.2)
        end = time.time() + seconds
        while time.time() < end:
            try:
                sink.append(self.recv())
            except (TimeoutError, OSError):
                continue
        self.sock.settimeout(30)


# ---- the daemon with a fake KiCad -------------------------------------------------------------------------


def load_fake() -> Any:
    path = ROOT / "tests" / "unit" / "daemon" / "ui_fake.py"
    spec = importlib.util.spec_from_file_location("ui_fake", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ui_fake"] = mod
    spec.loader.exec_module(mod)
    return mod


class Console(io.StringIO):
    """The daemon's console in ``--launch-url-on-console`` mode: the window link is read from it."""

    def link(self) -> str:
        m = re.search(r"http://127\.0\.0\.1:\d+/launch\?code=[A-Za-z0-9_-]+", self.getvalue())
        if m is None:
            raise RuntimeError("the daemon printed no window link")
        return m.group(0)


def start_daemon(tmp: Path) -> tuple[Any, Any, str, Console]:
    """The daemon in this process (it serves the fake KiCad session, which a separate ``serve`` process could
    not), in ``--launch-url-on-console`` mode: asking for a window prints the link on ``console`` and opens no
    browser."""
    from copperlint.daemon.runtime import Config, Paths
    from copperlint.daemon.server import DaemonServer
    from copperlint.daemon.service import Daemon

    fake = load_fake()
    paths = Paths(tmp / "run", tmp / "data", tmp / "config.toml")
    daemon = Daemon(paths, Config(), instance_id="shot", session_factory=fake.create_live_fake)
    daemon.kicad_instances = lambda: {"instances": [], "probing": False}  # never probe a real KiCad
    token = secrets.token_urlsafe(32)
    console = Console()
    server = DaemonServer(daemon, token, launch_url_on_console=True, console=console)
    server.start_in_thread()
    return daemon, server, token, console


def api(server: Any, token: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.port}{path}",
        data=json.dumps(body or {}).encode() if method == "POST" else None,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def dress_session(daemon: Any, sess: Any) -> None:
    """History, log, an agent transaction, a checkpoint request, overlays, held parts, agent accounting."""
    summ = sess.info()["score"]
    sess.history_points = [
        {
            "seq": i + 2,
            "state_hash": f"h{i}",
            "hard": max(0, summ["hard"] + 4 - i),
            "hard_magnitude_mm": 3.0 - i * 0.5,
            "soft_cost": summ["soft_cost"] + 12 - i * 3,
            "source": "agent" if i % 2 else "user",
            "t": f"2026-12-08T09:0{i}:00Z",
        }
        for i in range(5)
    ]
    sess.log_entries += [
        {
            "seq": 2,
            "t": "2026-12-08T09:01:00.000Z",
            "event": "begin",
            "txn": 2,
            "label": "decap pass",
            "hard": 4,
        },
        {
            "seq": 3,
            "t": "2026-12-08T09:02:10.000Z",
            "event": "step",
            "txn": 2,
            "message": "nudge C3 toward U1",
        },
        {"seq": 4, "t": "2026-12-08T09:03:30.000Z", "event": "user_changes", "moved": "J1"},
    ]
    sess.open_agent_txn("agent:mcp1")
    sess.overlay_layer = "User.1"
    sess.overlay_count = 6
    sess.held.update({"J1"})
    sess.locked.update({"J1"})
    daemon.mcp_sessions.update(
        "mcp1",
        {
            "calls": 41,
            "chars_in": {"apply_actions": 3100},
            "chars_out": {"get_lint_report": 21000},
            "steps": 7,
            "commits": 2,
            "rollbacks": 1,
            "wall_time_s": 312.4,
            "board_sessions": ["s1"],
        },
    )


def main(argv: list[str]) -> int:
    out = Path(argv[0]) if argv else Path(tempfile.gettempdir()) / "copperlint-ui"
    out.mkdir(parents=True, exist_ok=True)
    browser = next((b for b in BROWSERS if shutil.which(b) or Path(b).exists()), None)
    if browser is None:
        print("no Edge / Chrome found")
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="copperlint-shot-"))
    daemon, server, token, console = start_daemon(tmp)
    api(server, token, "POST", "/api/v1/sessions", {"mode": "live", "kicad_socket": "ipc://fake"})
    sess = daemon.get_session("s1")
    dress_session(daemon, sess)
    api(server, token, "POST", "/api/v1/window", {"session": "s1"})
    link = console.link()

    port = 9300 + secrets.randbelow(500)
    proc = subprocess.Popen(
        [
            browser,
            "--headless=new",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={tmp / 'profile'}",
            "--no-first-run",
            "--disable-gpu",
            "--window-size=1600,1000",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    problems: list[str] = []
    try:
        for _ in range(100):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2).read())
                page = next(t for t in tabs if t["type"] == "page")
                break
            except (OSError, StopIteration, ValueError):
                time.sleep(0.2)
        else:
            raise RuntimeError("browser did not start")
        ws = Ws(page["webSocketDebuggerUrl"])
        events: list[dict[str, Any]] = []
        for dom in ("Page", "Runtime", "Log", "Network"):
            ws.call(f"{dom}.enable", sink=events)
        ws.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1600, "height": 1000, "deviceScaleFactor": 1, "mobile": False},
            events,
        )
        ws.call("Page.navigate", {"url": link}, events)
        ws.pump(4.0, events)
        # events from KiCad after the page is up: selection of the first violation's parts, an agent step
        v = next(v for v in sess.report(drc=False)["body"]["violations"] if v.get("refs"))
        sess.ctx_emit("selection", ids=list(v["refs"]), refs=list(v["refs"]), origin="kicad")
        sess.ctx_emit(
            "step",
            txn=2,
            actor="agent:mcp1",
            moved_refs=list(v["refs"]),
            message="nudge toward U1",
            score={},
            delta={},
        )
        sess.request_checkpoint("approval", "Move connector J1 by 3 mm?", "agent:mcp1")
        ws.pump(2.5, events)
        shots = {"live-dark": None, "live-controls": "controls", "live-log": "log", "live-agents": "agents"}
        for name, tab in shots.items():
            if tab:
                ws.call(
                    "Runtime.evaluate",
                    {"expression": f"document.getElementById('tab-{tab}').click()"},
                    events,
                )
                ws.pump(1.0, events)
            png = ws.call("Page.captureScreenshot", {"format": "png"}, events)["data"]
            (out / f"{name}.png").write_bytes(base64.b64decode(png))
        # another browser logs in: the window shows a notice, and the Active logins list
        other = server.auth.new_launch_code("s1")
        urllib.request.urlopen(f"http://127.0.0.1:{server.port}/launch?code={other}", timeout=10).read()
        ws.pump(1.5, events)
        png = ws.call("Page.captureScreenshot", {"format": "png"}, events)["data"]
        (out / "live-login-notice.png").write_bytes(base64.b64decode(png))
        ws.call("Runtime.evaluate", {"expression": "document.getElementById('logins-btn').click()"}, events)
        ws.pump(1.0, events)
        png = ws.call("Page.captureScreenshot", {"format": "png"}, events)["data"]
        (out / "live-logins.png").write_bytes(base64.b64decode(png))
        ws.call("Runtime.evaluate", {"expression": "document.getElementById('logins-close').click()"}, events)
        ws.call(
            "Runtime.evaluate",
            {
                "expression": "document.getElementById('tab-detail').click();"
                " document.documentElement.dataset.theme='light'"
            },
            events,
        )
        ws.pump(1.0, events)
        png = ws.call("Page.captureScreenshot", {"format": "png"}, events)["data"]
        (out / "live-light.png").write_bytes(base64.b64decode(png))
        dom = ws.call(
            "Runtime.evaluate",
            {
                "expression": "[document.getElementById('lbody').children.length + ' rows',"
                " document.getElementById('conn-text').textContent,"
                " document.getElementById('s-hard').textContent].join('; ')",
                "returnByValue": True,
            },
            events,
        )
        print("DOM:", dom["result"].get("value"))
        for e in events:
            m, p = e.get("method"), e.get("params", {})
            if m == "Runtime.exceptionThrown":
                problems.append(
                    "exception: "
                    + json.dumps(
                        p["exceptionDetails"].get("exception", {}).get("description", p["exceptionDetails"])
                    )[:300]
                )
            elif m == "Runtime.consoleAPICalled" and p.get("type") in ("error", "warning"):
                problems.append(
                    "console."
                    + p["type"]
                    + ": "
                    + " ".join(str(a.get("value", a.get("description", ""))) for a in p["args"])[:300]
                )
            elif m == "Log.entryAdded" and p["entry"]["level"] in ("error", "warning"):
                problems.append("log: " + p["entry"]["text"][:300] + " " + p["entry"].get("url", ""))
            elif m == "Network.loadingFailed" and not p.get("canceled"):
                problems.append(
                    "network failed: " + str(p.get("errorText")) + " " + str(p.get("blockedReason", ""))
                )
            elif m == "Network.responseReceived" and p["response"]["status"] >= 400:
                problems.append(f"HTTP {p['response']['status']}: {p['response']['url']}")
        ws.sock.close()
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        daemon.request_shutdown()
        time.sleep(0.5)
        shutil.rmtree(tmp, ignore_errors=True)
    print("screenshots:", ", ".join(sorted(p.name for p in out.glob("live-*.png"))), "in", out)
    print("problems:" if problems else "no console errors, CSP violations or failed requests")
    for p in problems:
        print(" -", p)
    return 1 if problems else 0


if __name__ == "__main__":
    threading.current_thread().name = "ui-screenshot"
    os.environ.setdefault("COPPERLINT_RUN_DIR", tempfile.gettempdir())
    raise SystemExit(main(sys.argv[1:]))
