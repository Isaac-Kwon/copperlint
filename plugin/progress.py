"""copperlint's progress window for the KiCad actions. Standard library only.

launcher.py starts this detached, with KiCad's environment, for ``start`` and ``show`` and for every action
while copperlint is not installed in KiCad's plugin environment. It serves one page on 127.0.0.1 (random port,
random path, Host checked) and opens it in the browser before doing anything else, then:

1. installs the packages named by launcher.json's "requirements" into this interpreter's environment when they
   are not installed yet, with pip's output in the page (KiCad itself installs only an empty requirements.txt,
   because nothing of ours can show progress while KiCad runs pip);
2. runs `copperlint plugin-action <action> --progress` and shows each stage it reports;
3. says that the copperlint window opened in a new tab (the daemon opens it itself), or shows the error and
   what to do next.

One progress window at a time: pressing the button again while one runs shows that one again.
"""

import getpass
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import launcher  # noqa: E402

LOG_LINES = 400
LINGER_S = 600  # serve the final state this long at most when the page never comes to fetch it
SETTLE_S = 2.0  # after the page fetched the final state, before the server stops
STEP_TEXT = {
    "install": "Installing copperlint and its Python packages (first use only; a few minutes)",
    "daemon": "Starting the copperlint background program",
    "session": "Connecting to KiCad and reading the board",
    "window": "Opening the copperlint window",
    "lint": "Linting the board",
    "clear": "Removing the marker shapes",
}
INSTALL_HINT = (
    "copperlint could not install its Python packages. Check the internet connection (and proxy), then press "
    "the copperlint button again. If it keeps failing, use Recreate Plugin Environment in KiCad's "
    "preferences "
    "(Preferences > PCB Editor > Plugins, right-click the copperlint action)."
)
PIP_NEWS = ("Collecting", "Downloading", "Using cached", "Installing", "Successfully", "Requirement already")


def _no_window():
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class State:
    """What the page shows. Every method holds the lock; ``snapshot`` is the JSON the page polls."""

    def __init__(self, action, steps):
        self.lock = threading.Lock()
        self.action = action
        self.steps = [{"key": k, "text": STEP_TEXT.get(k, k), "status": "pending"} for k in steps]
        self.log = deque(maxlen=LOG_LINES)
        self.error = None
        self.hint = None
        self.window = None
        self.finished = False
        self.delivered = threading.Event()

    def _find(self, key):
        for s in self.steps:
            if s["key"] == key:
                return s
        s = {"key": key, "text": STEP_TEXT.get(key, key), "status": "pending"}
        self.steps.append(s)
        return s

    def begin(self, key, text=None):
        with self.lock:
            now = time.monotonic()
            for s in self.steps:
                if s["status"] == "running":
                    s["status"], s["ended"] = "done", now
            s = self._find(key)
            s.update(status="running", started=now, detail="")
            if text:
                s["text"] = text

    def detail(self, text):
        with self.lock:
            for s in self.steps:
                if s["status"] == "running":
                    s["detail"] = text

    def add_log(self, line):
        with self.lock:
            self.log.append(line)

    def fail(self, error, hint=None):
        with self.lock:
            now = time.monotonic()
            for s in self.steps:
                if s["status"] == "running":
                    s["status"], s["ended"] = "failed", now
            if self.error is None:
                self.error, self.hint = error, hint

    def finish(self, window=None):
        with self.lock:
            now = time.monotonic()
            if self.error is None:
                for s in self.steps:
                    if s["status"] == "running":
                        s["status"], s["ended"] = "done", now
            self.window = window if self.error is None else None
            self.finished = True

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            steps = []
            for s in self.steps:
                row = {
                    "key": s["key"],
                    "text": s["text"],
                    "status": s["status"],
                    "detail": s.get("detail", ""),
                }
                if "started" in s:
                    row["seconds"] = int(s.get("ended", now) - s["started"])
                steps.append(row)
            return {
                "action": self.action,
                "steps": steps,
                "log": list(self.log),
                "error": self.error,
                "hint": self.hint,
                "window": self.window,
                "finished": self.finished,
            }


