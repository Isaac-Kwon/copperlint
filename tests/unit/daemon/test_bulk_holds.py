"""A change to many parts at once stays held, as one pending decision, until the person decides."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.errors import ServiceError
from copperlint.session.transaction import Session

from .boards import FAST, Events, live_session, uuid_of, wait_for


def _bulk(s: object, backend: object, ev: object) -> None:
    for ref in ("C1", "C2"):
        uuid = uuid_of(s, ref)  # type: ignore[arg-type]
        backend.user_edit(uuid, x=backend.pose(uuid).x + 1_000_000)  # type: ignore[attr-defined]
    wait_for(lambda: ev.of("user_changes"), timeout=3.0)  # type: ignore[attr-defined]
    assert wait_for(lambda: s.info()["pending_bulk_change"], timeout=3.0)  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _tiny_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Session, "BULK_MIN_PARTS", 1)
    monkeypatch.setattr(Session, "BULK_FRACTION", 0.0)


def test_bulk_change_is_pending_held_and_not_movable(tmp_path: Path) -> None:
    s, backend, ev, _ = live_session(tmp_path)
    try:
        before = s.info()["board"]
        _bulk(s, backend, ev)
        assert wait_for(lambda: s.info()["pending_bulk_change"], timeout=3.0)
        info = s.info()
        assert ev.of("user_changes")[0]["bulk"] is True
        assert ev.of("user_changes")[0]["newly_held_refs"] == []
        assert info["board"]["held"] == 2  # held until the person decides
        assert info["board"]["movable"] == before["footprints"] - before["locked"] - 2
        assert info["pending_bulk_change"]["refs"] == ["C1", "C2"]
    finally:
        s.close()


def test_deciding_hold_holds_them_and_leave_keeps_them_movable(tmp_path: Path) -> None:
    s, backend, ev, _ = live_session(tmp_path)
    try:
        _bulk(s, backend, ev)
        assert s.decide_bulk_change("hold")["count"] == 2
        info = s.info()
        assert info["board"]["held"] == 2 and info["pending_bulk_change"] is None
        with pytest.raises(ServiceError) as exc:
            s.decide_bulk_change("hold")  # nothing pending any more
        assert exc.value.code == "no_pending_bulk_change"
        with pytest.raises(ServiceError):
            s.decide_bulk_change("maybe")
    finally:
        s.close()


def test_leave_and_release_all(tmp_path: Path) -> None:
    s, backend, ev, _ = live_session(tmp_path)
    try:
        _bulk(s, backend, ev)
        assert s.info()["board"]["held"] == 2
        s.decide_bulk_change("leave")
        assert s.info()["board"]["held"] == 0 and s.info()["pending_bulk_change"] is None
    finally:
        s.close()
    s, backend, ev, _ = live_session(tmp_path / "two")
    try:
        _bulk(s, backend, ev)
        s.decide_bulk_change("hold")
        assert s.release_all_holds() == {"released": ["C1", "C2"]}
        assert s.info()["board"]["held"] == 0
    finally:
        s.close()


def _again(tmp_path: Path, backend: Any) -> Any:
    """A new session on the same board, KiCad and data folder: what a restart or a new attach does."""
    from copperlint.daemon.board import BoardSession
    from copperlint.daemon.jobs import JobRegistry

    return BoardSession(
        "s9",
        "live",
        emit=Events(),
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "run" / "tmp",
        options=FAST,
        backend_factory=lambda: backend,
        job_registry=JobRegistry(),
    )


def _pending_after_restart(tmp_path: Path, decide: str | None) -> tuple[int, object]:
    s, backend, ev, _ = live_session(tmp_path)
    try:
        _bulk(s, backend, ev)
        assert wait_for(lambda: s.info()["pending_bulk_change"], timeout=3.0)
        if decide == "release_all":
            s.release_all_holds()
        elif decide:
            s.decide_bulk_change(decide)
    finally:
        s.close()
    again = _again(tmp_path, backend)
    try:
        info = again.info()  # type: ignore[attr-defined]
        return info["board"]["held"], info["pending_bulk_change"]
    finally:
        again.close()  # type: ignore[attr-defined]


def test_a_pending_bulk_change_is_still_pending_after_a_restart(tmp_path: Path) -> None:
    held, pending = _pending_after_restart(tmp_path, None)
    assert held == 2 and pending["refs"] == ["C1", "C2"]  # type: ignore[index]


def test_the_restored_pending_change_survives_a_second_restart(tmp_path: Path) -> None:
    s, backend, ev, _ = live_session(tmp_path)
    try:
        _bulk(s, backend, ev)
    finally:
        s.close()
    _again(tmp_path, backend).close()  # type: ignore[attr-defined]
    third = _again(tmp_path, backend)
    try:
        assert third.info()["pending_bulk_change"]["count"] == 2  # type: ignore[attr-defined]
    finally:
        third.close()  # type: ignore[attr-defined]


def test_a_held_change_stays_held_and_not_pending_after_a_restart(tmp_path: Path) -> None:
    held, pending = _pending_after_restart(tmp_path, "hold")
    assert held == 2 and pending is None


def test_a_left_change_is_movable_and_not_pending_after_a_restart(tmp_path: Path) -> None:
    held, pending = _pending_after_restart(tmp_path, "leave")
    assert held == 0 and pending is None


def test_release_all_holds_is_remembered_after_a_restart(tmp_path: Path) -> None:
    held, pending = _pending_after_restart(tmp_path, "release_all")
    assert held == 0 and pending is None
