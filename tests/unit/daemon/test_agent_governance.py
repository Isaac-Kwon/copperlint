"""What a person controls about agents: commits that wait for them, limits, notes and confirm-before-send."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, stripped_board

from copperlint.bridge.model_backend import ModelBackend
from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.jobs import JobRegistry
from copperlint.daemon.service import SessionContext, SessionSpec

from .boards import FAST, copy_board, wait_for
from .conftest import MakeServer, Running
from .test_assembly_runner import ready_card

Live = tuple[Running, ModelBackend, str, tuple[str, str]]
AGENT = "agent:a"


SKEW = [0.0]
"""Seconds the sessions' clock runs ahead, moved by the wall-time test."""


def _serve(make_server: MakeServer, board: Path) -> Live:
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
            config=ctx.config,
            clock=lambda: time.monotonic() + SKEW[0],
            backend_factory=lambda: backend,
            job_registry=JobRegistry(),
        )

    run = make_server(factory=factory)
    r = run.request("POST", "/api/v1/sessions", body={"mode": "live", "kicad_socket": "ipc://fake"})
    assert r.status == 200, r.body
    sid = r.json()["session"]
    return run, backend, sid, run.login(sid)


@pytest.fixture
def live(make_server: MakeServer, tmp_path: Path) -> Live:
    return _serve(make_server, copy_board(tmp_path))


@pytest.fixture
def unplaced(make_server: MakeServer, tmp_path: Path) -> Live:
    """A board whose parts still sit beside the outline, for the assembly steps."""
    return _serve(make_server, stripped_board(tmp_path, "i2c-moisture-sensor"))


def _ui(at: Live, path: str, body: dict[str, Any]) -> Any:
    run, _backend, sid, (cookie, csrf) = at
    return run.request(
        "POST",
        f"/api/v1/sessions/{sid}{path}",
        body=body,
        bearer=None,
        cookie=cookie,
        csrf=csrf,
        origin=f"http://127.0.0.1:{run.port}",
    )


def _session(at: Live) -> Any:
    return at[0].daemon.get_session(at[2])


def _uuid(at: Live, ref: str) -> str:
    s = _session(at)
    cid = next(c["id"] for c in s.components() if c["ref"] == ref)
    static = s._static  # pyright: ignore[reportPrivateUsage]
    return static.footprints[static.index[cid]].fp_uuid


def _nudge(ref: str) -> list[dict[str, Any]]:
    return [{"tool": "nudge", "args": {"ref": ref, "dx_mm": 0.5, "dy_mm": 0}}]


def _apply(at: Live, ref: str = "C1", **kw: Any) -> dict[str, Any]:
    return _session(at).apply(_nudge(ref), None, None, False, AGENT, True, **kw)


def _events(at: Live) -> list[dict[str, Any]]:
    return _session(at).log(0, 200)


def _named(at: Live, event: str) -> list[dict[str, Any]]:
    return [e for e in _events(at) if e["event"] == event]


def _switch_on(at: Live) -> None:
    r = _ui(at, "/agents/approve-commits", {"on": True})
    assert r.status == 200, r.body
    assert _session(at).info()["agents"]["approve_commits"] is True


def test_switch_off_commits_at_once_and_logs_no_new_fields(live: Live) -> None:
    out = _apply(live)
    assert out["txn_state"] in ("committed", "rolled_back")
    assert _session(live).info()["txn"] is None
    assert not any("note" in e for e in _events(live))


def test_a_commit_waits_and_only_the_window_accepts_it(live: Live) -> None:
    run, _backend, sid, _auth = live
    _switch_on(live)
    out = _apply(live, note="closer to the pin")
    assert out["txn_state"] == "pending" and out["applied"]
    txn = _session(live).info()["txn"]
    assert txn["state"] == "pending" and txn["pending"]["moved_refs"] == ["C1"]
    assert txn["pending"]["note"] == "closer to the pin"

    for call in (lambda: _apply(live, "C2"), lambda: _session(live).begin(None, AGENT)):
        with pytest.raises(ServiceError) as exc:
            call()
        assert exc.value.code == "pending_commit" and exc.value.retryable

    for path in ("/txn/commit", "/txn/rollback"):
        r = _ui(live, path, {})
        assert r.status == 409 and r.json()["error"]["code"] == "pending_commit", r.body

    r = _ui(live, "/txn/accept", {"txn": txn["id"]})
    assert r.status == 200 and r.json()["committed"], r.body
    assert _session(live).info()["txn"] is None
    assert [e["note"] for e in _named(live, "commit")] == ["closer to the pin"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/agents/approve-commits", {"on": True}),
        ("/txn/accept", {"txn": 1}),
        ("/txn/reject", {"txn": 1}),
    ],
)
def test_the_daemon_token_may_not_decide(live: Live, path: str, body: dict[str, Any]) -> None:
    run, _backend, sid, _auth = live
    r = run.request("POST", f"/api/v1/sessions/{sid}{path}", body=body)
    assert r.status == 403, r.body