# ---- the work -------------------------------------------------------------------------------------------


def _child_env(keep_kicad):
    env = dict(os.environ)
    if not keep_kicad:
        env = {k: v for k, v in env.items() if not k.startswith("KICAD_API_")}
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _lines(proc):
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").rstrip()
        if line:
            yield line


def install(state, here, doc, popen=subprocess.Popen, prefix=None):
    """pip-install the packaged requirements into this environment. True when it worked."""
    state.begin("install")
    req = here / doc["requirements"]
    args = [
        *[sys.executable, "-m", "pip", "install", "--no-input", "--disable-pip-version-check"],
        *["--only-binary", ":all:", "--require-virtualenv", "--progress-bar", "off", "-r", str(req)],
    ]
    try:
        proc = popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=_child_env(keep_kicad=False),
            creationflags=_no_window(),
        )
    except OSError as exc:
        state.fail(f"pip could not start: {exc}", INSTALL_HINT)
        return False
    for line in _lines(proc):
        state.add_log(line)
        if line.lstrip().startswith(PIP_NEWS):
            state.detail(line.strip())
    if proc.wait() != 0:
        state.fail("Installing copperlint's Python packages failed.", INSTALL_HINT)
        return False
    marker = Path(prefix or sys.prefix) / launcher.MARKER
    try:
        marker.write_text(
            json.dumps({"requirements_sha256": launcher.requirements_hash(here, doc)}) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        state.add_log(f"could not record the install in {marker}: {exc}")
    return True


def run_action(state, doc, action, popen=subprocess.Popen):
    """``plugin-action <action> --progress``; its JSON lines drive the page. Returns ``"opened"`` when the
    daemon opened the copperlint window, ``"console"`` when it printed the link on its own console, or
    None."""
    args = [*launcher.command_of(doc), "plugin-action", action, "--progress"]
    try:
        proc = popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=_child_env(keep_kicad=True),
            creationflags=_no_window(),
        )
    except OSError as exc:
        state.fail(f"copperlint could not start ({exc}).", "Run: copperlint install-plugin")
        return None
    window = None
    for line in _lines(proc):
        try:
            msg = json.loads(line)
        except ValueError:
            msg = None
        if not isinstance(msg, dict):
            state.add_log(line)
        elif "step" in msg:
            state.begin(str(msg["step"]), msg.get("text"))
        elif "window" in msg:
            window = "console" if msg["window"] == "console" else "opened"
        elif "error" in msg:
            state.fail(str(msg["error"]))
    code = proc.wait()
    if code != 0:
        state.fail(f"copperlint stopped with exit code {code}.", "The details below say why.")
        return None
    return window


def plan(action, need_install, env):
    steps = ["install"] if need_install else []
    steps.append("daemon")
    if env.get("KICAD_API_SOCKET"):
        steps.append("session")
    steps.append("window" if action in ("start", "show") else action)
    return steps


def work(state, here, doc, action, need_install, popen=subprocess.Popen):
    window = None
    try:
        if need_install and not install(state, here, doc, popen):
            return
        window = run_action(state, doc, action, popen)
    except Exception as exc:  # the page must always end, never spin forever
        state.fail(f"unexpected error: {exc!r}")
    finally:
        state.finish(window)


