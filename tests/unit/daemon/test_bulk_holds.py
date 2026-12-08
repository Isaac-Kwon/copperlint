"""A change to many parts at once is not held automatically; the person decides."""

from __future__ import annotations

from pathlib import Path

import pytest

from copperlint.daemon.errors import ServiceError
from copperlint.session.transaction import Session

from .boards import live_session, uuid_of, wait_for


def _bulk(s: object, backend: object, ev: object) -> None:
    for ref in ("C1", "C2"):
        uuid = uuid_of(s, ref)  # type: ignore[arg-type]
        backend.user_edit(uuid, x=backend.pose(uuid).x + 1_000_000)  # type: ignore[attr-defined]
    wait_for(lambda: ev.of("user_changes"), timeout=3.0)  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _tiny_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Session, "BULK_MIN_PARTS", 1)
    monkeypatch.setattr(Session, "BULK_FRACTION", 0.0)


def test_bulk_change_is_pending_not_held_and_counts_movable(tmp_path: Path) -> None:
    s, backend, ev, _ = live_session(tmp_path)
    try:
        before = s.info()["board"]
        _bulk(s, backend, ev)
        assert wait_for(lambda: s.info()["pending_bulk_change"], timeout=3.0)
        info = s.info()
        assert ev.of("user_changes")[0]["bulk"] is True
        assert ev.of("user_changes")[0]["newly_held_refs"] == []
        assert info["board"]["held"] == 0
        assert info["board"]["movable"] == before["footprints"] - before["locked"]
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
        with pytest.raises(ServiceError):
            s.decide_bulk_change("hold")  # nothing pending any more
        with pytest.raises(ServiceError):
            s.decide_bulk_change("maybe")
    finally:
        s.close()


def test_leave_and_release_all(tmp_path: Path) -> None:
    s, backend, ev, _ = live_session(tmp_path)
    try:
        _bulk(s, backend, ev)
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