def test_reject_rolls_the_board_back(live: Live) -> None:
    _switch_on(live)
    before = _session(live).info()["state_hash"]
    _apply(live)
    txn = _session(live).info()["txn"]["id"]
    r = _ui(live, "/txn/reject", {"txn": txn, "reason": "not there"})
    assert r.status == 200, r.body
    assert _session(live).info()["state_hash"] == before
    assert [e["reason"] for e in _named(live, "txn_rejected")] == ["not there"]


def test_the_agent_may_withdraw_its_waiting_commit(live: Live) -> None:
    _switch_on(live)
    _apply(live)
    _session(live).rollback(AGENT)
    assert _session(live).info()["txn"] is None


def test_the_gate_runs_at_accept(live: Live) -> None:
    _switch_on(live)
    s = _session(live)
    s.begin("far away", AGENT)
    far = [{"tool": "move_to", "args": {"ref": "C1", "x_mm": 500.0, "y_mm": 500.0}}]
    s.apply(far, None, None, False, AGENT, True)
    out = s.commit(AGENT)
    assert out["pending"] and out["hard_now"] > out["hard_before"]
    r = _ui(live, "/txn/accept", {"txn": out["txn"]["id"]})
    assert r.status == 200, r.body
    assert r.json()["committed"] is False and r.json()["rollback"] is not None


def test_undo_in_kicad_drops_the_waiting_commit(live: Live) -> None:
    _switch_on(live)
    _apply(live)
    live[1].run_action("common.Interactive.undo")
    wait_for(lambda: _named(live, "txn_pending_reverted"), timeout=5.0)
    # The log line is written during the sync step; info() is the snapshot published when that step ends.
    wait_for(lambda: _session(live).info()["txn"] is None, timeout=5.0)


def _close_and_read(s: Any) -> str:
    path = s._log.path  # pyright: ignore[reportPrivateUsage]
    s.close()
    return path.read_text(encoding="utf-8")


def test_closing_with_a_waiting_commit_rolls_it_back(live: Live) -> None:
    _switch_on(live)
    backend = live[1]
    uuid = _uuid(live, "C1")
    before = backend.pose(uuid)
    _apply(live)
    assert backend.pose(uuid) != before
    text = _close_and_read(_session(live))
    assert backend.pose(uuid) == before
    assert '"txn_pending_dropped"' in text and '"close_rollback"' in text and '"close_commit"' not in text


def test_closing_with_an_open_agent_transaction_does_not_skip_the_approval(live: Live) -> None:
    _switch_on(live)
    uuid = _uuid(live, "C1")
    before = live[1].pose(uuid)
    _session(live).begin(None, AGENT)
    _apply(live)
    text = _close_and_read(_session(live))
    assert live[1].pose(uuid) == before and '"close_rollback"' in text


def _plan(at: Live) -> Any:
    """A proposed and written assembly plan; returns the reader of the saved document."""
    s = _session(at)
    s.propose_assembly({"start": "proposal", "ops": [FAST_PARAMS]}, "human:ui")
    return s.assembly_plan_doc


def _progress(doc: dict[str, Any]) -> tuple[Any, ...]:
    prog = doc.get("progress") or {}
    return ([c.get("status", "todo") for c in doc["clusters"]], prog.get("anchors"), prog.get("bodies", {}))


def _assemble_until_pending(at: Live) -> tuple[dict[str, Any], dict[str, Any]]:
    """Answer steps with the switch on until one waits; returns (the plan before it, the step result)."""
    s = _session(at)
    for _ in range(20):
        card = ready_card(s)
        before = s.assembly_plan_doc()
        answer = "accept" if "accept" in card["answers"] else card["answers"][0]
        args = {"answer": answer, "step_id": card["step_id"], "index": 0}
        out = s.assembly_step(args, AGENT)
        if out["result"] == "pending":
            return before, out
    raise AssertionError("no step waited for the person")