# ---- the page -------------------------------------------------------------------------------------------


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>copperlint</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style nonce="{nonce}">
body {{ font: 15px/1.45 system-ui, sans-serif; margin: 0; background: #f6f5f2; color: #1d1d1b; }}
main {{ max-width: 760px; margin: 48px auto; padding: 0 24px; }}
h1 {{ font-size: 20px; margin: 0 0 4px; }} p.sub {{ margin: 0 0 24px; color: #5c5b57; }}
ol {{ list-style: none; padding: 0; margin: 0 0 20px; }}
li {{ display: grid; grid-template-columns: 24px 1fr auto; gap: 4px 10px; padding: 10px 0;
  border-bottom: 1px solid #e3e1db; }}
li .mark {{ font-weight: 700; text-align: center; }}
li .secs {{ color: #5c5b57; font-variant-numeric: tabular-nums; }}
li .detail {{ grid-column: 2 / 4; color: #5c5b57; font-size: 13px; overflow-wrap: anywhere; }}
li.pending {{ color: #8a8983; }} li.done .mark {{ color: #2f7d32; }} li.failed .mark {{ color: #b3261e; }}
li.running .mark {{ animation: spin 1s linear infinite; display: inline-block; }}
@keyframes spin {{ to {{ transform: rotate(360deg); }} }}
.box {{ border-radius: 6px; padding: 12px 14px; margin: 0 0 16px; }}
.err {{ background: #fce8e6; border: 1px solid #f1b8b2; }}
.ok {{ background: #e6f4ea; border: 1px solid #b7dfc1; }}
pre {{ background: #1d1d1b; color: #e8e6e1; padding: 12px; border-radius: 6px; max-height: 320px;
  overflow: auto;
  font-size: 12px; white-space: pre-wrap; overflow-wrap: anywhere; }}
@media (prefers-color-scheme: dark) {{
  body {{ background: #1b1b1a; color: #e8e6e1; }} p.sub, li .secs, li .detail {{ color: #a9a7a0; }}
  li {{ border-color: #33322f; }} li.pending {{ color: #77756f; }}
  .err {{ background: #3a1d1b; border-color: #6b2b26; }} .ok {{ background: #1c3322; border-color: #2d5a37; }}
}}
[hidden] {{ display: none !important; }}
</style></head>
<body><main>
<h1>copperlint</h1>
<p class="sub" id="sub">Getting ready. The copperlint window opens in a new tab when everything is done.</p>
<div class="box err" id="err" hidden><strong id="errtext"></strong><div id="hint"></div></div>
<div class="box ok" id="ok" hidden></div>
<ol id="steps"></ol>
<details id="logbox" hidden><summary>Details</summary><pre id="log"></pre></details>
</main>
<script nonce="{nonce}">
const MARK = {{pending: "\\u25CB", running: "\\u25D4", done: "\\u2713", failed: "\\u2717"}};
const DONE = {{lint: "Lint finished. The findings are in the copperlint window and on the overlay layer.",
  clear: "The marker shapes are removed."}};
const WINDOW = {{opened: "The copperlint window opened in a new browser tab.",
  console: "The link to the copperlint window is on the console of the copperlint daemon."}};
let misses = 0;
function el(tag, cls, text) {{ const e = document.createElement(tag); if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text; return e; }}
function render(s) {{
  const ol = document.getElementById("steps"); ol.replaceChildren();
  for (const st of s.steps) {{
    const li = el("li", st.status);
    li.append(el("span", "mark", MARK[st.status] || ""), el("span", "", st.text),
      el("span", "secs", st.seconds === undefined ? "" : st.seconds + " s"));
    if (st.detail && st.status === "running") li.append(el("span", "detail", st.detail));
    ol.append(li);
  }}
  const log = document.getElementById("log"), box = document.getElementById("logbox");
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  log.textContent = s.log.join("\\n"); box.hidden = s.log.length === 0;
  if (atEnd) log.scrollTop = log.scrollHeight;
  if (s.error) {{
    document.getElementById("err").hidden = false;
    document.getElementById("errtext").textContent = s.error;
    document.getElementById("hint").textContent = s.hint || "";
    document.getElementById("sub").textContent = "copperlint did not start.";
    box.open = true;
  }} else if (s.finished) {{
    const ok = document.getElementById("ok"); ok.hidden = false;
    ok.textContent = (WINDOW[s.window] || DONE[s.action] || "Done.") + " You can close this tab.";
    document.getElementById("sub").textContent = "";
  }}
}}
async function poll() {{
  let s;
  try {{
    const r = await fetch("status", {{cache: "no-store"}});
    if (!r.ok) throw new Error(r.status);
    s = await r.json(); misses = 0;
  }} catch (e) {{
    if (++misses > 10) {{ document.getElementById("sub").textContent =
      "The progress helper stopped. Press the copperlint button in KiCad again."; return; }}
    setTimeout(poll, 1000); return;
  }}
  render(s);
  if (!s.finished) setTimeout(poll, 500);
}}
poll();
</script></body></html>
"""


def make_server(state, token):
    page_path, status_path = f"/{token}/", f"/{token}/status"

    class Handler(BaseHTTPRequestHandler):
        server_version = "copperlint-progress"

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

        def do_GET(self):
            port = self.server.server_address[1]
            if self.headers.get("Host", "") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return self._send(403, "text/plain", b"forbidden")
            path = self.path.split("?", 1)[0]
            if hmac.compare_digest(path, page_path):
                nonce = secrets.token_urlsafe(16)
                csp = (
                    f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
                )
                body = PAGE.format(nonce=nonce).encode("utf-8")
                return self._send(200, "text/html; charset=utf-8", body, [("Content-Security-Policy", csp)])
            if hmac.compare_digest(path, status_path):
                snap = state.snapshot()
                self._send(200, "application/json", json.dumps(snap).encode("utf-8"))
                if snap["finished"]:
                    state.delivered.set()
                return None
            return self._send(404, "text/plain", b"not found")

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


# ---- one window at a time -------------------------------------------------------------------------------


def claim_path():
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    tag = hashlib.sha256(user.encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"copperlint-progress-{tag}.json"


def _running(url):
    """True when another progress window answers at ``url`` and is not finished yet."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "status", timeout=2) as r:
            return not json.loads(r.read().decode("utf-8")).get("finished", True)
    except Exception:
        return False


def claim(path, url):
    """Record this window as the running one. Returns the URL of another running window instead, if any."""
    for _ in range(3):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            try:
                other = json.loads(path.read_text(encoding="utf-8")).get("url")
            except (OSError, ValueError, AttributeError):
                other = None
            if isinstance(other, str) and other != url and _running(other):
                return other
            try:
                path.unlink()
            except OSError:
                pass
            continue
        except OSError:
            return None
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"url": url}, fh)
        return None
    return None


def release(path, url):
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("url") == url:
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def open_browser(url):
    if not webbrowser.open(url):
        launcher.message(f"copperlint could not open your browser. Open this address: {url}")


# ---- main -----------------------------------------------------------------------------------------------


def main(argv=None, here=HERE):
    argv = sys.argv[1:] if argv is None else argv
    action = argv[0] if argv else "start"
    try:
        doc = launcher.load(here)
    except (OSError, ValueError):
        launcher.message("copperlint is not set up for this plugin. Run: copperlint install-plugin")
        return 2
    token = secrets.token_urlsafe(24)
    need_install = not launcher.installed(here, doc)
    state = State(action, plan(action, need_install, os.environ))
    server = make_server(state, token)
    url = f"http://127.0.0.1:{server.server_address[1]}/{token}/"
    lock = claim_path()
    other = claim(lock, url)
    if other is not None:
        server.server_close()
        open_browser(other)
        return 0
    try:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        open_browser(url)
        work(state, here, doc, action, need_install)
        state.delivered.wait(LINGER_S)
        time.sleep(SETTLE_S)  # let the last poll finish
    finally:
        release(lock, url)
        server.shutdown()
        server.server_close()
    return 0 if state.error is None else 2


if __name__ == "__main__":
    raise SystemExit(main())
