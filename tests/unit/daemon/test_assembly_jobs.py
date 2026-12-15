"""Assembly jobs: ``auto`` returns in the call, cancel, the card as a job, pending bulk parts, who may send
``source: policy``."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from assembly_support import live_stripped, offline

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


def _slow_first_card(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """The first card is held until the returned event is set (no wall-clock sleeps)."""
    real = Assembler.card
    calls: list[int] = []
    gate = threading.Event()

    def slow(self: Assembler) -> dict[str, Any]:
        calls.append(1)
        if len(calls) == 1:
            gate.wait(60)
        return real(self)

    monkeypatch.setattr(Assembler, "card", slow)
    monkeypatch.setattr(asm_mod, "CARD_WAIT_S", 0.0)
    return gate


def test_repeated_card_polls_start_at_most_one_job(
    live: tuple[BoardSession, Any, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _b, _p = live
    start(s)
    gate = _slow_first_card(monkeypatch)
    reg = s._jobs  # pyright: ignore[reportPrivateUsage]
    before = set(reg._jobs)  # pyright: ignore[reportPrivateUsage]
    polls = [s.get_assembly("card", None, None, ACTOR) for _ in range(5)]
    assert {p["status"] for p in polls} == {"preparing"} and len({p["job"] for p in polls}) == 1
    gate.set()
    assert wait_job(s, polls[0]["job"])["status"] == "done"
    for _ in range(5):  # the prepared card is current: answered at once, no new job
        card = s.get_assembly("card", None, None, ACTOR)
        assert card["status"] == "ready" and card["job"] is None
    assert len(set(reg._jobs) - before) == 1  # pyright: ignore[reportPrivateUsage]


def test_a_write_waits_for_a_card_being_prepared_only_so_long(
    live: tuple[BoardSession, Any, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _b, _p = live
    start(s)
    gate = _slow_first_card(monkeypatch)
    monkeypatch.setattr(asm_mod, "PREPARE_WAIT_S", 0.3)
    card = s.get_assembly("card", None, None, ACTOR)
    assert card["status"] == "preparing"
    with pytest.raises(ServiceError) as exc:
        s.assembly_step({"answer": "skip", "step_id": "st:x:1"}, ACTOR)
    assert exc.value.code == "assembly_busy" and exc.value.retryable
    assert exc.value.details == {"job": card["job"]}
    t0 = time.monotonic()
    monkeypatch.setattr(asm_mod, "PREPARE_WAIT_S", 60.0)
    with pytest.raises(ServiceError) as exc:  # the MCP call has another call queued: answer now
        s.assembly_step({"answer": "auto", "max_steps": 1}, ACTOR, should_yield=lambda: True)
    assert exc.value.code == "assembly_busy" and time.monotonic() - t0 < 30  # PREPARE_WAIT_S is 60
    gate.set()
    assert wait_job(s, card["job"])["status"] == "done"


def test_reads_are_served_while_an_auto_run_holds_the_engine(
    live: tuple[BoardSession, Any, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _b, _p = live
    start(s)
    events: list[tuple[str, dict[str, Any]]] = []
    s._emit_fn = lambda t, d: events.append((t, d))  # pyright: ignore[reportPrivateUsage]
    gate, entered = threading.Event(), threading.Event()
    real = Assembler.auto

    def held(self: Assembler, *a: Any, **k: Any) -> dict[str, Any]:
        entered.set()
        gate.wait(60)
        return real(self, *a, **k)

    monkeypatch.setattr(Assembler, "auto", held)
    out = s.assembly_step({"answer": "auto", "max_steps": 1, "wait_s": 0}, ACTOR)
    try:
        assert out["result"] == "running" and entered.wait(30)
        assert ("job", {"job": out["job"], "kind": "assembly", "status": "running"}) in events
        t0 = time.monotonic()
        sm = s.get_assembly("summary", None, None, ACTOR)
        plan = s.get_assembly("plan", None, None, ACTOR)
        s.get_assembly("cluster", plan["clusters"][0]["id"], None, ACTOR)
        s.assembly_shapes()
        s.flow()
        assert time.monotonic() - t0 < 20  # not held up by the run (the gate holds it for 60 s)
        assert sm["review"] == {"state": "none", "by": None, "at": None}
        card = s.get_assembly("card", None, None, ACTOR)
        assert card["status"] == "preparing" and card["job"] == out["job"]
        with pytest.raises(ServiceError) as exc:  # a write during the run is refused at once
            s.set_assembly_review("skipped", "Ann", "human:ui")
        assert exc.value.code == "assembly_busy" and exc.value.details == {"job": out["job"]}
    finally:
        gate.set()
    assert wait_job(s, out["job"])["status"] == "done"
    assert ("job", {"job": out["job"], "kind": "assembly", "status": "done"}) in events


def test_a_job_whose_thread_died_is_marked_failed(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    start(s)
    svc = s._assembly()  # pyright: ignore[reportPrivateUsage]
    reg = s._jobs  # pyright: ignore[reportPrivateUsage]
    job = reg.new("assembly", s.sid, actor=ACTOR, prepare=True)
    reg.update(job, "running")
    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    svc._job, svc._thread = job, dead  # pyright: ignore[reportPrivateUsage]
    assert svc._running() is False  # pyright: ignore[reportPrivateUsage]
    assert s.job(job.id)["status"] == "failed"
    assert s.get_assembly("card", None, None, ACTOR)["status"] == "ready"


def test_a_part_held_after_the_card_stays_put_and_keeps_its_hold(tmp_path: Path) -> None:
    s, _board = offline(tmp_path, BOARD)
    try:
        snap = s.assembly_snapshot()
        sess = s._session  # pyright: ignore[reportPrivateUsage]
        assert sess is not None
        free = [
            i
            for i, fp in enumerate(snap.static.footprints)
            if not snap.placement.locked[i] and fp.edge_tab is None
        ]
        kept, moved = free[0], free[1]
        uuids = [snap.static.footprints[r].fp_uuid for r in (kept, moved)]
        sess.session_held.update(uuids)  # dropped beside the board by an update from the schematic: parked
        card = s.assembly_snapshot()  # what the card was prepared from
        assert {kept, moved} <= card.parked
        ref = snap.static.footprints[kept].ref
        s.lock([c["id"] for c in s.components() if c["ref"] == ref], "human:ui")  # the person holds it now
        poses = {
            r: (int(card.placement.x[r]) + 4_000_000, int(card.placement.y[r]), 0) for r in (kept, moved)
        }
        with pytest.raises(ServiceError) as exc:  # the card is stale: prepare it again, commit nothing
            s.assembly_commit(
                poses, "copperlint: assemble test", [kept, moved], s.assembly_snapshot().state_hash, ACTOR
            )
        assert exc.value.code == "stale_state" and exc.value.retryable
        after = s.assembly_snapshot()
        for r in (kept, moved):
            assert (int(after.placement.x[r]), int(after.placement.y[r])) == (
                int(card.placement.x[r]), int(card.placement.y[r]),
            )  # fmt: skip
        assert uuids[0] in sess.held() and uuids[0] in s._held_on_purpose  # pyright: ignore[reportPrivateUsage]
        assert uuids[1] in sess.held()  # nothing was placed: its parking hold stays
    finally:
        s.close()


def test_closing_the_session_cancels_a_running_auto(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    start(s)
    out = s.assembly_step({"answer": "auto", "max_steps": 1000, "wait_s": 0}, ACTOR)
    assert out["result"] == "running"
    s.close()
    job = s._jobs.get(out["job"])  # pyright: ignore[reportPrivateUsage]
    end = time.monotonic() + 60
    while job.status in ("queued", "running") and time.monotonic() < end:
        time.sleep(0.05)
    assert job.status == "cancelled" and job.result is not None and job.result["steps"] < 1000


def test_card_focus_shapes_follow_the_cluster_and_empty_parts_are_refused(
    live: tuple[BoardSession, Any, Path],
) -> None:
    s, _b, _p = live
    start(s)
    cid = s.get_assembly("plan", None, None, ACTOR)["clusters"][0]["id"]
    s.propose_assembly(
        {"ops": [
            {"op": "set_region", "region": {"id": "edge-n", "edge_band": {"edge": "N", "depth_mm": 5}}},
            {"op": "set", "cluster": cid, "fields": {"region": "edge-n"}},
        ]},
        ACTOR,
    )  # fmt: skip
    shapes = s.assembly_shapes(cid)["shapes"]  # a todo cluster: no body yet, its region
    assert [(x["kind"], x["id"], x["cluster"]) for x in shapes] == [("region", "edge-n", cid)]
    assert [x["id"] for x in s.assembly_shapes("edge-n")["shapes"]] == ["edge-n"]
    assert s.assembly_shapes("loose")["shapes"] == []  # the fill step has no shape
    with pytest.raises(ServiceError) as exc:
        s.render_assembly_overlays([], cid, ACTOR)
    assert exc.value.code == "invalid_arguments"


def test_the_review_is_an_object_in_summary_plan_and_set_review(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    start(s)
    none = {"state": "none", "by": None, "at": None}
    assert s.get_assembly("summary", None, None, ACTOR)["review"] == none
    assert s.get_assembly("plan", None, None, ACTOR)["review"] == none
    rv = s.set_assembly_review("reviewed", "Ann", "human:ui")["review"]
    assert rv["state"] == "reviewed" and rv["by"] == "Ann" and rv["at"]
    assert s.get_assembly("plan", None, None, ACTOR)["review"] == rv
    dry = s.propose_assembly({"ops": [{"op": "params", "params": {"seed": 5}}], "dry_run": True}, ACTOR)
    assert dry["review"] == none  # the edit would drop the review
    out = s.propose_assembly({"ops": [{"op": "params", "params": {"seed": 5}}]}, ACTOR)
    assert out["written"] and out["review"] == none
    assert s.get_assembly("summary", None, None, ACTOR)["review"] == none


def test_finished_jobs_are_pruned_but_running_ones_stay() -> None:
    from copperlint.daemon.jobs import JobRegistry

    now = [0.0]
    reg = JobRegistry(keep=3, keep_s=100.0, clock=lambda: now[0])
    running = reg.new("assembly", "s1")
    reg.update(running, "running")
    done = [reg.new("assembly", "s1") for _ in range(5)]
    for j in done:
        reg.update(j, "done")
    reg.new("assembly", "s1")  # pruning happens as a job is added
    with pytest.raises(ServiceError):
        reg.get(done[0].id)
    assert [reg.get(j.id).status for j in done[2:]] == ["done"] * 3
    now[0] = 500.0
    reg.new("assembly", "s1")
    for j in done[2:]:
        with pytest.raises(ServiceError):
            reg.get(j.id)
    assert reg.get(running.id).status == "running"


def test_the_plan_store_tries_the_replace_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    from copperlint.daemon import assembly_store

    real = os.replace
    fails = [2]

    def flaky(src: Any, dst: Any) -> None:
        if fails[0]:
            fails[0] -= 1
            raise PermissionError(13, "in use")
        real(src, dst)

    monkeypatch.setattr(assembly_store.os, "replace", flaky)
    monkeypatch.setattr(assembly_store, "REPLACE_PAUSE_S", 0.0)
    src, dst = tmp_path / "a.tmp", tmp_path / "a.yaml"
    src.write_text("x", encoding="utf-8")
    assembly_store.replace_retrying(src, dst, pause_s=0.0)
    assert dst.read_text(encoding="utf-8") == "x" and fails == [0]
    fails[0] = 99
    src.write_text("y", encoding="utf-8")
    with pytest.raises(PermissionError):
        assembly_store.replace_retrying(src, dst, pause_s=0.0)


def test_a_read_is_repeated_once_when_the_plan_changed_after_the_snapshot(
    live: tuple[BoardSession, Any, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _b, _p = live
    start(s)
    svc = s._assembly()  # pyright: ignore[reportPrivateUsage]
    keys: list[int] = []

    def key(doc: Any) -> str:  # the plan read after the snapshot differs from the one the engine used
        keys.append(1)
        return "a" if len(keys) == 1 else "b"

    monkeypatch.setattr(asm_mod, "_plan_key", key)
    built: list[int] = []
    real_reader = svc._reader  # pyright: ignore[reportPrivateUsage]

    def reader(actor: str) -> Any:
        built.append(1)
        return real_reader(actor)

    monkeypatch.setattr(svc, "_reader", reader)
    out = s.get_assembly("summary", None, None, ACTOR)
    assert out["kind"] == "summary" and len(built) == 2 and len(keys) == 2  # the plan moved: read again, once


def test_pending_calls_fail_at_once_when_the_session_worker_stops(tmp_path: Path) -> None:
    from copperlint.daemon.board import _Stop  # pyright: ignore[reportPrivateUsage]

    s, _b, _p = live_stripped(tmp_path, BOARD)
    gate, queued = threading.Event(), threading.Event()
    seen: list[Any] = []

    def blocker() -> None:
        queued.wait(30)
        gate.wait(30)
        s._stopping = True  # pyright: ignore[reportPrivateUsage]
        raise _Stop

    threading.Thread(target=lambda: s._call(blocker), daemon=True).start()  # pyright: ignore[reportPrivateUsage]

    def late() -> None:
        t0 = time.monotonic()
        try:
            s._call(lambda: 1)  # pyright: ignore[reportPrivateUsage]
        except ServiceError as exc:
            seen.append((exc.code, time.monotonic() - t0))

    t = threading.Thread(target=late, daemon=True)
    t.start()
    time.sleep(0.2)  # the second call is queued behind the blocker
    queued.set()
    gate.set()
    t.join(30)
    s._closed = True  # pyright: ignore[reportPrivateUsage]
    assert seen and seen[0][0] == "unknown_session" and seen[0][1] < 10  # not the call timeout


def test_close_waits_for_a_single_step_outside_a_job(live: tuple[BoardSession, Any, Path]) -> None:
    s, _b, _p = live
    start(s)
    svc = s._assembly()  # pyright: ignore[reportPrivateUsage]
    held, release = threading.Event(), threading.Event()

    def step() -> None:
        with svc.lock:
            held.set()
            release.wait(30)

    threading.Thread(target=step, daemon=True).start()
    assert held.wait(10)
    closed = threading.Event()
    threading.Thread(target=lambda: (s.close(), closed.set()), daemon=True).start()
    assert not closed.wait(0.5)  # close is waiting for the step in hand
    release.set()
    assert closed.wait(30)


def test_a_dry_run_keeps_the_prepared_card_and_is_not_refused_during_a_run(
    live: tuple[BoardSession, Any, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _b, _p = live
    start(s)
    card = s.get_assembly("card", None, None, ACTOR)
    for _ in range(100):
        if card["status"] != "preparing":
            break
        wait_job(s, card["job"])
        card = s.get_assembly("card", None, None, ACTOR)
    svc = s._assembly()  # pyright: ignore[reportPrivateUsage]
    asm = svc._asm  # pyright: ignore[reportPrivateUsage]
    assert asm is not None
    prep = asm._prep  # pyright: ignore[reportPrivateUsage]
    assert prep is not None
    ops = {"ops": [{"op": "params", "params": {"seed": 5}}], "dry_run": True}
    out = s.propose_assembly(ops, ACTOR)
    assert out["dry_run"] and not out["written"]
    assert asm._prep is prep  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(svc, "_running", lambda: True)
    assert s.propose_assembly(ops, ACTOR)["dry_run"]  # a run does not refuse a draft
    with pytest.raises(ServiceError) as exc:
        s.propose_assembly({"ops": [{"op": "params", "params": {"seed": 5}}]}, ACTOR)
    assert exc.value.code == "assembly_busy"


def test_a_dry_run_writes_the_accepted_steps_first_when_the_engine_is_idle(
    live: tuple[BoardSession, Any, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    s, _b, _p = live
    start(s)
    svc = s._assembly()  # pyright: ignore[reportPrivateUsage]
    flushed: list[int] = []
    monkeypatch.setattr(svc, "_flush", lambda: flushed.append(1))
    ops = {"ops": [{"op": "params", "params": {"seed": 5}}], "dry_run": True}
    assert s.propose_assembly(ops, ACTOR)["dry_run"]
    assert flushed == [1]
    held, free = threading.Event(), threading.Event()

    def hold() -> None:
        with svc.lock:
            held.set()
            free.wait(30)

    t = threading.Thread(target=hold)
    t.start()
    try:
        assert held.wait(30)
        assert s.propose_assembly(ops, ACTOR)["dry_run"]  # a write holds the engine: no waiting for it
        assert flushed == [1]
    finally:
        free.set()
        t.join()
