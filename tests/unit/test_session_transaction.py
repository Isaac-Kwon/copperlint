"""Session transactions (checkpoint, HARD rollback at commit, revert detection) and the session log."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.fake import FakeBackend, fake_bridge, pose
from copperlint.bridge.kicad_ipc.port import (
    FootprintTransform,
    OverlaySegment,
    Refused,
    RuleAreaSpec,
    Step,
)
from copperlint.session.transaction import (
    SESSION_SCHEMA,
    LiveState,
    RevertDetected,
    Session,
    SessionLog,
    TransactionError,
    TxState,
    placement_hash,
)

A, B, L = "fp-a", "fp-b", "fp-locked"
SEG = OverlaySegment((0, 0), (1_000_000, 0))
SQUARE = ((0, 0), (1_000_000, 0), (1_000_000, 1_000_000), (0, 1_000_000))


def hard_by_x(limit: int):  # type: ignore[no-untyped-def]
    """HARD count = footprints with x beyond ``limit`` (stand-in for the rule engine)."""
    return lambda state: sum(1 for p in state.poses if p.x > limit)


def make(tmp_path: Path, limit: int = 1000) -> tuple[Session, Bridge, FakeBackend, Path]:
    bridge, backend = fake_bridge([pose(A, 0, 0), pose(B, 100, 0), pose(L, 50, 50, locked=True)])
    bridge.set_overlay_layer("User.1")
    path = tmp_path / "session.jsonl"
    return Session(bridge, SessionLog(path), hard_by_x(limit)), bridge, backend, path


def events(path: Path) -> list[str]:
    return [e["event"] for e in SessionLog.read(path)]


def test_commit_keeps_changes_when_hard_does_not_rise(tmp_path: Path) -> None:
    session, _, backend, path = make(tmp_path)
    tx = session.begin("nudge")
    tx.step(Step(transforms=(FootprintTransform(A, x=10),), create=(SEG,), message="s1"))
    tx.step(Step(transforms=(FootprintTransform(B, x=200),), message="s2"))
    outcome = tx.commit()
    assert outcome.committed and outcome.hard_before == outcome.hard_after == 0
    assert tx.state is TxState.COMMITTED
    assert backend.commits == ["s1", "s2"]  # one committed step = one KiCad commit
    assert backend.pose(A).x == 10 and backend.pose(B).x == 200
    assert events(path) == ["open", "begin", "step", "step", "commit"]


def test_hard_rise_at_commit_rolls_back_the_whole_transaction(tmp_path: Path) -> None:
    session, bridge, backend, path = make(tmp_path)
    start = session.live()
    tx = session.begin("bad")
    tx.step(Step(transforms=(FootprintTransform(A, x=10),), create=(SEG,)))
    tx.step(
        Step(
            transforms=(FootprintTransform(B, x=5000, y=7),),
            create=(RuleAreaSpec("copperlint:k", ("F.Cu",), SQUARE),),
        )
    )
    outcome = tx.commit()
    assert not outcome.committed and outcome.hard_before == 0 and outcome.hard_after == 1
    rb = outcome.rollback
    assert rb is not None and rb.exact and set(rb.restored) == {A, B} and rb.conflicts == ()
    assert session.live().hash == start.hash
    assert backend.live_items() == {} and bridge.created_items() == ()
    assert tx.state is TxState.ROLLED_BACK
    assert len(backend.commits) == 3  # two steps + one compensating commit
    assert events(path)[-2:] == ["hard_rose", "rollback"]


def test_a_named_reason_keeps_a_hard_rise_and_logs_it(tmp_path: Path) -> None:
    session, _, backend, path = make(tmp_path)
    tx = session.begin("clear")
    tx.step(Step(transforms=(FootprintTransform(B, x=5000),), message="s1"))
    outcome = tx.commit(allow_hard_rise="test_reason")
    assert outcome.committed and (outcome.hard_before, outcome.hard_after) == (0, 1)
    assert outcome.rollback is None and backend.pose(B).x == 5000
    assert tx.state is TxState.COMMITTED
    assert events(path)[-2:] == ["hard_rise_allowed", "commit"]
    allowed = next(e for e in SessionLog.read(path) if e["event"] == "hard_rise_allowed")
    assert allowed["reason"] == "test_reason" and (allowed["hard_before"], allowed["hard_after"]) == (0, 1)


def test_an_empty_reason_or_none_is_the_ordinary_gate(tmp_path: Path) -> None:
    for reason in (None, ""):
        session, _, backend, _ = make(tmp_path)
        tx = session.begin("bad")
        tx.step(Step(transforms=(FootprintTransform(B, x=5000),), message="s1"))
        outcome = tx.commit(allow_hard_rise=reason)
        assert not outcome.committed and backend.pose(B).x == 100


def test_hard_falling_or_equal_commits(tmp_path: Path) -> None:
    session, _, backend, _ = make(tmp_path, limit=50)  # B (x=100) already violates
    tx = session.begin()
    tx.step(Step(transforms=(FootprintTransform(B, x=40),)))
    outcome = tx.commit()
    assert outcome.committed and (outcome.hard_before, outcome.hard_after) == (1, 0)


def test_rollback_never_forces_footprints_the_user_touched_since(tmp_path: Path) -> None:
    session, _, backend, _ = make(tmp_path)
    tx = session.begin()
    tx.step(Step(transforms=(FootprintTransform(A, x=10), FootprintTransform(B, x=20))))
    backend.user_edit(A, x=77)  # user moves A after copperlint did
    backend.user_edit(B, locked=True)  # and locks B
    rb = tx.rollback()
    assert set(rb.conflicts) == {A, B} and rb.restored == () and not rb.exact
    assert backend.pose(A).x == 77 and backend.pose(B).x == 20 and backend.pose(B).locked


def test_deleted_overlays_are_recreated_on_rollback(tmp_path: Path) -> None:
    session, bridge, backend, _ = make(tmp_path)
    tx0 = session.begin()
    tx0.step(Step(create=(SEG,)))
    tx0.commit()
    tx = session.begin("clear")
    tx.step(Step(delete=tuple(i.uuid for i in bridge.created_items())))
    assert backend.live_items() == {}
    rb = tx.rollback()
    assert len(rb.recreated) == 1 and len(backend.live_items()) == 1
    assert bridge.created_items() == rb.recreated


def test_user_undo_is_detected_as_a_revert(tmp_path: Path) -> None:
    session, bridge, backend, path = make(tmp_path)
    tx = session.begin()
    tx.step(Step(transforms=(FootprintTransform(A, x=10),)))
    bridge.undo()  # user presses ctrl+z in KiCad
    with pytest.raises(RevertDetected) as exc:
        tx.step(Step(transforms=(FootprintTransform(B, x=10),)))
    assert exc.value.checkpoint.id == tx.checkpoint.id
    assert tx.state is TxState.REVERTED
    assert backend.pose(B).x == 100
    assert "revert_detected" in events(path)
    with pytest.raises(TransactionError):
        tx.commit()
    session.begin("after revert")  # a new transaction may start


def test_footprints_the_user_moved_are_held_for_the_session(tmp_path: Path) -> None:
    session, _, backend, path = make(tmp_path)
    session.sync()
    backend.user_edit(A, x=33)
    tx = session.begin()
    assert A in session.held()
    with pytest.raises(Refused, match="held"):
        tx.step(Step(transforms=(FootprintTransform(A, x=0),)))
    assert backend.pose(A).x == 33
    assert "user_changes" in events(path)


def test_locked_footprints_are_never_moved_by_a_transaction(tmp_path: Path) -> None:
    session, _, backend, _ = make(tmp_path)
    tx = session.begin()
    with pytest.raises(Refused, match="locked"):
        tx.step(Step(transforms=(FootprintTransform(L, x=0),)))
    assert backend.pose(L).x == 50 and backend.commits == []


def test_extra_held_comes_from_intent_and_macros(tmp_path: Path) -> None:
    bridge, _ = fake_bridge([pose(A), pose(B)])
    session = Session(bridge, SessionLog(tmp_path / "s.jsonl"), lambda _s: 0, extra_held=lambda: {B})
    tx = session.begin()
    with pytest.raises(Refused, match="held"):
        tx.step(Step(transforms=(FootprintTransform(B, x=1),)))


def test_only_one_open_transaction(tmp_path: Path) -> None:
    session, *_ = make(tmp_path)
    session.begin()
    with pytest.raises(TransactionError):
        session.begin()


def test_session_log_is_append_only_jsonl(tmp_path: Path) -> None:
    session, bridge, _, path = make(tmp_path)
    tx = session.begin()
    tx.step(Step(create=(SEG,), transforms=(FootprintTransform(A, x=1),)))
    tx.commit()
    first = path.read_bytes()
    lines = [json.loads(x) for x in first.decode().splitlines()]
    assert lines[0]["schema"] == SESSION_SCHEMA
    assert [x["seq"] for x in lines] == list(range(1, len(lines) + 1))
    step = next(x for x in lines if x["event"] == "step")
    assert step["created"][0]["uuid"] == bridge.created_items()[0].uuid
    assert step["before"][0]["x"] == 0 and step["after"][0]["x"] == 1

    log2 = SessionLog(path)  # reopening continues the sequence, never rewrites
    log2.append("note", text="x")
    data = path.read_bytes()
    assert data.startswith(first)
    assert json.loads(data.decode().splitlines()[-1])["seq"] == len(lines) + 1


def test_created_items_survive_a_restart_through_the_log(tmp_path: Path) -> None:
    session, bridge, backend, path = make(tmp_path)
    tx = session.begin()
    tx.step(Step(create=(SEG, SEG)))
    tx.commit()
    created = SessionLog.created_items(path)
    assert {c.uuid for c in created} == {c.uuid for c in bridge.created_items()}

    fresh = Bridge(backend)  # a new process attaching to the same KiCad
    fresh.adopt_created(created)
    fresh.clear_overlays()
    assert backend.live_items() == {}


def test_placement_hash_ignores_order_and_sees_locks() -> None:
    a, b = pose(A, 1, 2), pose(B, 3, 4)
    assert placement_hash([a, b]) == placement_hash([b, a])
    assert placement_hash([a, b]) != placement_hash([a, pose(B, 3, 4, locked=True)])
    assert LiveState.of([b, a]).poses == (a, b)


def _many(tmp_path: Path, n: int = 40) -> tuple[Session, FakeBackend, Path]:
    bridge, backend = fake_bridge([pose(f"p{i}", i * 10, 0) for i in range(n)])
    path = tmp_path / "bulk.jsonl"
    return Session(bridge, SessionLog(path), hard_by_x(10**9)), backend, path


def test_a_bulk_user_change_stays_held_as_a_pending_decision(tmp_path: Path) -> None:
    session, backend, path = _many(tmp_path)
    session.sync()
    for i in range(25):  # more than max(20, 10 % of 40)
        backend.user_edit(f"p{i}", y=5)
    report = session.sync()
    assert report.bulk and len(report.user_moved) == 25
    assert session.pending_bulk is not None and len(session.pending_bulk.uuids) == 25
    assert session.held() == frozenset(session.pending_bulk.uuids) and session.session_held == set()
    events = list(SessionLog.read(path))
    ev = next(e for e in events if e["event"] == "user_changes")
    assert ev["bulk"] is True and ev["newly_held"] == []
    assert (
        len(next(e for e in events if e["event"] == "bulk_pending")["ids"]) == 25
    )  # restored after a restart


def test_a_small_user_change_is_still_held(tmp_path: Path) -> None:
    session, backend, _ = _many(tmp_path)
    session.sync()
    for i in range(20):  # exactly the limit is not bulk
        backend.user_edit(f"p{i}", y=5)
    report = session.sync()
    assert not report.bulk and len(session.held()) == 20 and session.pending_bulk is None


def test_the_bulk_limit_grows_with_the_board(tmp_path: Path) -> None:
    session, _, _ = _many(tmp_path)
    assert session.bulk_limit(40) == 20 and session.bulk_limit(640) == 64


def test_deciding_a_bulk_change_holds_or_leaves_it(tmp_path: Path) -> None:
    for hold in (True, False):
        session, backend, path = _many(tmp_path / str(hold))
        session.sync()
        for i in range(25):
            backend.user_edit(f"p{i}", y=5)
        session.sync()
        session.decide_bulk(hold)
        assert session.pending_bulk is None
        assert len(session.held()) == (25 if hold else 0)
        if hold:  # a hold logged this way is restored by a later attach
            assert any(e["event"] == "hold" and len(e["ids"]) == 25 for e in SessionLog.read(path))


def test_release_all_drops_holds_and_the_pending_change(tmp_path: Path) -> None:
    session, backend, _ = _many(tmp_path)
    session.sync()
    backend.user_edit("p0", y=5)
    session.sync()
    assert session.held() == {"p0"}
    for i in range(1, 30):
        backend.user_edit(f"p{i}", y=5)
    session.sync()
    assert session.pending_bulk is not None
    assert len(session.release_all()) == 30  # the hold and the pending parts
    assert session.held() == frozenset() and session.pending_bulk is None


def test_an_intent_change_during_a_transaction_rebases_the_gate(tmp_path: Path) -> None:
    bridge, _ = fake_bridge([pose(A, 0, 0), pose(B, 100, 0)])
    bridge.set_overlay_layer("User.1")
    path = tmp_path / "session.jsonl"
    limit = {"x": 1000, "intent": "one"}
    session = Session(
        bridge,
        SessionLog(path),
        lambda state: sum(1 for p in state.poses if p.x > limit["x"]),
        intent_hash=lambda: str(limit["intent"]),
    )
    tx = session.begin("nudge")
    tx.step(Step(transforms=(FootprintTransform(A, x=10),), message="s1"))
    limit.update(x=50, intent="two")  # the start placement now has one HARD finding too
    outcome = tx.commit()
    assert outcome.committed and outcome.hard_before == outcome.hard_after == 1
    assert "gate_rebased" in events(path)
