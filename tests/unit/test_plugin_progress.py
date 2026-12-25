"""The plugin's progress window (plugin/progress.py): page server, first-use install, stages, one at a
time."""

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"


def load_progress() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cl_progress", PLUGIN / "progress.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


progress: Any = load_progress()


class FakeProc:
    def __init__(self, lines: list[str], code: int = 0) -> None:
        self.stdout = io.BytesIO("".join(line + "\n" for line in lines).encode("utf-8"))
        self.code = code

    def wait(self) -> int:
        return self.code


class FakePopen:
    def __init__(self, lines: list[str], code: int = 0) -> None:
        self.lines, self.code = lines, code
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, args: list[str], **kw: Any) -> FakeProc:
        self.calls.append((args, kw))
        return FakeProc(self.lines, self.code)


def get(port: int, path: str, host: str | None = None) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("GET", path, skip_host=True)
    conn.putheader("Host", host or f"127.0.0.1:{port}")
    conn.endheaders()
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, dict(r.getheaders()), body


@pytest.fixture
def served() -> Any:
    state = progress.State("start", ["install", "daemon", "session", "window"])
    server = progress.make_server(state, "TOKEN")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield state, server.server_address[1]
    server.shutdown()
    server.server_close()


def test_the_page_is_served_only_on_its_secret_path_and_loopback_host(served: Any) -> None:
    state, port = served
    code, headers, body = get(port, "/TOKEN/")
    assert code == 200 and headers["Content-Type"].startswith("text/html")
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "connect-src 'self'" in csp
    nonce = csp.split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">' in body.decode()
    assert headers["Referrer-Policy"] == "no-referrer" and headers["Cache-Control"] == "no-store"
    assert get(port, "/WRONG/")[0] == 404
    assert get(port, "/TOKEN/status", host="evil.example")[0] == 403  # DNS rebinding
    code, _, body = get(port, "/TOKEN/status")
    doc = json.loads(body)
    assert code == 200 and [s["key"] for s in doc["steps"]] == ["install", "daemon", "session", "window"]
    assert all(s["status"] == "pending" for s in doc["steps"]) and not doc["finished"]
    assert not state.delivered.is_set()


def test_the_page_script_never_builds_html_from_the_status() -> None:
    page = progress.PAGE
    assert "innerHTML" not in page and "insertAdjacentHTML" not in page and "eval(" not in page
    assert "location.replace" not in page and "s.url" not in page  # the page never holds a launch link


def test_stages_advance_and_the_final_state_is_delivered(served: Any) -> None:
    state, port = served
    state.begin("install")
    state.detail("Downloading numpy-2.3.5-cp311-cp311-win_amd64.whl (12.9 MB)")
    snap = json.loads(get(port, "/TOKEN/status")[2])
    assert snap["steps"][0]["status"] == "running" and "numpy" in snap["steps"][0]["detail"]
    state.begin("daemon", "Starting it")
    state.finish("opened")
    snap = json.loads(get(port, "/TOKEN/status")[2])
    assert [s["status"] for s in snap["steps"]] == ["done", "done", "pending", "pending"]
    assert snap["steps"][1]["text"] == "Starting it"
    assert snap["window"] == "opened" and snap["finished"] and "url" not in snap
    # The handler sets the event after it wrote the response, so the client can see the body first.
    assert state.delivered.wait(5)


def test_a_failure_keeps_the_first_error_and_says_no_window_opened() -> None:
    state = progress.State("start", ["daemon", "window"])
    state.begin("daemon")
    state.fail("daemon did not start", "see the log")
    state.fail("copperlint stopped with exit code 2.")
    state.finish("opened")
    snap = state.snapshot()
    assert snap["error"] == "daemon did not start" and snap["hint"] == "see the log"
    assert snap["window"] is None and snap["steps"][0]["status"] == "failed"


def test_install_runs_pip_for_the_package_list_without_the_kicad_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KICAD_API_TOKEN", "KICAD-SECRET")
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc://x")
    (tmp_path / "pkgs.txt").write_text("copperlint==1.2.3\n")
    doc = {"command": ["{python}", "-m", "copperlint"], "requirements": "pkgs.txt"}
    prefix = tmp_path / "venv"
    prefix.mkdir()
    pip = FakePopen(
        ["Collecting copperlint==1.2.3", "  Downloading copperlint-1.2.3-py3-none-any.whl (2 MB)"]
    )
    state = progress.State("start", ["install", "daemon"])
    assert progress.install(state, tmp_path, doc, pip, prefix)
    args, kw = pip.calls[0]
    assert args[:4] == [sys.executable, "-m", "pip", "install"]
    assert args[-2:] == ["-r", str(tmp_path / "pkgs.txt")]
    assert "--only-binary" in args and ":all:" in args and "--require-virtualenv" in args
    assert not any(k.startswith("KICAD_API_") for k in kw["env"])
    assert kw["stdin"] == subprocess.DEVNULL
    snap = state.snapshot()
    assert "Downloading copperlint" in snap["steps"][0]["detail"] and len(snap["log"]) == 2
    launcher = sys.modules["launcher"]
    marker = json.loads((prefix / launcher.MARKER).read_text())
    assert marker == {"requirements_sha256": launcher.requirements_hash(tmp_path, doc)}


