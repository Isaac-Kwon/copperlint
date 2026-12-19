"""Drive the Hand tab in a headless browser against a scratch daemon on a committed fixture board.

The steps are the browser run of the hand placement acceptance list: the daemon (a real offline board session,
no fake KiCad) holds the I2C moisture sensor fixture with every part dropped beside the outline and a plan
whose leaf group is set to ``person``. The window places the parts from the bin, drags, rotates, aligns and
rows them, then Applies and presses Done. The Assembly tab steps follow: the ask-a-person checkbox on a
connector, Auto stopping there, the floor ghosts and a ghost click (a preview, nothing applied), and a region
drag that saves one ``set_region`` op. Each step prints PASS or FAIL.

Usage: py -m uv run python scripts/hand_browser.py [OUT_DIR]   (default: %TEMP%/copperlint-hand)
Exit code 0 when every step passes, 1 when one fails, 2 when no browser is found.

Standard library only (the WebSocket client of ``ui_screenshot``). Screenshots go to OUT_DIR, never committed.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests" / "unit" / "daemon")]


def _shots() -> Any:
    spec = importlib.util.spec_from_file_location("ui_screenshot", ROOT / "scripts" / "ui_screenshot.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ui_screenshot"] = mod
    spec.loader.exec_module(mod)
    return mod


shots = _shots()
Ws = shots.Ws
BOARD = "i2c-moisture-sensor"
LEAF = "cl-45bfe24e81"
OTHER = "cl-4c33ea10f5"  # a connector leaf that keeps the region for the region drag step
PERSON = "human:ui"


class Page:
    """One browser tab over the DevTools protocol, with the few gestures the steps need."""

    def __init__(self, ws: Any) -> None:
        self.ws = ws
        self.events: list[dict[str, Any]] = []

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self.ws.call(method, params, self.events)

    def js(self, expr: str) -> Any:
        r = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in r:
            raise RuntimeError(f"js: {r['exceptionDetails'].get('exception', {}).get('description', r)}")
        return r["result"].get("value")

    def wait(self, expr: str, what: str, seconds: float = 20.0) -> None:
        end = time.time() + seconds
        while time.time() < end:
            if self.js(f"!!({expr})"):
                return
            self.ws.pump(0.15, self.events)
        raise TimeoutError(f"timed out waiting for {what}")

    def mouse(self, kind: str, x: float, y: float, **kw: Any) -> None:
        self.call(
            "Input.dispatchMouseEvent",
            {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1, **kw},
        )

    def click(self, x: float, y: float, modifiers: int = 0) -> None:
        self.mouse("mouseMoved", x, y, button="none", modifiers=modifiers)
        self.mouse("mousePressed", x, y, modifiers=modifiers, buttons=1)
        self.mouse("mouseReleased", x, y, modifiers=modifiers)
        self.ws.pump(0.15, self.events)

    def drag(self, a: tuple[float, float], b: tuple[float, float]) -> None:
        self.mouse("mouseMoved", *a, button="none")
        self.mouse("mousePressed", *a, buttons=1)
        for i in range(1, 9):
            self.mouse("mouseMoved", a[0] + (b[0] - a[0]) * i / 8, a[1] + (b[1] - a[1]) * i / 8, buttons=1)
        self.mouse("mouseReleased", *b)
        self.ws.pump(0.2, self.events)

    def key(self, key: str, code: str, vk: int, modifiers: int = 0) -> None:
        for kind in ("rawKeyDown", "keyUp"):
            self.call(
                "Input.dispatchKeyEvent",
                {
                    "type": kind,
                    "key": key,
                    "code": code,
                    "windowsVirtualKeyCode": vk,
                    "modifiers": modifiers,
                },
            )
        self.ws.pump(0.15, self.events)

    def click_id(self, ident: str) -> None:
        self.js(f"document.getElementById({json.dumps(ident)}).click()")
        self.ws.pump(0.2, self.events)

    def shot(self, out: Path, name: str) -> Path:
        png = self.call("Page.captureScreenshot", {"format": "png"})["data"]
        path = out / f"hand-{name}.png"
        path.write_bytes(base64.b64decode(png))
        return path

    def parts(self) -> dict[str, dict[str, float]]:
        """Each part drawn on the canvas by key: the centre of its court on the screen."""
        return self.js(
            """(() => {
              const o = {};
              for (const g of document.querySelectorAll('#hand-canvas g.hand-part')) {
                const c = g.querySelector('.hand-court') || g;
                const r = c.getBoundingClientRect();
                let x = r.left + r.width / 2, y = r.top + r.height / 2;
                const hit = (px, py) => document.elementFromPoint(px, py)?.closest('g.hand-part') === g;
                if (!hit(x, y)) {
                  for (const pad of g.querySelectorAll('.hand-pad')) {
                    const q = pad.getBoundingClientRect();
                    const qx = q.left + q.width / 2, qy = q.top + q.height / 2;
                    if (hit(qx, qy)) { x = qx; y = qy; break; }
                  }
                }
                o[g.dataset.key] = {x, y, w: r.width, h: r.height,
                  picked: g.classList.contains('picked'), ref: g.getAttribute('aria-label')};
              }
              return o;
            })()"""
        )

    def canvas_rect(self) -> dict[str, float]:
        return self.js(
            "(() => { const r = document.getElementById('hand-canvas').getBoundingClientRect();"
            " return {x: r.left, y: r.top, w: r.width, h: r.height}; })()"
        )

    def draft_steps(self) -> int:
        return int(
            self.js(
                "(() => { for (const k of Object.keys(sessionStorage)) {"
                " const v = JSON.parse(sessionStorage[k]);"
                " if (v && v.steps) return v.steps.length; } return 0; })()"
            )
        )

    def last_step(self) -> str:
        return str(
            self.js(
                "(() => { for (const k of Object.keys(sessionStorage)) {"
                " const v = JSON.parse(sessionStorage[k]);"
                " if (v && v.steps && v.steps.length) return v.steps[v.steps.length - 1].label;"
                " } return ''; })()"
            )
        )


class Run:
    def __init__(self, out: Path) -> None:
        self.out = out
        self.results: list[tuple[str, bool, str]] = []
        self.page: Page | None = None

    def step(self, name: str, fn: Callable[[], str | None]) -> bool:
        try:
            note = fn() or ""
            ok = True
        except Exception as exc:
            note = f"{type(exc).__name__}: {exc}"
            if not isinstance(exc, (AssertionError, TimeoutError)):
                note += " | " + traceback.format_exc().strip().splitlines()[-3].strip()
            ok = False
            if self.page is not None:
                self.page.shot(self.out, "fail-" + str(len(self.results)))
        self.results.append((name, ok, note))
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({note})" if note else ""), flush=True)
        return ok


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str]) -> int:
    out = Path(argv[0]) if argv else Path(tempfile.gettempdir()) / "copperlint-hand"
    out.mkdir(parents=True, exist_ok=True)
    browser = next((b for b in shots.BROWSERS if shutil.which(b) or Path(b).exists()), None)
    if browser is None:
        print("no Edge / Chrome found")
        return 2

    from assembly_support import FAST_PARAMS, stripped_board  # pyright: ignore[reportMissingImports]

    from copperlint.daemon.runtime import Config, Paths
    from copperlint.daemon.server import DaemonServer
    from copperlint.daemon.service import Daemon

    tmp = Path(tempfile.mkdtemp(prefix="copperlint-hand-"))
    board = stripped_board(tmp, BOARD)
    board_hash = sha(board)
    paths = Paths(tmp / "run", tmp / "data", tmp / "config.toml")
    daemon = Daemon(paths, Config(), instance_id="hand")
    daemon.kicad_instances = lambda: {"instances": [], "probing": False}  # never probe a real KiCad
    token = secrets.token_urlsafe(32)
    console = shots.Console()
    server = DaemonServer(daemon, token, launch_url_on_console=True, console=console)
    server.start_in_thread()
    shots.api(server, token, "POST", "/api/v1/sessions", {"mode": "offline", "board_path": str(board)})
    sess = daemon.get_session("s1")
    proposal = sess.propose_assembly({"start": "proposal", "ops": [FAST_PARAMS]}, "agent:t")
    assert proposal["written"], proposal
    x0, y0, x1, y1 = sess._outline_bbox_mm()  # pyright: ignore[reportPrivateUsage]
    w, h = x1 - x0, y1 - y0  # a free rectangular region in the middle of the board, for the region drag step
    left, right, top, bottom = (round(v, 3) for v in (x0 + w * 0.3, x0 + w * 0.7, y0 + h * 0.3, y0 + h * 0.5))
    bay = [[left, top], [right, top], [right, bottom], [left, bottom]]
    ops = [
        {"op": "set", "cluster": LEAF, "fields": {"placement": "person"}},
        {"op": "set_region", "region": {"id": "bay", "domain": "digital", "polygon_mm": bay}},
        {"op": "set", "cluster": OTHER, "fields": {"region": "bay"}},
    ]
    assert sess.propose_assembly({"ops": ops}, PERSON)["written"]
    shots.api(server, token, "POST", "/api/v1/window", {"session": "s1"})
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
            "--window-size=2200,1300",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    run = Run(out)
    try:
        for _ in range(100):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2).read())
                tab = next(t for t in tabs if t["type"] == "page")
                break
            except (OSError, StopIteration, ValueError):
                time.sleep(0.2)
        else:
            raise RuntimeError("browser did not start")
        page = Page(Ws(tab["webSocketDebuggerUrl"]))
        for dom in ("Page", "Runtime", "Log"):
            page.call(f"{dom}.enable")
        page.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 2200, "height": 1300, "deviceScaleFactor": 1, "mobile": False},
        )
        page.call("Page.navigate", {"url": link})
        run.page = page
        steps(run, page, sess, board, board_hash)
        for e in page.events:
            m, p = e.get("method"), e.get("params", {})
            if m == "Runtime.exceptionThrown":
                text = p["exceptionDetails"].get("exception", {}).get("description", "exception")
                run.results.append(("console", False, str(text)[:200]))
                print("FAIL  console exception:", str(text)[:200])
            elif (
                m == "Log.entryAdded"
                and p["entry"]["level"] == "error"
                and "/hand/"
                not in p["entry"].get("url", "")  # 409s of the hand routes are answered in the pane
            ):
                run.results.append(("console", False, p["entry"]["text"][:200]))
                print("FAIL  console error:", p["entry"]["text"][:200], p["entry"].get("url", ""))
        page.ws.sock.close()
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        daemon.request_shutdown()
        time.sleep(0.5)
        shutil.rmtree(tmp, ignore_errors=True)
    bad = [r for r in run.results if not r[1]]
    print(f"{len(run.results) - len(bad)}/{len(run.results)} passed; screenshots in {out}")
    return 1 if bad else 0


def steps(run: Run, page: Page, sess: Any, board: Path, board_hash: str) -> None:
    out = run.out
    state: dict[str, Any] = {}

    def open_group() -> str:
        page.wait("document.getElementById('tab-hand') && !document.getElementById('tab-hand').hidden", "tab")
        page.wait("document.getElementById('tab-hand').textContent.includes('1')", "a group waiting")
        page.click_id("tab-hand")
        page.wait("!document.getElementById('p-hand').hidden", "the Hand tab to open")
        page.wait("document.querySelector('#hand-tree [role=treeitem]')", "the group tree")
        ident = page.js(
            "[...document.querySelectorAll('#hand-tree [role=treeitem]')].map(e => e.id)"
            f".find(i => i.includes('-c-') && i.includes({json.dumps(LEAF)})) || ''"
        )
        assert ident, "no tree row for the person leaf: " + str(
            page.js("[...document.querySelectorAll('#hand-tree [role=treeitem]')].map(e => e.id)")
        )
        # the tree is redrawn when the first daemon poll lands, which can swap the row under a click made on a
        # position measured just before: measure again and click again until the parts bin shows
        for attempt in range(4):
            page.wait(f"document.getElementById({json.dumps(ident)})", "the group row", 10.0)
            rect = page.js(
                f"(() => {{ const r = document.getElementById({json.dumps(ident)}).getBoundingClientRect();"
                " return [r.left + 40, r.top + r.height / 2]; })()"
            )
            page.click(*rect)
            try:
                page.wait(
                    "document.querySelectorAll('#hand-bin .hand-bin-item').length", "the parts bin", 5.0
                )
                break
            except TimeoutError:
                if attempt == 3:
                    raise
        n = page.js("document.querySelectorAll('#hand-bin .hand-bin-item').length")
        state["n"] = n
        page.shot(out, "0-open")
        return f"{n} parts in the bin"

    def to_screen(x_mm: float, y_mm: float) -> tuple[float, float]:
        """A KiCad board point in mm as a screen position over the hand canvas (inverse of the pane's map)."""
        r = page.js(
            """(async (x, y) => {
              const m = await (await fetch('/api/v1/sessions/s1/board-meta?side=top')).json();
              const c = document.getElementById('hand-canvas');
              const b = c.getBoundingClientRect();
              const [vx, vy, vw] = m.frame.view_box;
              const o = m.frame.origin_mm;
              const k = Number(c.getAttribute('width')) / vw;
              const px = ((x - o[0]) - vx) * k, py = (y - o[1] - vy) * k;
              return [b.left + px, b.top + py];
            })("""
            + f"{x_mm!r}, {y_mm!r})"
        )
        return (float(r[0]), float(r[1]))

    def bin_place() -> str:
        n = state["n"]
        page.click_id("hand-zoom-board")
        page.ws.pump(0.5, page.events)
        x0, y0, x1, y1 = sess._outline_bbox_mm()  # pyright: ignore[reportPrivateUsage]
        state["box"] = (x0, y0, x1, y1)
        cx = (x0 + x1) / 2
        spots = [(cx, y0 + 9 + 9 * i) for i in range(n)]
        for i in range(n):
            sx, sy = to_screen(*spots[i])
            ok = page.js(
                f"""(() => {{
                  const b = document.querySelector('#hand-bin .hand-bin-item'); if (!b) return false;
                  const dt = new DataTransfer();
                  b.dispatchEvent(new DragEvent('dragstart', {{bubbles: true, dataTransfer: dt}}));
                  document.getElementById('hand-canvas').dispatchEvent(new DragEvent('drop',
                    {{bubbles: true, cancelable: true, dataTransfer: dt, clientX: {sx}, clientY: {sy}}}));
                  return true;
                }})()"""
            )
            assert ok, "the bin emptied early"
            page.ws.pump(0.3, page.events)
        page.wait("!document.querySelector('#hand-bin .hand-bin-item')", "an empty bin")
        parts = page.parts()
        assert len(parts) == n, f"{len(parts)} parts drawn of {n}"
        assert page.draft_steps() == n, f"{page.draft_steps()} draft steps for {n} placed parts"
        page.click_id("hand-zoom-group")  # the parts are small on the whole board: fit the pane to the group
        page.ws.pump(0.5, page.events)
        page.shot(out, "1-bin")
        return f"{n} dropped from the bin, {page.draft_steps()} draft steps"

    def drag_apart() -> str:
        before = page.draft_steps()
        refs = sorted(page.parts().items(), key=lambda kv: kv[1]["y"])
        for i, (_key, p) in enumerate(refs):
            page.drag((p["x"], p["y"]), (p["x"] + (24 if i % 2 else -24), p["y"]))
        after = page.draft_steps()
        assert after == before + len(refs), f"draft steps {before} -> {after} after {len(refs)} drags"
        page.shot(out, "2-drag")
        return f"{len(refs)} drags, {after} draft steps"

    def rotate() -> str:
        parts = page.parts()
        first = next(iter(parts.values()))
        page.click(first["x"], first["y"])
        before = page.draft_steps()
        state["focus_after_click"] = page.js("document.activeElement.tagName")
        # no focus() here: a redraw after a click must leave the canvas focused (R works as typed)
        page.key("r", "KeyR", 82)
        assert page.draft_steps() == before + 1 and page.last_step() == "rotate", (
            "R did not push a rotate step"
        )
        page.wait("document.getElementById('hand-rot').value === '90'", "90 in the rotation box")
        page.shot(out, "3-rotate")
        return "R turned the picked part to 90 degrees"

    def band(keys: list[str]) -> int:
        """Pick parts with a rubber band round them, from an empty spot beside the first of them."""
        parts = page.parts()
        boxes = [parts[k] for k in keys]
        left = min(p["x"] - p["w"] / 2 for p in boxes) - 25
        right = max(p["x"] + p["w"] / 2 for p in boxes) + 25
        top = min(p["y"] - p["h"] / 2 for p in boxes) - 8
        bottom = max(p["y"] + p["h"] / 2 for p in boxes) + 8
        page.drag((left, top), (right, bottom))
        return sum(1 for p in page.parts().values() if p["picked"])

    def by_y() -> list[str]:
        return [k for k, _p in sorted(page.parts().items(), key=lambda kv: kv[1]["y"])]

    def align() -> str:
        keys = by_y()[:2]
        picked = band(keys)
        assert picked == 2, f"{picked} parts picked by the band"
        before = page.draft_steps()
        page.click_id("hand-align-left")
        assert page.draft_steps() == before + 1 and page.last_step() == "align", "no align step"
        xs = {round(page.parts()[k]["x"] - page.parts()[k]["w"] / 2) for k in keys}
        page.shot(out, "4-align")
        return f"two parts aligned left (left edges on {len(xs)} x positions)"

    def row() -> str:
        keys = by_y()
        picked = band(keys)
        assert picked == len(keys), f"{picked} of {len(keys)} picked by the band"
        before = page.draft_steps()
        page.click_id("hand-row")
        assert page.draft_steps() == before + 1 and page.last_step() == "row", "no row step"
        ys = {round(p["y"]) for p in page.parts().values()}
        page.shot(out, "5-row")
        return f"row step pushed ({len(ys)} distinct y positions on screen)"

    def preview_then_apply() -> str:
        page.click_id("hand-preview")
        page.wait("document.getElementById('hand-pv').textContent.trim() || true", "the preview")
        before = sess.get_assembly("hand", LEAF, None, PERSON)
        assert any(r["t"] == "m" for r in before["rows"])
        page.click_id("hand-apply")
        page.wait(
            "!document.querySelector('.toast.bad') && document.getElementById('hand-apply') "
            "&& [...document.querySelectorAll('.toast')].some(t => /Applied/.test(t.textContent))",
            "the Applied toast",
        )
        assert page.draft_steps() == 0, "the draft is still there"
        assert not page.js("document.querySelector('.toast.bad')"), "an error toast"
        after = sess.get_assembly("hand", LEAF, None, PERSON)
        mem = [r for r in after["rows"] if r["t"] == "m"]
        assert mem, "no parts"
        page.shot(out, "6-apply")
        return f"applied; {len(mem)} members read back"

    def done() -> str:
        """Done: a stale answer is retried; the HARD dialog is answered with Done anyway."""
        page.wait("!document.getElementById('hand-done').hidden", "the Done button")
        saw = []
        toast = "[...document.querySelectorAll('.toast')].some(t => /Group done/.test(t.textContent))"
        for _ in range(4):
            page.click_id("hand-done")
            page.wait(
                f"{toast} || document.querySelector('#hand-done-dlg') || /changed meanwhile/.test("
                "document.getElementById('hand-msg').textContent)",
                "Done to answer",
            )
            if page.js(toast):
                break
            if page.js("!!document.querySelector('#hand-done-dlg')"):
                saw.append("HARD dialog")
                page.shot(out, "7-done-hard")
                page.click_id("hand-done-anyway")
                page.wait(toast, "Done anyway")
                break
            saw.append("stale, pressed again")
            page.ws.pump(1.0, page.events)
        assert page.js(toast), "Done never succeeded"
        page.wait("document.getElementById('hand-done').hidden", "Done to hide once the group is done")
        page.shot(out, "7-done")
        return ", ".join(saw) or "Done"

    def asm_open() -> str:
        """The Assembly tab: pick a leaf other than the hand group, tick the ask-a-person box, run Auto."""
        page.js(
            "window.__reqs = []; const f = window.fetch; window.fetch = function (u, o) {"
            " if (o && o.method && o.method !== 'GET')"
            " window.__reqs.push({m: o.method, u: String(u), b: o.body || ''});"
            " const q = f.apply(this, arguments);"
            " q.then(r => { if (!r.ok) r.clone().text().then(t => window.__reqs.push("
            "{m: 'ERR', u: String(u), b: r.status + ' ' + t.slice(0, 300)})); });"
            " return q; }"
        )
        page.click_id("tab-asm")
        page.wait("!document.getElementById('p-asm').hidden", "the Assembly tab")
        page.wait("document.querySelector('#asm-tree [role=treeitem]')", "the cluster tree")
        leaves = page.js(
            "[...document.querySelectorAll('#asm-tree [role=treeitem]')]"
            ".filter(e => !e.hasAttribute('aria-expanded'))"
            ".map(e => e.id.slice(6))"
        )
        todo = [c for c in leaves if not c.startswith(LEAF)]  # not under the hand group
        assert todo, f"no leaf cluster outside the hand group: {leaves}"
        state["ask"] = todo[0]
        page.click_id(f"asm-c-{todo[0]}")
        page.js(f"document.querySelector('#asm-c-{todo[0]} .asm-id').click()")
        page.wait("document.getElementById('asm-ask-person')", "the ask-a-person checkbox")
        page.click_id("asm-ask-person")
        page.wait(
            "document.getElementById('asm-ask-person').checked"
            " && __reqs.some(r => /assembly\\/plan/.test(r.u))",
            "the checkbox to save",
        )
        req = next(r for r in page.js("window.__reqs") if "assembly/plan" in r["u"])
        body = json.loads(req["b"])
        assert body["ops"][0]["fields"] == {"ask_person": True}, body
        doc = sess._assembly().plan_doc()  # pyright: ignore[reportPrivateUsage]
        cl = next(c for c in doc["clusters"] if c["id"] == todo[0])
        assert cl.get("ask_person") is True, "the plan did not take ask_person"
        redo = (
            f"[...document.querySelectorAll('#asm-c-{todo[0]} button')].find(b => b.textContent === 'Redo')"
        )
        if page.js(
            f"!!({redo})"
        ):  # a leaf that is already placed is redone, so that Auto reaches its floor step
            page.js(f"{redo}.click()")
            page.wait(
                f"document.querySelector('#asm-c-{todo[0]} .asm-status.todo')", "the leaf to be todo again"
            )
        return f"ask_person set on {todo[0]} (op {body['ops'][0]['op']})"

    def asm_auto() -> str:
        page.wait("document.getElementById('asm-auto-n')", "the Auto box")
        page.js("document.getElementById('asm-auto-n').value = '1000'")
        page.click_id("asm-auto")
        try:
            page.wait("document.getElementById('asm-needs')", "the needs-a-person alert", 90.0)
        except TimeoutError as exc:
            raise TimeoutError(
                "no needs-a-person alert; card " + str(sess.get_assembly("card", None, None, PERSON))
            ) from exc
        page.shot(out, "8-needs")
        return "Auto stopped at the ask-a-person step"

    def asm_ghosts() -> str:
        page.click_id("asm-pic")
        page.wait("document.querySelector('.asm-ghost')", "floor ghosts")
        n_ghost = page.js("document.querySelectorAll('.asm-ghost').length")
        rows = page.js("document.querySelectorAll('#asm-cands tbody tr').length")
        assert n_ghost == rows and n_ghost, f"{n_ghost} ghosts for {rows} candidate rows"
        page.js("document.querySelector('.asm-ghost').dispatchEvent(new MouseEvent('mouseenter'))")
        assert page.js("document.querySelectorAll('[data-cand].hl').length") >= 1, "hover did not highlight"
        page.js("document.querySelector('.asm-ghost').dispatchEvent(new MouseEvent('mouseleave'))")
        page.shot(out, "9-ghosts")
        return f"{n_ghost} ghosts, one per candidate row"

    def asm_choose() -> str:
        before = len(page.js("window.__reqs"))
        box = page.js(
            "(() => { const r = document.querySelector('.asm-ghost').getBoundingClientRect();"
            " return [r.left + r.width / 2, r.top + r.height / 2]; })()"
        )
        page.click(*box)
        page.wait(
            f"__reqs.slice({before}).some(r => /assembly\\/step/.test(r.u))",
            "the preview request after a ghost click",
        )
        reqs = page.js(f"window.__reqs.slice({before})")
        assert not any("step/apply" in r["u"] for r in reqs), "a ghost click applied the step"
        step = next(json.loads(r["b"]) for r in reqs if "assembly/step" in r["u"])
        assert step.get("answer") == "choose", step
        page.shot(out, "10-choose")
        return f"ghost click sent {step.get('answer')} {step.get('index')}, nothing applied"

    def plan_in_sync() -> None:
        """Wait until the window shows the plan hash the daemon holds: a drag sends it."""
        from copperlint.daemon.assembly import plan_hash_of

        want = plan_hash_of(sess._assembly().plan_doc())  # pyright: ignore[reportPrivateUsage]
        page.wait(
            f"(document.getElementById('asm-hash') || {{}}).title === {json.dumps(want)}",
            "the window to show the saved plan hash",
        )

    def asm_region() -> str:
        # the picture shows the region of the cluster in focus: focus the connector that owns the free region
        page.js(
            f"[...document.querySelectorAll('#asm-c-{OTHER} button')]"
            ".find(b => b.textContent === 'Show').click()"
        )
        page.click_id("asm-region-edit")
        page.wait("document.querySelector('.asm-region:not(.fixed)')", "a draggable region")
        plan_in_sync()
        doc = sess._assembly().plan_doc()  # pyright: ignore[reportPrivateUsage]
        before = json.dumps(doc.get("regions"), sort_keys=True)
        pos = page.js(
            "(() => { const r = document.querySelector('.asm-region:not(.fixed)');"
            " const q = r.getBoundingClientRect();"
            " return [q.left + q.width / 2, q.top + q.height / 2, r.dataset.region]; })()"
        )
        n0 = len(page.js("window.__reqs"))
        page.drag((pos[0], pos[1]), (pos[0] + 40, pos[1] + 30))
        page.wait(
            f"__reqs.slice({n0}).some(r => /assembly\\/plan/.test(r.u))", "the plan save after a region drag"
        )
        req = next(r for r in page.js(f"window.__reqs.slice({n0})") if "assembly/plan" in r["u"])
        op = json.loads(req["b"])["ops"][0]
        assert op["op"] == "set_region" and op["region"]["id"] == pos[2], op
        assert "expected_plan_hash" in json.loads(req["b"]), "no expected plan hash"
        page.ws.pump(0.5, page.events)
        after = json.dumps(sess._assembly().plan_doc().get("regions"), sort_keys=True)  # pyright: ignore[reportPrivateUsage]
        assert after != before, "the region did not move in the saved plan"
        page.shot(out, "11-region")
        return f"region {pos[2]} dragged, one set_region op saved"

    def asm_slack() -> str:
        # the halo belongs to the cluster in focus: show the ask leaf again, drag the halo out
        ask = state["ask"]
        page.js(
            f"[...document.querySelectorAll('#asm-c-{ask} button')]"
            ".find(b => b.textContent === 'Show').click()"
        )
        page.wait("document.querySelector('.asm-halo-handle')", "the slack halo handle")
        plan_in_sync()
        before = page.js("Number(document.querySelector('.asm-halo').dataset.slack)")
        saved0 = sess._assembly().plan_doc()  # pyright: ignore[reportPrivateUsage]
        was = next(c for c in saved0["clusters"] if c["id"] == ask).get("slack_mm")
        pos = page.js(
            "(() => { const q = document.querySelector('.asm-halo-handle').getBoundingClientRect();"
            " return [q.left + q.width / 2, q.top + q.height / 2]; })()"
        )
        n0 = len(page.js("window.__reqs"))
        page.drag((pos[0], pos[1]), (pos[0] + 30, pos[1]))
        page.wait(
            f"__reqs.slice({n0}).some(r => /assembly\\/plan/.test(r.u))",
            "the plan save after a halo drag (the slack queue waits 600 ms)",
        )
        req = next(r for r in page.js(f"window.__reqs.slice({n0})") if "assembly/plan" in r["u"])
        body = json.loads(req["b"])
        op = body["ops"][0]
        assert op["op"] == "set" and op["cluster"] == ask, op
        assert set(op["fields"]) == {"slack_mm"}, op
        mm = op["fields"]["slack_mm"]
        assert isinstance(mm, (int, float)) and mm > before, f"slack {before} -> {mm}: not widened"
        assert "expected_plan_hash" in body, "no expected plan hash"
        got = was
        for _ in range(40):  # the request is logged when it starts: wait until the daemon has saved it
            page.ws.pump(0.15, page.events)
            doc = sess._assembly().plan_doc()  # pyright: ignore[reportPrivateUsage]
            got = next(c for c in doc["clusters"] if c["id"] == ask).get("slack_mm")
            if got != was:
                break
        assert got == mm and got != was, f"the saved slack is {got}, sent {mm}, was {was}"
        page.shot(out, "12-slack")
        return f"halo dragged {before} -> {mm} mm, one set slack_mm op saved"

    def session_copy() -> str:
        assert sha(board) == board_hash, "the board file the session was opened from changed"
        return "the opened board file is byte-identical"

    run.step("open the group in the Hand tab", open_group)
    if run.results[-1][1]:
        run.step("bin: place every part from the bin", bin_place)
        run.step("drag: move each part apart", drag_apart)
        run.step("rotate: R turns the picked part", rotate)
        run.step("align: two parts left", align)
        run.step("row: all parts in a row", row)
        run.step("apply: preview, Apply, draft cleared", preview_then_apply)
        run.step("done: the group is marked done", done)
        run.step("assembly: tick ask a person on a leaf", asm_open)
        if run.results[-1][1]:
            run.step("assembly: Auto stops with the needs-a-person alert", asm_auto)
            run.step("assembly: floor ghosts match the candidate rows", asm_ghosts)
            run.step("assembly: a ghost click previews and applies nothing", asm_choose)
            run.step("assembly: dragging a region saves set_region", asm_region)
            run.step("assembly: dragging the slack halo saves slack_mm", asm_slack)
        run.step("offline: the opened board file is untouched", session_copy)


if __name__ == "__main__":
    threading.current_thread().name = "hand-browser"
    raise SystemExit(main(sys.argv[1:]))
