"""Assembly jobs: ``auto`` returns in the call, cancel, the card as a job, pending bulk parts, who may send
``source: policy``."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from assembly_support import live_stripped

from copperlint.assembling import Assembler
from copperlint.daemon import assembly as asm_mod
from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError

from .test_assembly_runner import ACTOR, BOARD, start, wait_job


@pytest.fixture
def live(tmp_path: Path) -> Iterator[tuple[BoardSession, Any, Path]]:
    s, backend, board = live_stripped(tmp_path, BOARD)
    try:
        yield s, backend, board
    finally:
        s.close()


def test_auto_returns_in_the_call_when_it_finishes_within_wait_s(
    live: tuple[BoardSession, Any, Path],
) -> None:
    s, _b, _p = live
    start(s)
    out = s.assembly_step({"answer": "auto", "max_steps": 1, "wait_s": 120}, ACTOR)
    assert out["result"] in ("committed", "rolled_back", "skipped") and out["auto"]["steps"] == 1
    assert out["card"]["kind"] == "card" and out["job"]
    assert s.job(out["job"])["status"] == "done"


def test_a_cancelled_auto_stops_before_its_next_step(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    start(s)
    out = s.assembly_step({"answer": "auto", "max_steps": 1000, "wait_s": 0}, ACTOR)
    assert out["result"] == "running"
    seen = s.cancel_job(out["job"], ACTOR)
    job = seen if seen["status"] != "running" else wait_job(s, out["job"])
    assert job["status"] == "cancelled" and job["result"]["stopped"] == "cancelled"
    total = s.get_assembly("summary", None, None, ACTOR)["counts"]
    assert job["result"]["steps"] < 1000
    assert total["staged"] + total["placed"] + total["skipped"] <= job["result"]["steps"] + 1
    assert s.get_assembly("card", None, None, ACTOR)["status"] in ("ready", "done")  # nothing half applied


def test_cancel_job_refuses_a_job_of_another_kind(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    job = s._jobs.new("drc", s.sid, actor=ACTOR)  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ServiceError) as exc:
        s.cancel_job(job.id, ACTOR)
    assert exc.value.code == "invalid_arguments"


def test_a_slow_card_is_a_preparing_job(
    live: tuple[BoardSession, Any, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _b, _p = live
    start(s)
    real = Assembler.card
    calls: list[int] = []

    def slow(self: Assembler) -> dict[str, Any]:
        calls.append(1)
        if len(calls) == 1:
            time.sleep(0.8)
        return real(self)

    monkeypatch.setattr(Assembler, "card", slow)
    monkeypatch.setattr(asm_mod, "CARD_WAIT_S", 0.0)
    card = s.get_assembly("card", None, None, ACTOR)
    assert card["status"] == "preparing" and card["job"]
    with pytest.raises(ServiceError) as exc:  # a step waits for the job, then judges the step id
        s.assembly_step({"answer": "skip", "step_id": "st:x:1"}, ACTOR)
    assert exc.value.code == "stale_step"
    job = wait_job(s, card["job"])
    assert job["status"] == "done" and job["result"]["status"] == "ready"
    ready = s.get_assembly("card", None, None, ACTOR)
    assert ready["status"] == "ready" and ready["step_id"] == job["result"]["step_id"]


def test_assembly_never_moves_the_parts_of_a_pending_bulk_change(
    live: tuple[BoardSession, Any, Path],
) -> None:
    from copperlint.session.transaction import BulkChange

    s, backend, _p = live
    start(s)
    sess = s._session  # pyright: ignore[reportPrivateUsage]
    assert sess is not None
    plan = s.get_assembly("plan", None, None, ACTOR)["clusters"]
    big = next(c for c in plan if c["own"] >= 3)  # a part of a cluster with other members
    refs = (s.get_assembly("cluster", big["id"], None, ACTOR)["members"][-1]["ref"],)
    uuids = tuple(sorted(s._uuids_of([c["id"] for c in s.components() if c["ref"] in refs])))  # pyright: ignore[reportPrivateUsage]
    before = {u: backend.pose(u) for u in uuids}
    sess.pending_bulk = BulkChange(uuids, time.time())
    snap = s.assembly_snapshot()
    rows = {i for i, fp in enumerate(snap.static.footprints) if fp.fp_uuid in uuids}
    assert rows and rows <= snap.frozen and not rows & snap.parked
    out = s.assembly_step({"answer": "auto", "max_steps": 3, "wait_s": 120}, ACTOR)
    assert out["auto"]["steps"] == 3
    assert {u: backend.pose(u) for u in uuids} == before
    assert set(uuids) <= sess.held()


def test_only_the_chat_harness_or_a_person_may_send_the_policy_source(
    live: tuple[BoardSession, Any, Path],
) -> None:
    s, _b, _p = live
    start(s)
    card = s.get_assembly("card", None, None, ACTOR)
    args = {"answer": "retry", "step_id": card["step_id"]}
    for actor, source in (("agent:other", "policy"), ("agent:chat-c1", "person"), ("agent:other", "person")):
        with pytest.raises(ServiceError) as exc:
            s.assembly_step(args, actor, source)
        assert exc.value.code == "forbidden"
    out = s.assembly_step(args, "agent:chat-c1", "policy")
    assert out["result"] == "edited"
    card = s.get_assembly("card", None, None, ACTOR)
    out = s.assembly_step({"answer": "retry", "step_id": card["step_id"]}, "human:ui", "policy")
    assert out["result"] == "edited"


def test_an_escalation_stops_auto_cleanly_and_asks_for_a_person(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    start(s)
    s._escalated = True  # pyright: ignore[reportPrivateUsage]
    out = s.assembly_step({"answer": "auto", "max_steps": 5, "wait_s": 60}, ACTOR)
    assert out["auto"]["stopped"] == "escalated" and out["auto"]["needs_person"] is True
    assert out["auto"]["committed"] == 0 and out["card"]["needs_person"] is True
    assert s.job(out["job"])["status"] == "done"
    with pytest.raises(ServiceError) as exc:  # a single step still reports it as a structured error
        s.assembly_step({"answer": "accept", "step_id": out["card"]["step_id"]}, ACTOR)
    assert exc.value.code == "escalated"


def test_overlay_parts_that_are_not_drawn_are_refused(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    start(s)
    with pytest.raises(ServiceError) as exc:
        s.render_assembly_overlays(["regions", "slots"], None, ACTOR)
    assert exc.value.code == "invalid_arguments"
