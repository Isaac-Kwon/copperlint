"""Live board session over a fake KiCad holding a real board: report equivalence, user edits, undo of
copperlint's steps, debounce, disconnects, provisional scores, busy polling."""

from __future__ import annotations

import dataclasses
import json
import math
import time
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.errors import ServiceError
from copperlint.pipeline import lint_board
from copperlint.session.transaction import SessionLog

from .boards import FAST, live_session, uuid_of, wait_for


def _body(report: Any) -> str:
    return json.dumps(report["body"], sort_keys=True)


def _nudge(ref: str, dx: float = 1.0) -> list[dict[str, Any]]:
    return [{"tool": "nudge", "args": {"ref": ref, "dx_mm": dx, "dy_mm": 0}}]


def _lint_copy(backend: Any, tmp_path: Path, name: str) -> Any:
    out = tmp_path / name / "n0183to2k.kicad_pcb"
    backend.save_as(str(out))
    return lint_board(out).report


def test_live_report_equals_lint_of_the_same_board_before_and_after_a_step(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        assert _body(s.report()) == _body(_lint_copy(backend, tmp_path, "a"))
        out = s.apply(_nudge("C1"), "test", None, False, "agent:t")
        assert out["committed"] and out["prediction_matched"]
        assert _body(s.report()) == _body(_lint_copy(backend, tmp_path, "b"))
    finally:
        s.close()


def test_user_edit_is_held_and_reported(tmp_path: Path) -> None:
    s, backend, ev, _board = live_session(tmp_path)
    try:
        uuid = uuid_of(s, "C1")
        before = s.info()["state_hash"]
        backend.user_edit(uuid, x=backend.pose(uuid).x + 2_000_000)
        got = wait_for(lambda: ev.of("user_changes"), timeout=3.0)
        assert got[0]["moved_refs"] == ["C1"]
        assert wait_for(lambda: s.info()["state_hash"] != before)
        assert next(c for c in s.components() if c["ref"] == "C1")["held"]
        with pytest.raises(ServiceError) as exc:
            s.apply(_nudge("C1"), None, None, False, "agent:t")
        assert exc.value.code == "held"
    finally:
        s.close()


def test_undo_of_an_agent_step_is_reported_once_to_its_owner(tmp_path: Path) -> None:
    s, backend, ev, _board = live_session(tmp_path)
    try:
        s.apply(_nudge("C1"), None, None, False, "agent:t")
        backend.run_action("common.Interactive.undo")
        wait_for(lambda: ev.of("revert_detected"), timeout=3.0)
        with pytest.raises(ServiceError) as exc:
            s.apply(_nudge("C2"), None, None, False, "agent:t")
        assert exc.value.code == "revert_detected"
        assert s.apply(_nudge("C2"), None, None, False, "agent:t")["committed"]
        assert s.apply(_nudge("C2"), None, None, False, "agent:other")["committed"]
    finally:
        s.close()


def test_a_burst_of_edits_is_linted_once(tmp_path: Path) -> None:
    opts = dataclasses.replace(FAST, debounce_s=0.3, debounce_max_s=5.0)
    s, backend, _ev, _board = live_session(tmp_path, opts)
    try:
        uuid = uuid_of(s, "C1")
        lints = s.stats["lints"]
        for k in range(5):
            backend.user_edit(uuid, x=backend.pose(uuid).x + 100_000 * (k + 1))
            time.sleep(0.1)
        wait_for(lambda: s.stats["lints"] > lints, timeout=3.0)
        time.sleep(0.5)
        assert s.stats["lints"] == lints + 1
    finally:
        s.close()


def test_disconnect_and_reattach(tmp_path: Path) -> None:
    s, backend, ev, _board = live_session(tmp_path)
    try:
        s.set_overlay_layer("Eco1.User")
        s.render_overlays({}, "human:ui")
        created = s._bridge.created_items()  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
        assert created
        backend.connected = False
        wait_for(lambda: s.info()["connection"] in ("disconnected", "reconnecting"), timeout=3.0)
        assert "disconnected" in [d["state"] for d in ev.of("connection")]
        with pytest.raises(ServiceError) as exc:
            s.apply(_nudge("C1"), None, None, False, "agent:t")
        assert exc.value.code == "not_connected"
        assert s.report()["body"]["violations"] is not None  # reads still served
        backend.connected = True
        wait_for(lambda: s.info()["connection"] == "connected", timeout=3.0)
        log = s._log  # pyright: ignore[reportPrivateUsage]
        assert log is not None
        assert "reattached" in [e["event"] for e in SessionLog.read(log.path)]
        assert s.info()["board"]["held"] == 0
        after = s._bridge.created_items()  # pyright: ignore[reportPrivateUsage, reportOptionalMemberAccess]
        assert {c.uuid for c in after} == {c.uuid for c in created}
    finally:
        s.close()


def _held_cost(s: Any) -> float:
    by_rule = s._report["body"]["summary"]["by_rule"]
    return math.fsum(by_rule[r]["cost"] for r in s._routing_rules() if r in by_rule)


def test_provisional_score_equals_the_exact_one(tmp_path: Path) -> None:
    opts = dataclasses.replace(FAST, provisional_after_s=0.0)
    s, backend, ev, _board = live_session(tmp_path, opts)
    try:
        s.apply(_nudge("C2"), None, None, True, "agent:t")  # builds the evaluator
        s.preview(_nudge("C1"), None, False)
        uuid = uuid_of(s, "C1")
        held_before = _held_cost(s)
        backend.user_edit(uuid, x=backend.pose(uuid).x + 1_500_000)
        prov = wait_for(lambda: [d for d in ev.of("state") if not d["exact"]], timeout=3.0)[-1]
        exact = wait_for(
            lambda: [d for d in ev.of("state") if d["exact"] and d["source"] == "user"], timeout=3.0
        )
        a, b = prov["score"], exact[-1]["score"]
        assert prov["state_hash"] == exact[-1]["state_hash"]
        assert a["hard"] == b["hard"]
        # copper-reading rules keep their last value until the exact lint: the part left its tracks
        held_change = _held_cost(s) - held_before
        assert math.isclose(a["soft_cost"] + held_change, b["soft_cost"], rel_tol=1e-6)
    finally:
        s.close()


def test_watcher_never_commits_overlays(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        s.set_overlay_layer("Eco1.User")
        s.render_overlays({}, "human:ui")
        commits = len(backend.commits)
        uuid = uuid_of(s, "C1")
        for k in range(20):
            backend.user_edit(uuid, x=backend.pose(uuid).x + 10_000 * (k + 1))
            time.sleep(0.02)
        polls = s.stats["polls"]
        wait_for(lambda: s.stats["polls"] > polls + 3)
        assert len(backend.commits) == commits
    finally:
        s.close()


def test_busy_polling_reports_busy_and_loses_no_command(tmp_path: Path) -> None:
    s, backend, ev, _board = live_session(tmp_path)
    try:
        backend.modal_open = True
        wait_for(lambda: [d for d in ev.of("busy") if d["busy"]], timeout=3.0)
        out = s.lock([s.components()[0]["id"]], "human:ui")
        assert out == {"queued": True, "command": 1}
        assert s.info()["queued_commands"] == 1
        backend.modal_open = False
        wait_for(lambda: [d for d in ev.of("busy") if not d["busy"]], timeout=3.0)
        done = wait_for(lambda: ev.of("command"), timeout=3.0)
        assert done == [{"n": 1, "status": "done"}]
        uuid = uuid_of(s, s.components()[0]["ref"])
        assert backend.pose(uuid).locked
        assert s.info()["queued_commands"] == 0
    finally:
        s.close()


def test_a_persistent_uuid_difference_is_logged_once(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        uuid = uuid_of(s, "C1")
        reads = s.stats["static_reads"]
        del backend._state.footprints[uuid]  # pyright: ignore[reportPrivateUsage]
        other = uuid_of(s, "C2")
        backend.user_edit(other, x=backend.pose(other).x + 500_000)
        wait_for(lambda: s.stats["polls"] > 5)
        backend.user_edit(other, x=backend.pose(other).x + 500_000)
        time.sleep(0.3)
        log = s._log  # pyright: ignore[reportPrivateUsage]
        assert log is not None
        assert [e["event"] for e in SessionLog.read(log.path)].count("uuid_mismatch") == 1
        assert s.stats["static_reads"] == reads + 1
    finally:
        s.close()


def test_worker_thread_owns_every_bridge_call(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    seen: set[int] = set()
    import threading

    real = backend.footprints

    def spy() -> Any:
        seen.add(threading.get_ident())
        return real()

    backend.footprints = spy  # type: ignore[method-assign]
    try:
        s.apply(_nudge("C1"), None, None, False, "agent:t")
        wait_for(lambda: s.stats["polls"] > 2)
        assert seen == {s.worker_ident}
    finally:
        s.close()


def test_holds_survive_a_new_session_on_the_same_board(tmp_path: Path) -> None:
    s, backend, ev, _board = live_session(tmp_path)
    try:
        uuid = uuid_of(s, "C1")
        backend.user_edit(uuid, x=backend.pose(uuid).x + 1_000_000)
        wait_for(lambda: ev.of("user_changes"), timeout=3.0)
        assert ev.of("user_changes")[0]["newly_held_refs"] == ["C1"]
    finally:
        s.close()
    # a new session on the same board (same KiCad, same data folder) restores the hold
    from copperlint.daemon.board import BoardSession
    from copperlint.daemon.jobs import JobRegistry

    from .boards import Events

    again = BoardSession(
        "s9",
        "live",
        emit=Events(),
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "run" / "tmp",
        options=FAST,
        backend_factory=lambda: backend,
        job_registry=JobRegistry(),
    )
    try:
        assert next(c for c in again.components() if c["ref"] == "C1")["held"]
        released = again.release_hold([next(c["id"] for c in again.components() if c["ref"] == "C1")])
        assert released == {"released": ["C1"]}
    finally:
        again.close()


def test_select_with_zoom_zooms_to_the_selection(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        out = s.select([], ["C1"], None, True)
        assert out["zoomed"] is True and out["selected_refs"] == ["C1"]
        assert backend.actions[-1] == "common.Control.zoomFitSelection"
        n = len(backend.actions)
        assert s.select([], ["C1"], None, False)["zoomed"] is False
        assert len(backend.actions) == n
    finally:
        s.close()


def test_board_session_commits_an_idle_transaction_once(tmp_path: Path) -> None:
    from dataclasses import replace

    s, _backend, _ev, _board = live_session(tmp_path, replace(FAST, txn_idle_commit_s=0.3))
    try:
        s.begin("t", "agent:t")
        s.apply(_nudge("C1"), "test", None, False, "agent:t")
        assert s.info()["txn"] is not None
        wait_for(lambda: s.info()["txn"] is None, timeout=5.0)
        kinds = [r["event"] for r in s.log(0, 200)]
        assert kinds.count("txn_idle_commit") == 1
    finally:
        s.close()


def test_session_info_lists_the_enabled_overlay_layers(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        layers = s.info()["overlays"]["layers"]
        assert layers == sorted(layers, key=lambda n: (not n.startswith("User."), n))  # User.N first
        enabled = {n for n in backend.enabled_layers() if n.endswith(".User") or n.startswith("User.")}
        assert set(layers) == enabled and layers
        assert all("Cu" not in n for n in layers)
    finally:
        s.close()


def test_unchanged_board_is_watched_with_boxes_only(tmp_path: Path) -> None:
    s, backend, _ev, _board = live_session(tmp_path)
    try:
        wait_for(lambda: s.stats["box_polls"] >= 5)
        reads = backend.footprint_reads
        time.sleep(0.4)
        assert backend.footprint_reads == reads  # no full read while the boxes stay the same
        assert backend.box_reads > 5
    finally:
        s.close()


def test_a_moved_part_is_found_through_the_box_signal(tmp_path: Path) -> None:
    s, backend, ev, _board = live_session(tmp_path)
    try:
        wait_for(lambda: s.stats["box_polls"] >= 2)
        uuid = uuid_of(s, "C1")
        backend.user_edit(uuid, x=backend.pose(uuid).x + 1_000_000)
        assert wait_for(lambda: ev.of("user_changes"), timeout=3.0)[0]["moved_refs"] == ["C1"]
    finally:
        s.close()


def test_a_half_turn_is_invisible_to_boxes_but_the_periodic_full_read_finds_it(tmp_path: Path) -> None:
    from dataclasses import replace

    s, backend, ev, _board = live_session(tmp_path, replace(FAST, full_read_s=0.4))
    try:
        wait_for(lambda: s.stats["box_polls"] >= 2)
        uuid = uuid_of(s, "C1")
        before = backend.footprint_reads
        backend.user_edit(uuid, rot=(backend.pose(uuid).rot + 180_000) % 360_000)
        assert wait_for(lambda: ev.of("user_changes"), timeout=3.0)[0]["moved_refs"] == ["C1"]
        assert backend.footprint_reads > before
    finally:
        s.close()