def test_a_failed_install_says_what_to_do_and_records_nothing(tmp_path: Path) -> None:
    (tmp_path / "pkgs.txt").write_text("copperlint==1.2.3\n")
    doc = {"command": ["{python}", "-m", "copperlint"], "requirements": "pkgs.txt"}
    prefix = tmp_path / "venv"
    prefix.mkdir()
    pip = FakePopen(["ERROR: Could not find a version that satisfies the requirement"], code=1)
    state = progress.State("start", ["install", "daemon"])
    assert not progress.install(state, tmp_path, doc, pip, prefix)
    snap = state.snapshot()
    assert "failed" in snap["error"] and "internet" in snap["hint"]
    assert snap["steps"][0]["status"] == "failed" and "Could not find" in snap["log"][0]
    assert not (prefix / sys.modules["launcher"].MARKER).exists()


def test_the_action_reports_stages_and_the_opened_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KICAD_API_TOKEN", "T0K")
    lines = [
        json.dumps({"step": "daemon", "text": "Starting the copperlint background program"}),
        json.dumps({"step": "session", "text": "Connecting to KiCad and reading the board"}),
        "a stray warning on stderr",
        json.dumps({"step": "window", "text": "Opening the copperlint window"}),
        json.dumps({"window": "opened"}),
        json.dumps({"done": True}),
    ]
    child = FakePopen(lines)
    state = progress.State("start", ["daemon", "session", "window"])
    window = progress.run_action(state, {"command": ["py", "-m", "copperlint"]}, "start", child)
    assert window == "opened"
    args, kw = child.calls[0]
    assert args == ["py", "-m", "copperlint", "plugin-action", "start", "--progress"]
    assert kw["env"]["KICAD_API_TOKEN"] == "T0K"  # the action needs it; it is never in argv
    state.finish(window)
    snap = state.snapshot()
    assert [s["status"] for s in snap["steps"]] == ["done", "done", "done"]
    assert snap["log"] == ["a stray warning on stderr"]


def test_an_action_error_reaches_the_page() -> None:
    child = FakePopen([json.dumps({"step": "daemon"}), json.dumps({"error": "daemon did not start"})], code=2)
    state = progress.State("start", ["daemon", "window"])
    assert progress.run_action(state, {"command": ["py"]}, "start", child) is None
    assert state.snapshot()["error"] == "daemon did not start"
    old = FakePopen(["usage: copperlint plugin-action: error: unrecognized arguments: --progress"], code=2)
    state = progress.State("start", ["daemon", "window"])
    assert progress.run_action(state, {"command": ["py"]}, "start", old) is None
    snap = state.snapshot()
    assert "exit code 2" in snap["error"] and "unrecognized" in snap["log"][0]


def test_the_plan_lists_every_stage_before_it_starts() -> None:
    assert progress.plan("start", True, {"KICAD_API_SOCKET": "x"}) == [
        "install",
        "daemon",
        "session",
        "window",
    ]
    assert progress.plan("show", False, {}) == ["daemon", "window"]
    assert progress.plan("lint", False, {"KICAD_API_SOCKET": "x"}) == ["daemon", "session", "lint"]


def test_a_second_press_shows_the_running_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "claim.json"
    assert progress.claim(path, "http://127.0.0.1:1/a/") is None
    monkeypatch.setattr(progress, "_running", lambda url: True)
    assert progress.claim(path, "http://127.0.0.1:2/b/") == "http://127.0.0.1:1/a/"
    monkeypatch.setattr(progress, "_running", lambda url: False)  # the old one is gone: take over
    assert progress.claim(path, "http://127.0.0.1:2/b/") is None
    progress.release(path, "http://127.0.0.1:1/a/")  # not ours any more: left alone
    assert json.loads(path.read_text())["url"] == "http://127.0.0.1:2/b/"
    progress.release(path, "http://127.0.0.1:2/b/")
    assert not path.exists()


def test_main_opens_the_page_first_and_hands_it_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json, sys, time\n"
        "assert sys.argv[1:] == ['plugin-action', 'start', '--progress'], sys.argv\n"
        "time.sleep(0.5)\n"
        "print(json.dumps({'step': 'daemon', 'text': 'Starting'}), flush=True)\n"
        "print(json.dumps({'window': 'console'}), flush=True)\n"
        "print(json.dumps({'done': True}), flush=True)\n"
    )
    (tmp_path / "launcher.json").write_text(json.dumps({"command": [sys.executable, str(probe)]}))
    monkeypatch.setattr(progress, "claim_path", lambda: tmp_path / "claim.json")
    monkeypatch.setattr(progress, "SETTLE_S", 0)
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    seen: dict[str, Any] = {"snaps": []}

    def browser(url: str) -> None:
        port = int(url.split(":")[2].split("/")[0])
        path = "/" + url.split("/", 3)[3]
        seen["page"] = get(port, path)[0]

        def poll() -> None:
            for _ in range(200):
                snap = json.loads(get(port, path + "status")[2])
                seen["snaps"].append(snap)
                if snap["finished"]:
                    return
                time.sleep(0.05)

        threading.Thread(target=poll, daemon=True).start()

    monkeypatch.setattr(progress, "open_browser", browser)
    assert progress.main(["start"], here=tmp_path) == 0
    assert seen["page"] == 200
    first, last = seen["snaps"][0], seen["snaps"][-1]
    assert not first["finished"]  # the page was up before the action ended
    assert last["window"] == "console" and last["error"] is None
    assert not (tmp_path / "claim.json").exists()
