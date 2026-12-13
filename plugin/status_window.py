"""copperlint's status window for KiCad. Standard library only.

launcher.py starts this detached, with KiCad's environment, for the ``status`` action and whenever a button
press needs an answer from the user first (who should run copperlint's background program). It serves one page
on 127.0.0.1 (random port, random path, Host and Origin checked) and opens it in the browser. The page shows
the daemon's state and can open the copperlint window, choose or switch the host, and stop an idle daemon.

Neither the page nor its JSON ever holds the daemon's token, a launch link or KiCad's API token.
"""

import getpass
import hashlib
import hmac
import importlib.metadata
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import launcher  # noqa: E402

hosts = launcher.sibling("hosts")
progress = launcher.sibling("progress")

IDLE_S = 600  # stop serving when the page has not asked for this long
STOP_WAIT_S = 15.0
ACTIONS = ("start", "lint", "show", "clear")
HOST_LABELS = {
    "plugin": "KiCad plugin",
    "app": "desktop app",
    "cli": "command line",
    "unknown": "older copperlint",
}
APP_TEXT = (
    "Desktop app (recommended): the desktop app starts copperlint's background program from its own copy "
    "(version {version}). The KiCad button, this app and AI coding tools (MCP) all use it."
)
PLUGIN_TEXT = (
    "KiCad plugin: KiCad's plugin starts copperlint's background program from KiCad's plugin environment "
    "(version {version}). The app only shows its window, when the versions match."
)
LATER_TEXT = "You can change this later in copperlint's Settings or in the copperlint status window in KiCad."
UPDATE_TEXT = "This copperlint is older: update copperlint in KiCad to stop it from here."
BUSY_TEXT = "copperlint is busy ({n} board session(s) working). Try again when it finishes."


# ---- the model ------------------------------------------------------------------------------------------


def status_model(setting, desktop, daemon_info, health, status, plugin_version, kicad_socket):
    """What the page shows. Pure. ``daemon_info`` / ``health`` are None when no daemon answers; ``status`` is
    None for a daemon that has no status route."""
    running = daemon_info is not None and health is not None
    older = running and status is None
    status = status if running and status is not None else {}
    app_version = desktop["version"] if desktop else None
    host = version = None
    if running:
        host = status.get("host") or health.get("host") or daemon_info.get("host") or "unknown"
        version = status.get("version") or health.get("version") or daemon_info.get("version")
    differs = hosts.mismatch(setting, host, version, app_version)
    if setting == "app" and desktop is None:
        view = "no_app"
    elif setting is None and desktop is not None:
        view = "first_run"
    else:
        view = "mismatch" if differs else "status"
    counts = None
    if status:
        counts = {
            "board_sessions": len(status.get("sessions") or []),
            "mcp_clients": status.get("mcp_clients", 0),
            "window_logins": status.get("window_logins", 0),
        }
    connected = None
    if status and kicad_socket:
        connected = status.get("this_kicad_session") is not None
    return {
        "view": view,
        "running": running,
        "older": older,
        "host": host,
        "host_label": HOST_LABELS.get(host, HOST_LABELS["unknown"]) if running else None,
        "exe": (status.get("exe") or daemon_info.get("exe") or "") if running else "",
        "daemon_version": version,
        "plugin_version": plugin_version,
        "app_version": app_version,
        "app_installed": desktop is not None,
        "port": daemon_info.get("port") if running else None,
        "this_kicad": connected,
        "counts": counts,
        "busy": bool(status.get("busy")) if status else None,
        "setting": setting,
        "setting_label": HOST_LABELS.get(setting),
        "mismatch": differs,
        "mismatch_text": mismatch_text(differs, host, version, app_version, setting),
        "can_stop": running and not older,
        "app_text": APP_TEXT.format(version=app_version) if desktop else None,
        "plugin_text": PLUGIN_TEXT.format(version=plugin_version or "as installed in KiCad"),
    }


def mismatch_text(differs, host, version, app_version, setting):
    """The page's sentence about a daemon that does not fit: it names versions only where they differ."""
    if differs is None:
        return None
    running = HOST_LABELS.get(host, HOST_LABELS["unknown"])
    if differs == "version":
        return (
            f"The running copperlint ({running}) is version {version}; "
            f"the desktop app is version {app_version}."
        )
    text = f"The running copperlint comes from the {running}, but you chose the {HOST_LABELS[setting]}."
    if setting == "app" and app_version and version != app_version:
        text += f" It is version {version}; the desktop app is version {app_version}."
    return text