@pytest.mark.parametrize("decision", ["accept", "reject"])
def test_the_plan_records_a_step_only_after_it_is_accepted(unplaced: Live, decision: str) -> None:
    live = unplaced
    saved = _plan(live)
    _switch_on(live)
    before, out = _assemble_until_pending(live)
    assert _progress(saved()) == _progress(before)
    with pytest.raises(ServiceError) as exc:
        _session(live).assembly_step({"answer": "skip", "step_id": out["step_id"]}, "human:ui")
    assert exc.value.code == "pending_commit"
    r = _ui(live, f"/txn/{decision}", {"txn": out["txn"]["id"]})
    assert r.status == 200, r.body
    recorded = decision == "accept" and r.json()["committed"]
    assert (_progress(saved()) != _progress(before)) is recorded


def test_a_step_limit_stops_the_agent_until_resume(live: Live) -> None:
    run = live[0]
    run.daemon.config.agents_limits_max_steps = 1
    _apply(live)
    with pytest.raises(ServiceError) as exc:
        _apply(live, "C2")
    assert exc.value.code == "limit_reached" and exc.value.details == {"which": "max_steps", "value": 1}
    assert _session(live).info()["agents"]["limits_hit"][AGENT]["which"] == "max_steps"
    assert [e["which"] for e in _named(live, "limit_reached")] == ["max_steps"]
    assert _ui(live, "/agents/resume", {}).status == 200
    _apply(live, "C2")


def test_a_note_is_logged_and_kept_in_history(live: Live) -> None:
    _apply(live, note="why I moved it")
    assert [e["note"] for e in _named(live, "step")] == ["why I moved it"]
    assert any(h.get("note") == "why I moved it" for h in _session(live).history())


def test_the_daemon_token_may_not_resume_agents(live: Live) -> None:
    run, _backend, sid, _auth = live
    assert _ui(live, "/agents/pause", {}).status == 200
    r = run.request("POST", f"/api/v1/sessions/{sid}/agents/resume", body={})
    assert r.status == 403, r.body
    assert _session(live).info()["agents"]["paused"] is True


def test_wall_time_counts_neither_refused_writes_nor_waiting(live: Live) -> None:
    SKEW[0] = 0.0
    live[0].daemon.config.agents_limits_max_wall_s = 50
    with pytest.raises(ServiceError) as exc:
        _session(live).apply(_nudge("C1"), None, "sha256:other", False, AGENT, True)
    assert exc.value.code == "stale_state"
    SKEW[0] += 100
    _apply(live)  # the refused write did not start the clock
    _switch_on(live)
    _apply(live)
    SKEW[0] += 100
    r = _ui(live, "/txn/accept", {"txn": _session(live).info()["txn"]["id"]})
    assert r.status == 200, r.body
    _apply(live)  # nor did the wait count
    _session(live).rollback(AGENT)
    SKEW[0] += 100
    with pytest.raises(ServiceError) as exc:
        _apply(live)
    assert exc.value.details == {"which": "max_wall_s", "value": 50}


def test_only_assembly_commits_reach_the_assembly_service(live: Live) -> None:
    svc = _session(live)._assembly()  # pyright: ignore[reportPrivateUsage]
    _switch_on(live)
    _apply(live)
    r = _ui(live, "/txn/accept", {"txn": _session(live).info()["txn"]["id"]})
    assert r.status == 200, r.body
    assert svc._settled == {} and svc._waiting == {}


@pytest.mark.parametrize("fails", [False, True])
def test_the_plan_record_is_written_under_the_lock_and_may_fail(
    unplaced: Live, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    saved = _plan(unplaced)
    _switch_on(unplaced)
    before, out = _assemble_until_pending(unplaced)
    svc = _session(unplaced)._assembly()  # pyright: ignore[reportPrivateUsage]
    store = svc._store_for()  # pyright: ignore[reportPrivateUsage]
    write, held = store.write, []

    def spy(doc: dict[str, Any]) -> None:
        held.append(svc.lock._is_owned())  # pyright: ignore[reportAttributeAccessIssue]
        if fails:
            raise OSError("disk full")
        write(doc)

    monkeypatch.setattr(store, "write", spy)
    r = _ui(unplaced, "/txn/accept", {"txn": out["txn"]["id"]})
    assert r.status == 200 and r.json()["committed"], r.body
    assert held == [True]
    info = _session(unplaced).info()
    assert info["txn"] is None and info["state_hash"] == r.json()["state_hash"]
    assert (_progress(saved()) == _progress(before)) is fails
