"""The window's tools for work that once needed a terminal: plan review and approval, fab profile, plan
import, datasheets and coding agent setup. Over real board sessions (fake KiCad holding a fixture board)."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

import pytest
from support.mkpdf import make_pdf

from copperlint.bridge.model_backend import ModelBackend
from copperlint.daemon import agent_setup
from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.jobs import JobRegistry
from copperlint.daemon.service import SessionContext, SessionSpec
from copperlint.intent.lint import loads_intent

from .boards import FAST, copy_board
from .conftest import MakeServer, Resp, Running

PLAN = (
    "schema: copperlint/intent@0\n"
    "project: {name: elsewhere}\n"
    "groups:\n"
    "  - {id: SENSE, components: [C1, C2], provenance: {by: ai, evidence: keep the sense caps together}, "
    "status: proposed}\n"
    "  - {id: BAD, components: [C99], provenance: {by: ai}, status: proposed}\n"
)


class Window:
    """A browser login on a live session over a fixture board."""

    backend: ModelBackend
    """The fake KiCad (a person's edits in it become holds)."""

    def __init__(self, run: Running, board: Path) -> None:
        self.run = run
        self.board = board
        self.cookie, self.csrf = run.login()
        r = run.request("POST", "/api/v1/sessions", body={"mode": "live", "kicad_socket": "ipc://fake"})
        assert r.status == 200, r.body
        self.sid = r.json()["session"]

    @property
    def intent(self) -> Path:
        return self.board.parent / "copperlint" / "design_intent.yaml"

    def get(self, path: str) -> Resp:
        return self.run.request("GET", self.url(path), bearer=None, cookie=self.cookie)

    def post(self, path: str, body: dict[str, Any] | None = None) -> Resp:
        return self.run.request(
            "POST",
            self.url(path),
            body=body or {},
            bearer=None,
            cookie=self.cookie,
            csrf=self.csrf,
            origin=f"http://127.0.0.1:{self.run.port}",
        )

    def agent_post(self, path: str, body: dict[str, Any]) -> Resp:
        """The same request with the daemon's bearer token, as an agent would send it."""
        return self.run.request("POST", self.url(path), body=body)

    def url(self, path: str) -> str:
        return path if path.startswith("/api/") else f"/api/v1/sessions/{self.sid}{path}"

    def stage(self, sid: str) -> dict[str, Any]:
        flow = self.get("/flow").json()
        return next(s for s in flow["stages"] if s["id"] == sid)


@pytest.fixture
def win(make_server: MakeServer, tmp_path: Path) -> Window:
    board = copy_board(tmp_path)
    backend = ModelBackend(board)

    def factory(spec: SessionSpec, ctx: SessionContext) -> BoardSession:
        def emit(type_: str, data: dict[str, Any]) -> None:
            ctx.emit(type_, **data)

        return BoardSession(
            ctx.sid,
            spec.mode,
            emit=emit,
            data_dir=ctx.paths.data_dir,
            tmp_dir=ctx.paths.tmp_dir,
            options=FAST,
            backend_factory=lambda: backend,
            job_registry=JobRegistry(),
        )

    w = Window(make_server(factory=factory), board)
    w.backend = backend
    return w


def test_the_flow_offers_a_window_button_for_every_stage_that_needed_a_terminal(win: Window) -> None:
    ops = {
        s["id"]: [a.get("op") for a in s["actions"] if a["kind"] == "ui"]
        for s in win.get("/flow").json()["stages"]
    }
    assert ops["fab"] == ["fab"]
    assert "import_plan" in ops["plan"]
    assert ops["approve"] == []  # nothing to approve yet
    assert "documents" in ops["datasheets"] or not ops["datasheets"]


def test_a_plan_is_brought_in_reviewed_and_approved_in_the_window(win: Window) -> None:
    before = win.board.read_bytes()
    dry = win.post("/intent/merge", {"text": PLAN, "write": False})
    assert dry.status == 200, dry.body
    d = dry.json()
    assert not d["written"] and d["changed"] and sorted(d["added"]) == ["groups/BAD", "groups/SENSE"]
    assert not win.intent.exists()

    wrote = win.post("/intent/merge", {"text": PLAN, "write": True}).json()
    assert wrote["written"] and win.intent.is_file()
    assert win.stage("approve")["status"] == "todo"
    assert any(a.get("op") == "approve" for a in win.stage("approve")["actions"])

    review = win.get("/intent/review").json()
    rows = {e["ref"]: e for e in review["entries"]}
    assert review["exists"] and review["proposed"] == 2
    assert rows["groups/SENSE"]["summary"] == "keep the sense caps together"
    assert rows["groups/SENSE"]["status"] == "proposed" and not rows["groups/SENSE"]["blocked"]

    r = win.post("/intent/approve", {"refs": ["groups/SENSE"], "by": "A. Designer"})
    assert r.status == 200, r.body
    assert r.json()["approved"] == ["groups/SENSE"]
    doc = loads_intent(win.intent.read_text(encoding="utf-8"))
    sense = next(g for g in doc["groups"] if g["id"] == "SENSE")
    assert sense["status"] == "approved" and sense["provenance"]["approved_by"] == "A. Designer"
    after = {e["ref"]: e for e in win.get("/intent/review").json()["entries"]}
    assert after["groups/SENSE"]["approved_by"] == "A. Designer"
    log = win.intent.with_suffix(".approvals.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(log) == 1 and json.loads(log[0])["entry"] == "groups/SENSE"
    assert win.board.read_bytes() == before


def test_approval_is_a_persons_action_in_the_window_only(win: Window) -> None:
    win.post("/intent/merge", {"text": PLAN, "write": True})
    as_agent = win.agent_post("/intent/approve", {"refs": ["groups/SENSE"], "by": "A. Designer"})
    assert as_agent.status == 403 and as_agent.json()["error"]["code"] == "forbidden"
    assert win.agent_post("/intent/fab", {"profile": "jlcpcb_4l_standard"}).status == 403
    assert win.post("/intent/approve", {"refs": ["groups/SENSE"], "by": "claude"}).status == 400
    assert win.post("/intent/approve", {"refs": ["groups/SENSE"]}).status == 400
    assert win.post("/intent/approve", {"by": "A. Designer"}).status == 400
    doc = loads_intent(win.intent.read_text(encoding="utf-8"))
    assert all(g["status"] == "proposed" for g in doc["groups"])


def test_a_plan_that_arrives_approved_is_refused(win: Window) -> None:
    approved = PLAN.replace("status: proposed}\n  - {id: BAD", "status: approved}\n  - {id: BAD")
    r = win.post("/intent/merge", {"text": approved, "write": True}).json()
    assert [x["ref"] for x in r["refused"]] == ["groups/SENSE"]
    bad = win.post("/intent/merge", {"text": "not: [yaml", "write": False})
    assert bad.status == 400


def test_the_fab_profile_is_chosen_from_the_list(win: Window) -> None:
    review = win.get("/intent/review").json()
    ids = [p["id"] for p in review["fab_profiles"]]
    assert "jlcpcb_4l_standard" in ids and review["fab_profile"] is None
    assert win.stage("fab")["status"] == "optional"
    r = win.post("/intent/fab", {"profile": "jlcpcb_4l_standard"})
    assert r.status == 200, r.body
    doc = loads_intent(win.intent.read_text(encoding="utf-8"))
    assert doc["project"]["fab_profile"] == "jlcpcb_4l_standard"
    assert win.stage("fab")["status"] == "done"
    assert win.post("/intent/fab", {"profile": "../../etc/passwd"}).status == 400
    assert win.post("/intent/fab", {"profile": None}).status == 200
    assert "fab_profile" not in loads_intent(win.intent.read_text(encoding="utf-8"))["project"]


def test_a_datasheet_is_added_from_a_picked_file(win: Window) -> None:
    pdf = make_pdf([["Place C1 within 2 mm of pin VIN."]])
    body = {"name": "ds.pdf", "data": base64.b64encode(pdf).decode(), "mpn": "TPS62130"}
    assert win.agent_post("/documents", body).status == 403
    r = win.post("/documents", body)
    assert r.status == 200, r.body
    out = r.json()
    assert out["doc"].startswith("sha256:") and out["mpn"] == "TPS62130" and out["kind"] == "pdf"
    store = win.run.daemon.paths.data_dir / "documents" / "index.jsonl"
    assert out["doc"] in store.read_text(encoding="utf-8")
    assert "parts" in win.get("/documents").json()
    junk = {"name": "x.pdf", "data": base64.b64encode(b"hello").decode()}
    assert win.post("/documents", junk).status == 400


def test_a_datasheet_body_may_exceed_the_usual_limit_but_other_routes_may_not(win: Window) -> None:
    big = b"%PDF-1.4\n" + b"0" * (1_400_000)
    body = {"name": "big.pdf", "data": base64.b64encode(big).decode()}
    r = win.post("/documents", body)
    assert r.status != 413, r.body
    r = win.post("/intent/merge", {"text": "x" * 1_200_000, "write": False})
    assert r.status == 413


# ---- coding agent setup ------------------------------------------------------------------------------------


class FakeClaude:
    def __init__(self, registered: bool = False, add_code: int = 0) -> None:
        self.registered = registered
        self.add_code = add_code
        self.calls: list[list[str]] = []

    def which(self, name: str) -> str | None:
        return "/usr/bin/claude" if name == "claude" else None

    def run(self, cmd: list[str], timeout: float) -> tuple[int, str]:
        self.calls.append(cmd)
        if cmd[1:3] == ["mcp", "get"]:
            return (0 if self.registered else 1), ""
        if cmd[1:3] == ["mcp", "add"]:
            self.registered = self.add_code == 0
            return self.add_code, "" if self.add_code == 0 else "boom"
        return 1, "unexpected"


def test_claude_code_is_registered_at_user_scope_with_this_python() -> None:
    fake = FakeClaude()
    st = agent_setup.status(which=fake.which, run=fake.run)
    assert st["claude"] and st["registered"] is False
    out = agent_setup.register_claude(which=fake.which, run=fake.run)
    assert out["registered"] and not out["already"]
    add = fake.calls[-1]
    assert add[:6] == ["/usr/bin/claude", "mcp", "add", "--scope", "user", "copperlint"]
    assert add[6] == "--" and add[-3:] == ["-m", "copperlint", "mcp-stdio"]
    again = agent_setup.register_claude(which=fake.which, run=fake.run)
    assert again["already"] and fake.calls[-1][1:3] == ["mcp", "get"]


def test_without_claude_code_the_setup_says_so() -> None:
    st = agent_setup.status(which=lambda _n: None, run=lambda c, t: (1, ""))
    assert st["claude"] is None and st["registered"] is None
    assert st["json"]["mcpServers"]["copperlint"]["args"][-1] == "mcp-stdio"
    with pytest.raises(ServiceError, match="not found"):
        agent_setup.register_claude(which=lambda _n: None)
    fake = FakeClaude(add_code=1)
    with pytest.raises(ServiceError, match="boom"):
        agent_setup.register_claude(which=fake.which, run=fake.run)


def test_a_windowless_python_is_swapped_for_the_console_one(tmp_path: Path) -> None:
    (tmp_path / "python.exe").write_bytes(b"")
    cmd = agent_setup.stdio_command(str(tmp_path / "pythonw.exe"))
    assert cmd[0] == str(tmp_path / "python.exe")
    assert agent_setup.stdio_command(str(tmp_path / "py3"))[0] == str(tmp_path / "py3")


def test_skills_are_installed_from_the_window_only(
    win: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    assert win.run.request("POST", "/api/v1/agent-setup/skills", body={}).status == 403
    r = win.post("/api/v1/agent-setup/skills", {"force": False})
    assert r.status == 200, r.body
    names = {s["name"]: s["result"] for s in r.json()["skills"]}
    assert names and set(names.values()) == {"installed"}
    assert (tmp_path / "claude" / "skills" / "copperlint-planner" / "SKILL.md").is_file()
    again = win.post("/api/v1/agent-setup/skills", {"force": False}).json()
    assert {s["result"] for s in again["skills"]} == {"skipped"}


# ---- start fresh: the switch "ignore the current placement" and the question about held parts -------------


def _keys(board: Path, *refs: str) -> list[str]:
    from copperlint.io.kicad_file.reader import parse_board

    fps = parse_board(board.read_text(encoding="utf-8")).static.footprints
    return [next(fp.key for fp in fps if fp.ref == r) for r in refs]


def _hold(win: Window, *refs: str) -> None:
    """A person drags these parts in KiCad: copperlint holds them."""
    from copperlint.io.kicad_file.reader import parse_board

    fps = parse_board(win.board.read_text(encoding="utf-8")).static.footprints
    for ref in refs:
        uuid = next(fp.fp_uuid for fp in fps if fp.ref == ref)
        win.backend.user_edit(uuid, x=win.backend.pose(uuid).x + 1_000_000)
    deadline = time.monotonic() + 5.0
    while len(win.get("/holds").json()["parts"]) < len(refs):
        assert time.monotonic() < deadline, "the drag was not noticed"
        time.sleep(0.03)


def _project(win: Window) -> dict[str, Any]:
    return loads_intent(win.intent.read_text(encoding="utf-8"))["project"]


def test_the_switch_is_written_to_the_intent_and_starts_the_flow_fresh(win: Window) -> None:
    before = win.board.read_bytes()
    assert "found_placement" not in win.get("/flow").json()
    r = win.post("/intent/found-placement", {"mode": "ignore"})
    assert r.status == 200, r.body
    assert r.json()["found_placement"] == "ignore" and r.json()["released"] == []
    assert _project(win)["found_placement"] == "ignore"
    flow = win.get("/flow").json()
    place = next(s for s in flow["stages"] if s["id"] == "place")
    assert flow["found_placement"] == "ignore" and place["status"] == "todo"
    assert (
        place["summary"].startswith("Starting fresh: ") and "(current positions ignored)" in place["summary"]
    )
    ui = [a for a in place["actions"] if a["kind"] == "ui"]
    assert ui[0]["op"] == "place" and ui[0]["args"] == {"mode": "scratch"}
    assert any(a["op"] == "found_placement" and a["args"] == {"mode": "keep"} for a in ui)
    assert next(s for s in flow["stages"] if s["id"] == "refine")["status"] == "waiting"
    # turning it off removes the field again: the file is as it was before the switch
    off = win.post("/intent/found-placement", {"mode": "keep"})
    assert off.status == 200 and off.json()["changed"]
    assert "found_placement" not in _project(win) and "found_placement" not in win.get("/flow").json()
    assert win.post("/intent/found-placement", {"mode": "keep"}).json()["changed"] is False
    assert win.board.read_bytes() == before  # it moves nothing and never writes the board


def test_the_switch_and_the_release_of_holds_are_a_persons_action(win: Window) -> None:
    c1, c2 = _keys(win.board, "C1", "C2")
    _hold(win, "C1", "C2")
    for body in ({"mode": "ignore"}, {"mode": "ignore", "release": [c1]}):
        r = win.agent_post("/intent/found-placement", body)
        assert r.status == 403 and r.json()["error"]["code"] == "forbidden"
    assert not win.intent.exists()
    assert len(win.get("/holds").json()["parts"]) == 2  # nothing was released


def test_the_held_parts_are_listed_and_the_person_chooses_which_to_release(win: Window) -> None:
    c1, c2, c3 = _keys(win.board, "C1", "C2", "C3")
    assert win.get("/holds").json() == {"session": win.sid, "parts": [], "pending": 0}
    _hold(win, "C1", "C2", "C3")
    held = win.get("/holds").json()
    assert [p["ref"] for p in held["parts"]] == ["C1", "C2", "C3"]
    assert [p["id"] for p in held["parts"]] == [c1, c2, c3]
    r = win.post("/intent/found-placement", {"mode": "ignore", "release": [c2]})
    assert r.status == 200, r.body
    assert r.json()["released"] == ["C2"]
    assert [p["ref"] for p in win.get("/holds").json()["parts"]] == ["C1", "C3"]  # the kept holds stay held
    assert win.get("/flow").json()["found_placement"] == "ignore"


def test_a_bad_request_changes_nothing(win: Window) -> None:
    _hold(win, "C1")
    assert win.post("/intent/found-placement", {"mode": "maybe"}).status == 400
    assert win.post("/intent/found-placement", {}).status == 400
    assert win.post("/intent/found-placement", {"mode": "ignore", "release": "C1"}).status == 400
    assert not win.intent.exists()
    assert [p["ref"] for p in win.get("/holds").json()["parts"]] == ["C1"]


# ---- clear the board: the one commit that keeps a HARD rise, a person's action only ------------------------


def _live_xy(win: Window) -> dict[str, tuple[int, int]]:
    return {p.uuid: (p.x, p.y) for p in win.backend.footprints()}


def test_clear_the_board_is_one_undo_step_and_keeps_the_hard_rise(win: Window) -> None:
    before_file = win.board.read_bytes()
    start = _live_xy(win)
    locked = next(iter(start))
    win.backend.user_edit(locked, locked=True)
    time.sleep(0.2)
    undo_before = len(win.backend.undo_stack)
    r = win.post("/clear-board", {})
    assert r.status == 200, r.body
    out = r.json()
    assert out["committed"] and out["expected_hard_rise"] and out["hard_after"] > out["hard_before"]
    assert "on purpose" in out["note"]
    assert out["found_placement"] == "ignore" and _project(win)["found_placement"] == "ignore"
    now = _live_xy(win)
    assert now[locked] == start[locked]  # a locked footprint never moves
    moved = [u for u in start if now[u] != start[u]]
    assert len(moved) == len(out["moved"]) == len(start) - 1
    assert len(win.backend.undo_stack) == undo_before + 1  # one transaction, one undo step
    assert win.get("/flow").json()["found_placement"] == "ignore"
    # undo in KiCad puts every part back
    win.backend.run_action("common.Interactive.undo")
    assert _live_xy(win) == start
    assert win.board.read_bytes() == before_file  # the user's board file is never written


def test_clear_the_board_is_deterministic(win: Window) -> None:
    first = win.post("/clear-board", {}).json()
    grid = _live_xy(win)
    win.backend.run_action("common.Interactive.undo")
    second = win.post("/clear-board", {}).json()
    assert first["moved"] == second["moved"] and _live_xy(win) == grid


def test_clear_the_board_asks_about_held_parts_and_keeps_the_rest(win: Window) -> None:
    c1, c2 = _keys(win.board, "C1", "C2")
    _hold(win, "C1", "C2")
    start = _live_xy(win)
    r = win.post("/clear-board", {"release": [c2]})
    assert r.status == 200, r.body
    out = r.json()
    assert "C1" not in out["moved"] and "C2" in out["moved"] and out["released"] == ["C2"]
    assert [p["ref"] for p in win.get("/holds").json()["parts"]] == ["C1"]
    by_ref = {p.ref: p.uuid for p in win.backend.footprints()}
    assert _live_xy(win)[by_ref["C1"]] == start[by_ref["C1"]]
    assert _live_xy(win)[by_ref["C2"]] != start[by_ref["C2"]]


def test_clear_the_board_is_a_persons_action_never_an_agents(win: Window) -> None:
    start = _live_xy(win)
    for body in ({}, {"release": []}):
        r = win.agent_post("/clear-board", body)
        assert r.status == 403 and r.json()["error"]["code"] == "forbidden"
    assert _live_xy(win) == start and not win.intent.exists()
    # the session refuses an agent actor itself, as a second line
    sess = win.run.daemon.get_session(win.sid)
    with pytest.raises(ServiceError, match="only a person"):
        sess.clear_board([], "agent:mcp1")
    assert _live_xy(win) == start


def test_clear_the_board_has_no_mcp_tool_cli_command_or_other_caller() -> None:
    root = Path(__file__).resolve().parents[3] / "src" / "copperlint"
    users = sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if "allow_hard_rise" in p.read_text(encoding="utf-8")
    )
    assert users == ["daemon/board.py", "session/transaction.py"]  # the exemption is named in two places only
    for part in ("mcp", "cli.py", "__main__.py"):
        for p in (root / part).rglob("*.py") if (root / part).is_dir() else [root / part]:
            if p.is_file():
                text = p.read_text(encoding="utf-8")
                assert "clear_board" not in text and "clear-board" not in text, p