def plugin_version():
    try:
        return importlib.metadata.version("copperlint")
    except importlib.metadata.PackageNotFoundError:
        return None


class Window:
    """The state behind the page and the actions its buttons send."""

    def __init__(self, pending=None, env=None, run=launcher.run):
        self.env = os.environ if env is None else env
        self.run = run
        self.pending = pending
        self.notice = None
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.seen = time.monotonic()

    def gather(self):
        socket = self.env.get("KICAD_API_SOCKET")
        info, health = hosts.probe(self.env)
        status = None
        if info is not None:
            query = "?" + urllib.parse.urlencode({"kicad_socket": socket}) if socket else ""
            code, doc = hosts.request(info, "GET", "/api/v1/status" + query, timeout=3.0)
            status = doc if code == 200 else None
        model = status_model(
            hosts.read_setting(self.env),
            hosts.read_desktop(self.env),
            info,
            health,
            status,
            plugin_version(),
            socket,
        )
        return model, info, status

    def snapshot(self):
        model = self.gather()[0]
        # "finished" is what progress.claim reads to see that this window is still running
        model.update(notice=self.notice, pending=self.pending, later=LATER_TEXT, finished=False)
        if model["older"]:
            model["older_text"] = UPDATE_TEXT
        return model

    def act(self, doc):
        with self.lock:
            do, host = doc.get("do"), doc.get("host")
            self.notice = None
            if do == "close":
                self.closed.set()
            elif do == "pending" and doc.get("action") in ACTIONS:
                self.pending = doc["action"]
            elif do == "open":
                self._open()
            elif do == "stop":
                self._stop()
            elif do in ("choose", "switch") and host in hosts.HOSTS:
                if host == "app" and hosts.read_desktop(self.env) is None:
                    self.notice = "The desktop app is not installed."
                else:
                    hosts.write_setting(host, self.env)
                    if do == "choose":
                        self._continue()
                    else:
                        self._switch()
            else:
                self.notice = "Unknown action."

    def _continue(self):
        """Run the button press that was waiting for the choice, unless the daemon still differs from it."""
        if self.pending is None:
            self.notice = "Saved."
        elif self.gather()[0]["mismatch"] is None:
            action, self.pending = self.pending, None
            self.notice = "Saved." if self.run(action) == 0 else "copperlint could not start."
        else:
            self.notice = "Saved. The running copperlint is another one: switch to use your choice."

    def _open(self):
        model, info, status = self.gather()
        if not model["running"]:
            self.notice = "copperlint is not running."
            return
        body = {"open_in": "app" if model["setting"] == "app" else "browser"}
        if status and status.get("this_kicad_session"):
            body["session"] = status["this_kicad_session"]
        code = hosts.request(info, "POST", "/api/v1/window", body, timeout=15.0)[0]
        self.notice = (
            "Opening the copperlint window." if code == 200 else f"Could not open the window ({code})."
        )

    def _shutdown(self):
        """True when the running daemon stopped. An older daemon cannot refuse while busy: never asked."""
        model, info, _ = self.gather()
        if not model["running"]:
            return True
        if not model["can_stop"]:
            self.notice = UPDATE_TEXT
            return False
        code, doc = hosts.request(info, "POST", "/api/v1/shutdown", {"if_idle": True}, timeout=10.0)
        if code == 409:
            error = doc.get("error")
            details = (error.get("details") if isinstance(error, dict) else None) or doc.get("details") or {}
            self.notice = BUSY_TEXT.format(n=len(details.get("busy_sessions") or []) or "some")
            return False
        if code != 200:
            self.notice = f"copperlint did not stop ({code})."
            return False
        deadline = time.monotonic() + STOP_WAIT_S
        while hosts.probe(self.env)[0] is not None:
            if time.monotonic() > deadline:
                self.notice = "copperlint is still stopping. Try again in a moment."
                return False
            time.sleep(0.2)
        return True

    def _stop(self):
        if self._shutdown():
            self.notice = "copperlint stopped."

    def _switch(self):
        model = self.gather()[0]
        if model["running"]:
            if model["mismatch"] is None:
                if self.pending is None:
                    self.notice = "Saved. The running copperlint already fits this choice."
                else:
                    self._continue()
                return
            if not self._shutdown():
                return
        action, self.pending = self.pending or "start", None
        ok = self.run(action) == 0
        self.notice = "Starting copperlint." if ok else "copperlint could not start."


