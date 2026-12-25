"""The flow in a board session: the stages of the open board, a person's skips, and the placer job that
applies its result as one undoable step."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from jsonschema import Draft202012Validator

import copperlint.solver.place as place_mod
from copperlint.bridge.model_backend import ModelBackend
from copperlint.core.model import Placement
from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.jobs import JobRegistry
from copperlint.flow.state import state_path
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import patch_board, strip_copper

from .boards import FAST, FIXTURE, ROOT, Events, live_session, offline_session, wait_for

SCHEMA = json.loads((ROOT / "schemas" / "flow.schema.json").read_text(encoding="utf-8"))


def _valid(doc: dict[str, Any]) -> dict[str, Any]:
    body = {k: v for k, v in doc.items() if k != "running"}
    errors = sorted(Draft202012Validator(SCHEMA).iter_errors(body), key=str)
    assert not errors, errors
    return doc


JOB_S = 300.0
"""Upper bound on one placer job: seconds alone, a minute or more while the whole suite runs in parallel."""


def _job_done(session: Any, job: str) -> dict[str, Any]:
    return wait_for(lambda: (j := session.job(job))["status"] in ("done", "failed") and j, timeout=JOB_S)


def test_a_live_session_shows_its_flow(tmp_path: Path) -> None:
    s, _backend, _ev, board = live_session(tmp_path)
    try:
        f = _valid(s.flow())
        assert f["mode"] == "live" and f["board"] == str(board)
        assert f["current"] == "plan"
        assert f["running"] == {"place": None, "drc": None}
        ops = {a.get("op") for st in f["stages"] for a in st["actions"]}
        assert {"place", "drc"} <= ops
    finally:
        s.close()


def test_a_skip_is_written_beside_the_board_and_never_into_it(tmp_path: Path) -> None:
    s, _ev, board = offline_session(tmp_path)
    try:
        before = board.read_bytes()
        f = _valid(s.skip_stage("plan", "A. Designer", "plan later", True))
        assert {st["id"]: st["status"] for st in f["stages"]}["plan"] == "skipped"
        assert state_path(board).is_file()
        assert board.read_bytes() == before
        with pytest.raises(ServiceError, match="cannot be skipped"):
            s.skip_stage("place", "A. Designer", "", True)
        f = s.skip_stage("plan", None, "", False)
        assert f["current"] == "plan"
    finally:
        s.close()


OFF_BOARD = ("C1", "C2", "C3")


def _unrouted_session(tmp_path: Path) -> tuple[BoardSession, Events, Path]:
    """A live session on the fixture without its tracks, vias and zone fills, so every part may move, and
    with three parts left beside the board, as an update from the schematic leaves new parts."""
    text = FIXTURE.read_text(encoding="utf-8")
    read = parse_board(text)
    static, start = read.static, read.placement
    x = start.x.copy()
    for ref in OFF_BOARD:
        x[next(i for i, fp in enumerate(static.footprints) if fp.ref == ref)] += 150_000_000
    moved = Placement(
        x=x, y=start.y, rot=start.rot, side=start.side, locked=start.locked, outline=start.outline
    )
    text = patch_board(text, static, start, moved)
    board = tmp_path / "boards" / FIXTURE.name
    board.parent.mkdir(parents=True)
    board.write_text(strip_copper(text, [n.name for n in static.nets])[0], encoding="utf-8", newline="")
    backend = ModelBackend(board)
    events = Events()
    session = BoardSession(
        "s3",
        "live",
        emit=events,
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "run" / "tmp",
        options=FAST,
        backend_factory=lambda: backend,
        job_registry=JobRegistry(),
    )
    return session, events, board


def test_a_routed_board_keeps_its_parts_and_says_why(tmp_path: Path) -> None:
    s, _backend, _ev, _board = live_session(tmp_path)
    try:
        j = _job_done(s, s.run_placer("scratch", 1, "human:ui"))
        r = j["result"]
        assert j["status"] == "done" and not r["applied"] and r["moved_refs"] == []
        assert r["frozen"].get("routed_copper", 0) > 0
    finally:
        s.close()


def test_the_placer_job_applies_one_undoable_step(tmp_path: Path) -> None:
    s, ev, board = _unrouted_session(tmp_path)
    try:
        before = board.read_bytes()
        place = next(st for st in s.flow()["stages"] if st["id"] == "place")
        assert place["status"] == "todo" and place["details"]["off_board"] == list(OFF_BOARD)
        job = s.run_placer("scratch", 1, "human:ui")
        j = _job_done(s, job)
        assert j["status"] == "done", j
        r = j["result"]
        assert r["mode"] == "scratch" and r["seed"] == 1
        assert r["applied"] and r["moved_refs"] and r["txn_state"] == "committed", r
        assert r["state_hash_after"] != r["start_state_hash"]
        assert r["checkpoint"] >= 1
        assert r["score_after"]["hard"] < r["score_before"]["hard"]
        assert {st["id"]: st["status"] for st in s.flow()["stages"]}["place"] == "done"
        assert board.read_bytes() == before
        assert any(e.get("kind") == "place" and e.get("status") == "done" for e in ev.of("job"))
        assert s.flow()["running"]["place"] is None
    finally:
        s.close()


def test_parts_dragged_beside_the_board_are_placed_and_lose_their_hold(tmp_path: Path) -> None:
    """After an update from the schematic the user drops the new parts beside the board: that drag holds
    them, but a part off the board is parked, not placed. The placer places it and its hold ends; a part
    locked in KiCad stays where it is."""
    s, _ev, board = _unrouted_session(tmp_path)
    try:
        static = parse_board(board.read_text(encoding="utf-8")).static
        fp = {f.ref: f for f in static.footprints}
        backend: Any = s._bridge._backend  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
        for ref in OFF_BOARD:  # the drop: each parked part moves a little and stays off the board
            uuid = fp[ref].fp_uuid
            backend.user_edit(uuid, x=backend.pose(uuid).x + 1_000_000)
        wait_for(lambda: all(c["held"] for c in s.components() if c["ref"] in OFF_BOARD), timeout=10.0)
        s.lock([fp["C3"].key], "human:ui")
        c3 = backend.pose(fp["C3"].fp_uuid)
        j = _job_done(s, s.run_placer("scratch", 1, "human:ui"))
        assert j["status"] == "done", j
        r = j["result"]
        assert r["applied"] and {"C1", "C2"} <= set(r["moved_refs"]) and "C3" not in r["moved_refs"], r
        held = {c["ref"]: c["held"] for c in s.components()}
        assert not held["C1"] and not held["C2"]
        after = backend.pose(fp["C3"].fp_uuid)
        assert (after.x, after.y, after.rot) == (c3.x, c3.y, c3.rot)  # locked: left where the user put it
    finally:
        s.close()


def test_a_parked_part_held_during_the_run_stays_put_and_keeps_its_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _ev, board = _unrouted_session(tmp_path)
    try:
        static = parse_board(board.read_text(encoding="utf-8")).static
        fp = {f.ref: f for f in static.footprints}
        backend: Any = s._bridge._backend  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
        for ref in OFF_BOARD:
            uuid = fp[ref].fp_uuid
            backend.user_edit(uuid, x=backend.pose(uuid).x + 1_000_000)
        wait_for(lambda: all(c["held"] for c in s.components() if c["ref"] in OFF_BOARD), timeout=10.0)
        mine = fp["C1"].fp_uuid
        pose = backend.pose(mine)
        real = place_mod.place

        def hold_then_place(*a: Any, **k: Any) -> Any:
            res = real(*a, **k)
            sess = s._session  # pyright: ignore[reportPrivateUsage]
            assert sess is not None
            sess.session_held.add(mine)  # a person holds the parked part while the placer runs
            s._held_on_purpose.add(mine)  # pyright: ignore[reportPrivateUsage]
            return res

        monkeypatch.setattr(place_mod, "place", hold_then_place)
        j = _job_done(s, s.run_placer("scratch", 1, "human:ui"))
        assert j["status"] == "done", j
        assert "C1" not in j["result"]["moved_refs"] and "C2" in j["result"]["moved_refs"], j
        after = backend.pose(mine)
        assert (after.x, after.y, after.rot) == (pose.x, pose.y, pose.rot)
        assert mine in s._session.held()  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
    finally:
        s.close()


def test_a_board_change_during_the_run_applies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _backend, _ev, _board = live_session(tmp_path)
    try:
        ref = next(c["ref"] for c in s.components() if not c["locked"] and not c["held"])

        def fake_place(static: Any, placement: Any, *a: Any, **k: Any) -> Any:
            s.apply(
                [{"tool": "nudge", "args": {"ref": ref, "dx_mm": 1.0, "dy_mm": 0.0}}],
                None,
                None,
                False,
                "human:t",
            )
            return SimpleNamespace(placement=placement, moved=(0,), unplaceable=[])

        monkeypatch.setattr(place_mod, "place", fake_place)
        j = _job_done(s, s.run_placer("improve", 1, "human:ui"))
        assert j["status"] == "failed" and j["error"]["code"] == "stale_state"
    finally:
        s.close()


def test_a_paused_agent_cannot_start_the_placer(tmp_path: Path) -> None:
    s, _backend, _ev, _board = live_session(tmp_path)
    try:
        s.pause_agents()
        with pytest.raises(ServiceError) as exc:
            s.run_placer("improve", 1, "agent:t")
        assert exc.value.code == "paused"
        with pytest.raises(ServiceError, match="mode must be"):
            s.run_placer("everything", 1, "human:ui")
    finally:
        s.close()
