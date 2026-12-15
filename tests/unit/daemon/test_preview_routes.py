"""Preview before apply in the window: the placer, an assembly step and a fix show what they would do and
change nothing until the person presses Apply; Apply is one transaction, refused when the board changed."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from copperlint.bridge.model_backend import ModelBackend
from copperlint.core.model import Placement
from copperlint.daemon.board import BoardSession
from copperlint.daemon.jobs import JobRegistry
from copperlint.daemon.service import SessionContext, SessionSpec
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import patch_board, strip_copper

from .boards import FAST, FIXTURE
from .conftest import MakeServer
from .test_window_tools import Window

OFF_BOARD = ("C1", "C2", "C3")


@pytest.fixture
def win(make_server: MakeServer, tmp_path: Path) -> Window:
    """The window over the fixture without its copper, so every part may move, with three parts left beside
    the board (as an update from the schematic leaves new parts)."""
    text = FIXTURE.read_text(encoding="utf-8")
    read = parse_board(text)
    static, start = read.static, read.placement
    x = start.x.copy()
    for ref in OFF_BOARD:
        x[next(i for i, fp in enumerate(static.footprints) if fp.ref == ref)] += 150_000_000
    moved = Placement(
        x=x, y=start.y, rot=start.rot, side=start.side, locked=start.locked, outline=start.outline
    )
    board = tmp_path / "boards" / FIXTURE.name
    board.parent.mkdir(parents=True)
    board.write_text(
        strip_copper(patch_board(text, static, start, moved), [n.name for n in static.nets])[0],
        encoding="utf-8",
        newline="",
    )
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


def _done(w: Window, job: str, timeout: float = 120.0) -> dict[str, Any]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = w.get(f"/jobs/{job}").json()
        if v["status"] not in ("queued", "running"):
            return v
        time.sleep(0.1)
    raise AssertionError("job did not end")


def _poses(backend: ModelBackend) -> dict[str, tuple[int, int, int]]:
    return {p.uuid: (p.x, p.y, p.rot) for p in backend.footprints()}


def test_a_placer_preview_moves_nothing_until_apply(win: Window) -> None:
    before = _poses(win.backend)
    r = win.post("/place", {"mode": "scratch", "seed": 1, "preview": True})
    assert r.status == 200, r.body
    job = _done(win, r.json()["job"])
    assert job["status"] == "done", job
    res = job["result"]
    assert res["applied"] is False and res["preview"]["moves"], res
    mv = res["preview"]["moves"][0]
    assert set(mv) == {"ref", "from_mm", "to_mm", "rot_from", "rot_to", "dist_mm"}
    assert {"hard", "soft_cost"} <= set(res["preview"]["score_after_est"])
    assert _poses(win.backend) == before  # nothing reached KiCad
    start = res["start_state_hash"]

    # the agent's token cannot apply (or ask for) a preview
    assert win.agent_post("/place/apply", {"job": job["job"], "expected_state_hash": start}).status == 403
    assert win.agent_post("/place", {"mode": "scratch", "preview": True}).status == 403
    assert _poses(win.backend) == before

    ok = win.post("/place/apply", {"job": job["job"], "expected_state_hash": start})
    assert ok.status == 200, ok.body
    assert ok.json()["applied"] is True and ok.json()["txn_state"] == "committed"
    assert _poses(win.backend) != before
    # the preview is used up
    assert win.post("/place/apply", {"job": job["job"], "expected_state_hash": start}).status == 404


def test_apply_after_a_board_change_is_refused(win: Window) -> None:
    job = _done(win, win.post("/place", {"mode": "scratch", "seed": 1, "preview": True}).json()["job"])
    start = job["result"]["start_state_hash"]
    pose = win.backend.footprints()[0]
    win.backend.user_edit(pose.uuid, x=pose.x + 2_000_000)  # a person moves a part in KiCad
    time.sleep(0.6)
    after = _poses(win.backend)
    r = win.post("/place/apply", {"job": job["job"], "expected_state_hash": start})
    assert r.status == 409 and r.json()["error"]["code"] == "board_changed", r.body
    assert _poses(win.backend) == after


def test_apply_needs_the_state_the_person_saw(win: Window) -> None:
    job = _done(win, win.post("/place", {"mode": "scratch", "seed": 1, "preview": True}).json()["job"])
    assert win.post("/place/apply", {"job": job["job"]}).status == 400
    r = win.post("/place/apply", {"job": job["job"], "expected_state_hash": "sha256:other"})
    assert r.status == 409 and r.json()["error"]["code"] == "board_changed"
    assert win.post("/preview/discard", {"key": job["job"]}).json() == {"discarded": True}
    assert win.post("/place/apply", {"job": job["job"], "expected_state_hash": "x"}).status == 404


# ---- an assembly step, over a real board session ----------------------------------------------------------


def test_an_assembly_step_preview_writes_nothing_and_apply_is_one_commit(tmp_path: Path) -> None:
    from assembly_support import FAST_PARAMS, live_stripped

    from copperlint.daemon.errors import ServiceError

    from .test_assembly_runner import ready_card

    s, backend, _board = live_stripped(tmp_path, "i2c-moisture-sensor")
    who = "human:ui"
    try:
        assert s.propose_assembly({"start": "proposal", "ops": [FAST_PARAMS]}, "agent:t")["written"]
        card = ready_card(s)
        plan = s.assembly_plan_path()
        assert plan is not None
        plan_before, poses, commits = plan.read_bytes(), _poses(backend), len(backend.commits)
        args = {"answer": "accept", "step_id": card["step_id"], "preview": True}
        out = s.assembly_step(args, who, "person")
        assert out["kind"] == "step_preview" and out["applied"] is False and out["preview"]["moves"]
        assert (
            plan.read_bytes() == plan_before and _poses(backend) == poses and len(backend.commits) == commits
        )

        # a board change after the preview: refused, nothing written
        uuid = next(p.uuid for p in backend.footprints() if not p.locked)
        backend.user_edit(uuid, x=backend.pose(uuid).x + 3_000_000)
        time.sleep(0.6)
        with pytest.raises(ServiceError) as exc:
            s.assembly_step_apply(out["preview_id"], out["start_state_hash"], who, "person", None)
        assert exc.value.code == "board_changed"
        assert len(backend.commits) == commits

        # a fresh preview of the current card, then apply: one commit
        card = ready_card(s)
        out = s.assembly_step(
            {"answer": "accept", "step_id": card["step_id"], "preview": True}, who, "person"
        )
        done = s.assembly_step_apply(out["preview_id"], out["start_state_hash"], who, "person", None)
        assert done["result"] == "committed" and len(backend.commits) == commits + 1
        with pytest.raises(ServiceError) as gone:
            s.assembly_step_apply(out["preview_id"], out["start_state_hash"], who, "person", None)
        assert gone.value.code == "not_found"
        # only answers that move parts have a preview
        with pytest.raises(ServiceError) as skip:
            s.assembly_step({"answer": "skip", "step_id": "x", "preview": True}, who, "person")
        assert skip.value.code == "invalid_arguments"
    finally:
        s.close()


# ---- a fix of one finding ---------------------------------------------------------------------------------


def _fixable(w: Window) -> dict[str, Any]:
    from copperlint.mcp.tools import is_fixable

    body = w.get("/report.json").json()["body"]
    return next(v for v in body["violations"] if v["tier"] == "HARD" and is_fixable(v))


def test_a_fix_previews_first_and_applies_as_one_undo(win: Window) -> None:
    v = _fixable(win)
    index = next(
        i for i, f in enumerate(v["fix"]) if f["tool"] in ("move_inward", "place_adjacent", "move_to")
    )
    before = _poses(win.backend)
    commits = len(win.backend.commits)
    p = win.post("/fix/preview", {"violation": v["id"], "index": index})
    assert p.status == 200, p.body
    view = p.json()
    assert view["resolved"][0]["moves"] and view["fix"]["tool"] == v["fix"][index]["tool"]
    assert _poses(win.backend) == before and len(win.backend.commits) == commits
    assert win.agent_post("/fix/preview", {"violation": v["id"]}).status == 403
    assert (
        win.agent_post(
            "/fix/apply", {"violation": v["id"], "expected_state_hash": view["state_hash_before"]}
        ).status
        == 403
    )

    stale = win.post(
        "/fix/apply", {"violation": v["id"], "index": index, "expected_state_hash": "sha256:old"}
    )
    assert stale.status == 409 and stale.json()["error"]["code"] == "board_changed"
    assert _poses(win.backend) == before

    ok = win.post(
        "/fix/apply", {"violation": v["id"], "index": index, "expected_state_hash": view["state_hash_before"]}
    )
    assert ok.status == 200, ok.body
    assert ok.json()["applied"] is True and len(win.backend.commits) == commits + 1
    assert win.post("/fix/preview", {"violation": "no-such", "index": 0}).status == 404


def test_apply_of_a_step_that_raises_hard_is_rolled_back_by_the_gate(
    win: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _done(win, win.post("/place", {"mode": "scratch", "seed": 1, "preview": True}).json()["job"])
    start = job["result"]["start_state_hash"]
    before = _poses(win.backend)
    sess = win.run.daemon.get_session(win.sid)

    def counted(live: Any) -> int:  # the HARD count rises as soon as any part has moved
        return 0 if {p.uuid: (p.x, p.y, p.rot) for p in live.poses} == before else 99

    monkeypatch.setattr(sess._session, "hard_count", counted)  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    r = win.post("/place/apply", {"job": job["job"], "expected_state_hash": start})
    assert r.status == 200, r.body
    out = r.json()
    assert out["applied"] is False and out["txn_state"] != "committed", out
    assert _poses(win.backend) == before  # the gate rolled it back: nothing is left changed