# ---- the page -------------------------------------------------------------------------------------------


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>copperlint status</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style nonce="{nonce}">
body {{ font: 15px/1.45 system-ui, sans-serif; margin: 0; background: #f6f5f2; color: #1d1d1b; }}
main {{ max-width: 760px; margin: 48px auto; padding: 0 24px; }}
h1 {{ font-size: 20px; margin: 0 0 16px; }}
dl {{ display: grid; grid-template-columns: max-content 1fr; gap: 6px 16px; }}
dt {{ color: #5c5b57; }} dd {{ margin: 0; overflow-wrap: anywhere; }}
.box {{ border-radius: 6px; padding: 12px 14px; margin: 0 0 16px; background: #fdf0d5;
  border: 1px solid #ecd49a; }}
button {{ font: inherit; padding: 6px 14px; margin: 0 8px 8px 0; border-radius: 6px; cursor: pointer;
  border: 1px solid #b9b7b0; background: #fff; color: inherit; }}
button.main {{ background: #2f7d32; border-color: #2f7d32; color: #fff; }}
@media (prefers-color-scheme: dark) {{
  body {{ background: #1b1b1a; color: #e8e6e1; }} dt {{ color: #a9a7a0; }}
  .box {{ background: #3a2f17; border-color: #6b5626; }} button {{ background: #2a2a28; }}
}}
</style></head>
<body><main>
<h1>copperlint status</h1>
<div id="top"></div><dl id="rows"></dl><div id="buttons"></div>
</main>
<script nonce="{nonce}">
let done = false, misses = 0, last = "";
function el(tag, text, cls) {{ const e = document.createElement(tag); if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text; return e; }}
function end(text) {{ done = true; document.getElementById("rows").replaceChildren();
  document.getElementById("buttons").replaceChildren();
  document.getElementById("top").replaceChildren(el("p", text)); }}
function button(label, body, main) {{ const b = el("button", label, main ? "main" : "");
  b.addEventListener("click", () => act(body)); return b; }}
function render(s) {{
  const text = JSON.stringify(s);
  if (text === last) return;
  last = text;
  const top = document.getElementById("top"), rows = document.getElementById("rows"),
    btns = document.getElementById("buttons");
  top.replaceChildren(); rows.replaceChildren(); btns.replaceChildren();
  if (s.notice) top.append(el("div", s.notice, "box"));
  if (s.view === "first_run") top.append(el("p", "Who should run copperlint's background program?"),
    el("p", s.app_text), el("p", s.plugin_text), el("p", s.later));
  if (s.view === "no_app") top.append(el("div", "The desktop app is not installed.", "box"));
  if (s.view === "mismatch") top.append(el("div", s.mismatch_text, "box"),
    el("p", s.app_text), el("p", s.plugin_text), el("p", s.later));
  const row = (k, v) => rows.append(el("dt", k), el("dd", v));
  row("Background program", s.running ? "running" : "not running");
  if (s.running) {{
    row("Started by", s.host_label);
    if (s.exe) row("Program", s.exe);
    row("Port", s.port);
  }}
  if (s.daemon_version) row("Daemon version", s.daemon_version);
  row("Plugin version", s.plugin_version || "not installed");
  row("Desktop app version", s.app_version || "not installed");
  if (s.this_kicad !== null) row("This KiCad", s.this_kicad ? "connected" : "not connected");
  if (s.counts) {{
    row("Board sessions", s.counts.board_sessions);
    row("MCP clients", s.counts.mcp_clients);
    row("Window logins", s.counts.window_logins);
    row("Busy", s.busy ? "yes" : "no");
  }}
  row("Chosen host", s.setting_label || "not chosen");
  if (s.older) top.append(el("div", s.older_text, "box"));
  const kind = s.view === "mismatch" ? "switch" : "choose";
  if (s.view === "first_run" || s.view === "mismatch" || s.view === "no_app") {{
    if (s.app_installed) btns.append(button("Use the desktop app", {{do: kind, host: "app"}}, true));
    btns.append(button("Use the KiCad plugin", {{do: kind, host: "plugin"}}));
  }} else {{
    if (s.app_installed && s.setting !== "app")
      btns.append(button("Use the desktop app", {{do: "switch", host: "app"}}));
    if (s.setting !== "plugin")
      btns.append(button("Use the KiCad plugin", {{do: "switch", host: "plugin"}}));
  }}
  if (s.running) btns.append(button("Open the copperlint window", {{do: "open"}}));
  if (s.can_stop) btns.append(button("Stop", {{do: "stop"}}));
  btns.append(button("Close", {{do: "close"}}));
}}
async function act(body) {{
  const r = await fetch("act", {{method: "POST", mode: "same-origin",
    headers: {{"Content-Type": "application/json"}}, body: JSON.stringify(body)}}).catch(() => null);
  if (body.do === "close") return end("Closed. You can close this tab.");
  if (r && r.ok) render(await r.json());
}}
async function poll() {{
  if (done) return;
  try {{
    const r = await fetch("status", {{cache: "no-store"}});
    if (!r.ok) throw new Error(r.status);
    const s = await r.json(); misses = 0; if (!done) render(s);
  }} catch (e) {{
    if (++misses > 5) return end("The status window stopped. Press the copperlint status button in KiCad.");
  }}
  setTimeout(poll, 2000);
}}
poll();
</script></body></html>
"""


def make_server(window, token):
    base = f"/{token}/"

    class Handler(BaseHTTPRequestHandler):
        server_version = "copperlint-status"

        def log_message(self, *args):
            pass

        def _send(self, code, ctype, body, extra=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self):
            body = json.dumps(window.snapshot()).encode("utf-8")
            self._send(200, "application/json", body)

        def _path(self):
            """The part after the secret path, or None when the request is refused (answered here)."""
            if self.headers.get("Host", "") != f"127.0.0.1:{self.server.server_address[1]}":
                self._send(403, "text/plain", b"forbidden")
                return None
            path = self.path.split("?", 1)[0]
            if not hmac.compare_digest(path[: len(base)].encode(), base.encode()):
                self._send(404, "text/plain", b"not found")
                return None
            return path[len(base) :]

        def do_GET(self):
            path = self._path()
            if path == "":
                nonce = secrets.token_urlsafe(16)
                csp = (
                    f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
                )
                body = PAGE.format(nonce=nonce).encode("utf-8")
                self._send(200, "text/html; charset=utf-8", body, [("Content-Security-Policy", csp)])
            elif path == "status":
                window.seen = time.monotonic()
                self._json()
            elif path is not None:
                self._send(404, "text/plain", b"not found")

        def do_POST(self):
            # Read the body before any refusal: closing with unread bytes resets the connection on Windows,
            # and the caller then gets an error instead of the answer.
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = 0
            data = self.rfile.read(length) if 0 < length <= 4096 else b""
            path = self._path()
            if path is None:
                return
            if self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_address[1]}":
                return self._send(403, "text/plain", b"forbidden")
            if path != "act":
                return self._send(404, "text/plain", b"not found")
            try:
                doc = json.loads(data)
            except ValueError:
                doc = None
            if not isinstance(doc, dict):
                return self._send(400, "text/plain", b"bad request")
            try:
                window.act(doc)
            except OSError as exc:
                window.notice = f"That did not work ({type(exc).__name__})."
            self._json()

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


# ---- one window at a time -------------------------------------------------------------------------------


def claim_path():
    """One window per user and KiCad instance: a window keeps the KiCad environment it started with."""
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    kicad = os.environ.get("KICAD_API_SOCKET", "")
    tag = "-".join(hashlib.sha256(text.encode("utf-8")).hexdigest()[:12] for text in (user, kicad))
    return Path(tempfile.gettempdir()) / f"copperlint-status-{tag}.json"


def hand_over(url, action):
    """Tell the window that already runs which button press is waiting."""
    origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
    request = urllib.request.Request(
        url + "act",
        data=json.dumps({"do": "pending", "action": action}).encode("utf-8"),
        headers={"Origin": origin, "Content-Type": "application/json"},
    )
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5).close()
    except OSError:
        pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    pending = argv[0] if argv and argv[0] in ACTIONS else None
    window = Window(pending)
    token = secrets.token_urlsafe(24)
    server = make_server(window, token)
    url = f"http://127.0.0.1:{server.server_address[1]}/{token}/"
    lock = claim_path()
    other = progress.claim(lock, url)
    if other is not None:
        server.server_close()
        if pending:
            hand_over(other, pending)
        progress.open_browser(other)
        return 0
    try:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        progress.open_browser(url)
        while not window.closed.wait(1.0) and time.monotonic() - window.seen < IDLE_S:
            pass
        time.sleep(0.5)  # let the last answer go out
    finally:
        progress.release(lock, url)
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
