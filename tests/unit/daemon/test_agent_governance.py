"""What a person controls about agents: commits that wait for them, limits, notes and confirm-before-send."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from copperlint.bridge.model_backend import ModelBackend
from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.jobs import JobRegistry
from copperlint.daemon.service import SessionContext, SessionSpec

from .boards import FAST, copy_board, wait_for
from .conftest import MakeServer, Running

Live = tuple[Running, ModelBackend, str, tuple[str, str]]
AGENT = "agent:a"


@pytest.fixture
def live(make_server: MakeServer, tmp_path: Path) -> Live:
    backend = ModelBackend(copy_board(tmp_path))

    def factory(spec: SessionSpec, ctx: SessionContext) -> BoardSession:
        return BoardSession(
            ctx.sid,
            spec.mode,
            emit=ctx.emit,
            data_dir=ctx.paths.data_dir,
            tmp_dir=ctx.paths.tmp_dir,
            options=FAST,
            config=ctx.config,
            backend_factory=lambda: backend,
            job_registry=JobRegistry(),
        )

    run = make_server(factory=factory)
    r = run.request("POST", "/api/v1/sessions", body={"mode": "live", "kicad_socket": "ipc://fake"})
    assert r.status == 200, r.body
    sid = r.json()["session"]
    return run, backend, sid, run.login(sid)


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
    assert _session(live).info()["txn"] is None


def test_closing_with_a_waiting_commit_commits_it_and_says_so(live: Live) -> None:
    _switch_on(live)
    _apply(live)
    s = _session(live)
    path = s._log.path  # pyright: ignore[reportPrivateUsage]
    s.close()
    text = path.read_text(encoding="utf-8")
    assert '"txn_pending_dropped"' in text and '"close_commit"' in text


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
