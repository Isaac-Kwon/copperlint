"""Session additions for the daemon: overlays cleared inside a transaction, revert to a checkpoint, empty
transactions, re-attach without holds."""

from __future__ import annotations

from pathlib import Path

import pytest

from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.fake import FakeBackend, fake_bridge, pose
from copperlint.bridge.kicad_ipc.port import FootprintTransform, OverlaySegment, Refused, Step
from copperlint.session.transaction import Session, SessionLog, TransactionError, TxState

A, B, L = "fp-a", "fp-b", "fp-locked"
SEG = OverlaySegment((0, 0), (1_000_000, 0))


def make(tmp_path: Path, limit: int = 1000) -> tuple[Session, Bridge, FakeBackend, Path]:
    bridge, backend = fake_bridge([pose(A, 0, 0), pose(B, 100, 0), pose(L, 50, 50, locked=True)])
    bridge.set_overlay_layer("User.1")
    path = tmp_path / "session.jsonl"
    session = Session(bridge, SessionLog(path), lambda s: sum(1 for p in s.poses if p.x > limit))
    return session, bridge, backend, path


def events(path: Path) -> list[str]:
    return [e["event"] for e in SessionLog.read(path)]


def test_clear_overlays_outside_a_transaction_is_its_own_transaction(tmp_path: Path) -> None:
    session, bridge, backend, path = make(tmp_path)
    tx = session.begin("draw")
    tx.step(Step(create=(SEG,), message="draw"))
    tx.commit()
    result = session.clear_overlays()
    assert len(result.deleted) == 1 and not bridge.created_items()
    assert session.open_transaction is None
    assert events(path).count("begin") == 2 and events(path).count("commit") == 2
    assert backend.commits[-1].startswith("copperlint")


def test_clear_overlays_inside_an_open_transaction_is_a_step_of_it(tmp_path: Path) -> None:
    session, bridge, _backend, path = make(tmp_path)
    tx = session.begin("draw")
    tx.step(Step(create=(SEG,), message="draw"))
    session.clear_overlays()
    assert session.open_transaction is tx and tx.steps == 2
    assert events(path).count("begin") == 1
    tx.rollback()
    assert not bridge.created_items()


def test_revert_to_restores_poses_as_one_gated_transaction(tmp_path: Path) -> None:
    session, _bridge, backend, _path = make(tmp_path)
    tx = session.begin("one")
    tx.step(Step(transforms=(FootprintTransform(A, x=500),), message="s1"))
    tx.commit()
    cp = tx.checkpoint.id
    tx = session.begin("two")
    tx.step(Step(transforms=(FootprintTransform(B, x=600),), message="s2"))
    tx.commit()
    out = session.revert_to(cp)
    assert out.commit.committed
    assert backend.pose(A).x == 0 and backend.pose(B).x == 100
    assert set(out.restored) == {A, B} and not out.conflicts


def test_revert_to_skips_user_changed_parts(tmp_path: Path) -> None:
    session, _bridge, backend, _path = make(tmp_path)
    tx = session.begin("one")
    tx.step(Step(transforms=(FootprintTransform(A, x=500), FootprintTransform(B, x=600)), message="s1"))
    tx.commit()
    backend.user_edit(B, x=700)  # the user moves B: it becomes a session hold
    session.sync()
    out = session.revert_to(tx.checkpoint.id)
    assert backend.pose(A).x == 0 and backend.pose(B).x == 700
    assert B in out.conflicts


def test_revert_to_unknown_checkpoint(tmp_path: Path) -> None:
    session, *_ = make(tmp_path)
    with pytest.raises(TransactionError):
        session.revert_to(99)


def test_abandon_only_when_nothing_was_applied(tmp_path: Path) -> None:
    session, _bridge, backend, path = make(tmp_path)
    tx = session.begin("refused")
    with pytest.raises(Refused):
        tx.step(Step(transforms=(FootprintTransform(L, x=1),), message="locked"))
    tx.abandon("step_failed")
    assert tx.state is TxState.EMPTY and session.open_transaction is None
    assert backend.commits == [] and "txn_empty" in events(path)
    tx = session.begin("applied")
    tx.step(Step(transforms=(FootprintTransform(A, x=1),), message="ok"))
    with pytest.raises(TransactionError):
        tx.abandon()


def test_reset_known_creates_no_holds(tmp_path: Path) -> None:
    session, _bridge, backend, _path = make(tmp_path)
    backend.user_edit(A, x=42)
    session.reset_known()
    report = session.sync()
    assert not report.user_moved and not session.held()


def test_step_release_lets_a_human_lock_a_held_part(tmp_path: Path) -> None:
    session, _bridge, backend, _path = make(tmp_path)
    session.reset_known()
    backend.user_edit(A, x=42)
    session.sync()
    assert A in session.held()
    tx = session.begin("lock")
    with pytest.raises(Refused):
        tx.step(Step(transforms=(FootprintTransform(A, lock=True),), message="lock"))
    tx.step(Step(transforms=(FootprintTransform(A, lock=True),), message="lock"), release=(A,))
    tx.commit()
    assert backend.pose(A).locked
