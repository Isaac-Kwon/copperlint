"""Placer jobs for agents: progress while running, cancel, the time cap and the mode chosen from the board."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import copperlint.solver.place as place_mod
from copperlint.daemon.errors import ServiceError
from copperlint.placing import choose_mode
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.explain import PLACE_STAGES, Recorder

from .boards import wait_for
from .test_flow_session import JOB_S, OFF_BOARD, _job_done, _unrouted_session  # pyright: ignore[reportPrivateUsage]


def test_choose_mode_follows_the_share_of_parts_outside_the_outline() -> None:
    assert choose_mode(10, 6)[0] == "scratch"
    assert choose_mode(10, 5)[0] == "improve"  # exactly half is not more than half
    assert choose_mode(10, 0)[0] == "improve"


def test_choose_mode_is_scratch_while_the_found_placement_is_ignored() -> None:
    mode, why = choose_mode(10, 0, True)  # a placed board: nothing lies outside the outline
    assert mode == "scratch" and "found_placement" in why and "ignore" in why
    assert choose_mode(10, 10, True)[0] == "scratch"
    assert choose_mode(10, 0, False)[0] == "improve"
    assert choose_mode(0, 0)[0] == "improve"
    assert choose_mode(640, 600) == ("scratch", "600 of 640 movable parts lie outside the board outline")


def test_the_recorder_stops_at_the_next_budget_check_after_a_cancel() -> None:
    flag = {"stop": False}
    rec = Recorder(SimpleNamespace(), PlaceConfig(), cancel=lambda: flag["stop"])  # type: ignore[arg-type]
    assert rec.spend(3) and rec.total_candidates == 3 and not rec.cancelled
    flag["stop"] = True
    assert not rec.spend() and rec.cancelled and rec.exhausted and rec.stop_reason() == "cancelled"
    flag["stop"] = False
    assert not rec.spend()  # stays stopped
    assert rec.total_candidates == 3


def test_progress_names_the_stage_and_counts_candidates() -> None:
    rec = Recorder(SimpleNamespace(), PlaceConfig(max_candidates=500))  # type: ignore[arg-type]
    p = rec.progress()
    assert p["stage"] == "preparing" and p["stage_index"] == 0 and p["candidates_max"] == 500
    rec.records.append(SimpleNamespace(name="legalise", candidates=0))  # type: ignore[arg-type]
    rec.total_candidates = 42
    p = rec.progress()
    assert (p["stage"], p["stage_index"], p["stages"], p["candidates_used"]) == ("legalise", 3, 5, 42)
    assert p["stages"] == len(PLACE_STAGES)


def test_a_job_shows_progress_and_a_cancel_applies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _ev, board = _unrouted_session(tmp_path)
    seen: dict[str, Any] = {}

    def slow_place(
        static: Any, placement: Any, *a: Any, cancel: Any = None, on_recorder: Any = None, **k: Any
    ) -> Any:
        rec = Recorder(static, PlaceConfig(max_candidates=100), cancel=cancel)
        on_recorder(rec)
        rec.records.append(SimpleNamespace(name="initial", candidates=0))  # type: ignore[arg-type]
        deadline = time.monotonic() + 30
        while rec.spend() and time.monotonic() < deadline:
            time.sleep(0.01)
        seen["cancelled"] = rec.cancelled
        return SimpleNamespace(placement=placement, moved=(0,), unplaceable=[], recorder=rec)

    monkeypatch.setattr(place_mod, "place", slow_place)
    try:
        before = board.read_bytes()
        job = s.run_placer(None, 1, "agent:t", time_cap_s=60.0)
        v = wait_for(
            lambda: (j := s.job(job))["status"] == "running" and j.get("progress") and j, timeout=10.0
        )
        assert (
            v["launch"]["mode_chosen"] is True and "movable parts lie outside" in v["launch"]["mode_reason"]
        )
        p = wait_for(
            lambda: (j := s.job(job))["progress"]["stage"] == "initial" and j["progress"], timeout=10.0
        )
        assert (
            p["stage_index"] == 2 and p["stages"] == 5 and p["candidates_max"] == 100 and p["elapsed_s"] >= 0
        )
        out = s.cancel_job(job)
        assert out["status"] == "cancelled" and "progress" not in out
        assert out["result"]["applied"] is False and out["result"]["txn_state"] == "none"
        assert seen["cancelled"] is True
        assert board.read_bytes() == before
        assert s.flow()["running"]["place"] is None
        assert s.cancel_job(job)["status"] == "cancelled"  # a second cancel changes nothing
        with pytest.raises(ServiceError) as exc:
            s.cancel_job(s.request_checkpoint("review", "look", "agent:t"))
        assert exc.value.code == "invalid_arguments"
    finally:
        s.close()


def test_no_mode_picks_from_the_board_and_says_why(tmp_path: Path) -> None:
    s, _ev, _board = _unrouted_session(tmp_path)
    try:
        j = _job_done(s, s.run_placer(None, 1, "human:ui"))
        assert j["status"] == "done", j
        r = j["result"]
        assert r["mode_chosen"] is True and r["mode"] in ("improve", "scratch")
        assert "of" in r["mode_reason"] and "movable parts lie outside the board outline" in r["mode_reason"]
        j2 = _job_done(s, s.run_placer("improve", 1, "human:ui"))
        assert j2["result"]["mode_chosen"] is False and j2["result"]["mode"] == "improve"
    finally:
        s.close()


def test_the_time_cap_returns_the_incumbent_as_one_whole_step(tmp_path: Path) -> None:
    s, _ev, _board = _unrouted_session(tmp_path)
    try:
        j = _job_done(s, s.run_placer("scratch", 1, "agent:t", time_cap_s=0.001))
        assert j["status"] == "done", j
        r = j["result"]
        assert r["time_capped"] is True and r["stopped"] == "time_cap" and r["time_cap_s"] == 0.001
        assert r["txn_state"] in ("committed", "rolled_back", "none")  # whole or not at all
        j2 = _job_done(s, s.run_placer("improve", 1, "agent:t"))
        assert j2["result"]["time_capped"] is False and j2["result"]["time_cap_s"] is None
        with pytest.raises(ServiceError) as exc:
            s.run_placer("improve", 1, "agent:t", time_cap_s=0)
        assert exc.value.code == "invalid_arguments"
    finally:
        s.close()


def test_the_time_cap_state_is_whole_or_not_at_all(tmp_path: Path) -> None:
    s, _ev, _board = _unrouted_session(tmp_path)
    try:
        before = s.info()["placement_hash"]
        j = _job_done(s, s.run_placer("scratch", 1, "agent:t", time_cap_s=0.001))
        r = j["result"]
        assert r["time_capped"] is True and r["stopped"] == "time_cap"
        info = s.info()
        assert info["txn"] is None or info["txn"]["state"] != "open"  # nothing is left half applied
        if r["txn_state"] == "committed":
            assert r["applied"] is True and info["placement_hash"] != before
        else:
            assert r["applied"] is False and info["placement_hash"] == before
    finally:
        s.close()


def test_a_cancel_after_the_step_started_applies_the_whole_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from copperlint.daemon.board import BoardSession

    s, _ev, _board = _unrouted_session(tmp_path)
    real = BoardSession._apply_placed  # pyright: ignore[reportPrivateUsage]
    seen: dict[str, Any] = {}

    def cancel_then_apply(self: Any, *a: Any, **k: Any) -> Any:
        for job in self._jobs.running():
            job.cancel.set()  # the cancel arrives once the step has begun
        seen["asked"] = True
        return real(self, *a, **k)

    monkeypatch.setattr(BoardSession, "_apply_placed", cancel_then_apply)
    try:
        before = s.info()["placement_hash"]
        j = _job_done(s, s.run_placer("scratch", 1, "agent:t"))
        assert seen["asked"] and j["status"] == "done", j
        r = j["result"]
        assert r["applied"] is True and r["txn_state"] == "committed"
        assert s.info()["placement_hash"] != before
        assert s.cancel_job(j["job"], "agent:t")["status"] == "done"  # too late: it stays as it ended
    finally:
        s.close()


def test_a_cancel_before_the_step_started_applies_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _ev, _board = _unrouted_session(tmp_path)
    real = place_mod.place

    def place_then_cancel(*a: Any, **k: Any) -> Any:
        res = real(*a, **k)
        for job in s._jobs.running():  # pyright: ignore[reportPrivateUsage]
            job.cancel.set()  # after the search, before the step begins
        return res

    monkeypatch.setattr(place_mod, "place", place_then_cancel)
    try:
        before = s.info()["placement_hash"]
        job = s.run_placer("scratch", 1, "agent:t")
        j = wait_for(
            lambda: (v := s.job(job))["status"] in ("done", "failed", "cancelled") and v, timeout=JOB_S
        )
        assert j["status"] == "cancelled" and j["result"]["applied"] is False
        assert s.info()["placement_hash"] == before
    finally:
        s.close()


def test_cancel_job_is_for_the_callers_board_session_and_for_agent_started_jobs(tmp_path: Path) -> None:
    s, _ev, _board = _unrouted_session(tmp_path)
    try:
        reg = s._jobs  # pyright: ignore[reportPrivateUsage]
        other = reg.new("place", "s77", actor="agent:t")  # a job of another board session
        with pytest.raises(ServiceError) as exc:
            s.cancel_job(other.id, "agent:t")
        assert exc.value.code == "not_found" and not other.cancel.is_set()
        human = reg.new("place", s.sid, actor="human:ui")  # started by a person
        reg.update(human, "running")
        with pytest.raises(ServiceError) as exc:
            s.cancel_job(human.id, "agent:t")
        assert exc.value.code == "forbidden" and "person" in exc.value.message
        assert not human.cancel.is_set() and human.status == "running"
        mine = reg.new("place", s.sid, actor="agent:t")
        reg.update(mine, "done", result={"applied": True})
        assert s.cancel_job(mine.id, "agent:t")["status"] == "done"
        reg.update(human, "done")
        assert s.cancel_job(human.id, "human:ui")["status"] == "done"  # a person may cancel their own
    finally:
        s.close()


def test_the_placer_does_not_move_parts_of_a_pending_bulk_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from copperlint.session.transaction import BulkChange

    s, _ev, _board = _unrouted_session(tmp_path / "a")
    try:
        free = _job_done(s, s.run_placer("improve", 1, "agent:t"))["result"]
        moved = [r for r in free["moved_refs"] if r not in OFF_BOARD]  # parked parts may always be placed
    finally:
        s.close()
    assert moved, "the placer must move something on this board for the test to mean anything"
    s, _ev, _board = _unrouted_session(tmp_path / "b")
    try:
        sess = s._session  # pyright: ignore[reportPrivateUsage]
        assert sess is not None
        uuids = tuple(sorted(s._uuids_of([c["id"] for c in s.components() if c["ref"] in moved])))  # pyright: ignore[reportPrivateUsage]
        sess.pending_bulk = BulkChange(uuids, time.time())
        assert len(sess.held()) == len(moved)
        out = _job_done(s, s.run_placer("improve", 1, "agent:t"))["result"]
        assert not set(out["moved_refs"]) & set(moved)
    finally:
        s.close()


def test_the_placer_leaves_an_off_board_part_of_a_pending_bulk_change_alone(tmp_path: Path) -> None:
    from copperlint.session.transaction import BulkChange

    s, _ev, _board = _unrouted_session(tmp_path)
    try:
        sess = s._session  # pyright: ignore[reportPrivateUsage]
        assert sess is not None
        uuids = tuple(sorted(s._uuids_of([c["id"] for c in s.components() if c["ref"] in OFF_BOARD])))  # pyright: ignore[reportPrivateUsage]
        sess.pending_bulk = BulkChange(uuids, time.time())
        out = _job_done(s, s.run_placer("improve", 1, "agent:t"))["result"]
        assert not set(out["moved_refs"]) & set(OFF_BOARD)
        assert set(uuids) <= sess.held()
        assert sess.pending_bulk is not None
    finally:
        s.close()


def test_no_mode_picks_scratch_while_the_switch_is_on(tmp_path: Path) -> None:
    (tmp_path / "keep").mkdir()
    s, _ev, _board = _unrouted_session(tmp_path / "keep")
    try:
        j = _job_done(s, s.run_placer(None, 1, "human:ui"))
        assert j["result"]["mode"] == "improve"  # three parts beside the board: not over half
    finally:
        s.close()
    (tmp_path / "ignore").mkdir()
    s, _ev, board = _unrouted_session(tmp_path / "ignore")
    try:
        intent = board.parent / "copperlint" / "design_intent.yaml"
        intent.parent.mkdir()
        intent.write_text(
            "schema: copperlint/intent@0\nproject: {name: t, found_placement: ignore}\n", encoding="utf-8"
        )
        s.intent_written(intent)
        j = _job_done(s, s.run_placer(None, 1, "human:ui"))
        assert j["status"] == "done", j
        r = j["result"]
        assert r["mode"] == "scratch" and r["mode_chosen"] is True
        assert "found_placement" in r["mode_reason"]
        assert (
            _job_done(s, s.run_placer("improve", 1, "human:ui"))["result"]["mode"] == "improve"
        )  # a given mode wins
    finally:
        s.close()


@pytest.mark.parametrize(("status", "gap"), [("placed", 0.4), ("todo", None)])
def test_the_placer_keeps_the_track_gap_on_an_assembled_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, gap: float | None
) -> None:
    s, _ev, board = _unrouted_session(tmp_path)
    seen: dict[str, Any] = {}

    def record(static: Any, placement: Any, routing: Any, intent: Any, fab: Any, rs: Any, *a: Any, **k: Any):
        seen["gap"] = rs.param_overrides.get("DFA-SPACE", {}).get("gap_mm")
        raise ValueError("seen enough")

    monkeypatch.setattr(place_mod, "place", record)
    try:
        store = s._assembly()._store_for()
        assert s._read is not None and s._ruleset is not None
        fp = s._read.static.footprints[0]
        leaf = {"id": "cl-a", "members": [{"id": fp.key, "ref": fp.ref}], "status": status}
        store.write({"board": {"file": board.name}, "clusters": [leaf]})
        monkeypatch.setattr(s, "_hand_fixed_for", lambda actor: frozenset())
        j = _job_done(s, s.run_placer("improve", 1, "human:ui"))
        assert j["status"] == "failed" and "seen enough" in j["error"]["message"]
        assert seen["gap"] == gap and j["launch"].get("part_gap_mm") == gap
        assert s._ruleset.param_overrides.get("DFA-SPACE", {}).get("gap_mm") is None
    finally:
        s.close()
