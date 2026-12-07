"""The UI API over real board sessions (fake KiCad holding a fixture board)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from copperlint.bridge.model_backend import ModelBackend
from copperlint.daemon.board import BoardSession
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.jobs import JobRegistry
from copperlint.daemon.service import SessionContext, SessionSpec

from .boards import FAST, Events, copy_board, wait_for
from .conftest import MakeServer, Running


@pytest.fixture
def live(make_server: MakeServer, tmp_path: Path) -> tuple[Running, ModelBackend]:
    backend = ModelBackend(copy_board(tmp_path))

    def factory(spec: SessionSpec, ctx: SessionContext) -> BoardSession:
        events = Events()

        def emit(type_: str, data: dict[str, Any]) -> None:
            events(type_, data)
            ctx.emit(type_, **data)

        return BoardSession(
            ctx.sid,
            spec.mode,
            emit=emit,
            data_dir=ctx.paths.data_dir,
            tmp_dir=ctx.paths.tmp_dir,
            options=FAST,
            backend_factory=lambda: backend,
            job_registry=JobRegistry(),
        )

    return make_server(factory=factory), backend


def _open(run: Running) -> str:
    r = run.request("POST", "/api/v1/sessions", body={"mode": "live", "kicad_socket": "ipc://fake"})
    assert r.status == 200, r.body
    return r.json()["session"]


def _ui(run: Running, sid: str, path: str, body: dict[str, Any], auth: tuple[str, str]) -> Any:
    cookie, csrf = auth
    return run.request(
        "POST",
        f"/api/v1/sessions/{sid}{path}",
        body=body,
        bearer=None,
        cookie=cookie,
        csrf=csrf,
        origin=f"http://127.0.0.1:{run.port}",
    )


def _comp(run: Running, sid: str, ref: str) -> tuple[str, str]:
    s = run.daemon.get_session(sid)
    c = next(c for c in s.components() if c["ref"] == ref)
    static = s._static  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
    return c["id"], static.footprints[static.index[c["id"]]].fp_uuid


def _nudge(ref: str) -> list[dict[str, Any]]:
    return [{"tool": "nudge", "args": {"ref": ref, "dx_mm": 0.5, "dy_mm": 0}}]


def test_same_board_twice_gives_the_same_session(live: tuple[Running, ModelBackend]) -> None:
    run, _backend = live
    assert _open(run) == _open(run)
    assert len(run.daemon.session_ids()) == 1


def test_ui_write_during_an_agent_transaction(live: tuple[Running, ModelBackend]) -> None:
    run, backend = live
    sid = _open(run)
    auth = run.login(sid)
    s = run.daemon.get_session(sid)
    s.begin("agent work", "agent:a")
    cid, uuid = _comp(run, sid, "C1")
    r = _ui(run, sid, "/lock", {"ids": [cid]}, auth)
    assert r.status == 409 and r.json()["error"]["code"] == "transaction_open"
    r = _ui(run, sid, "/txn/commit", {}, auth)
    assert r.status == 200, r.body
    r = _ui(run, sid, "/lock", {"ids": [cid]}, auth)
    assert r.status == 200, r.body
    assert backend.pose(uuid).locked


def test_ui_write_while_kicad_is_busy_is_queued_and_runs_once(live: tuple[Running, ModelBackend]) -> None:
    run, backend = live
    sid = _open(run)
    auth = run.login(sid)
    cid, uuid = _comp(run, sid, "C1")
    backend.modal_open = True
    r = _ui(run, sid, "/lock", {"ids": [cid]}, auth)
    assert r.status == 202, r.body
    assert r.json() == {"queued": True, "command": 1}
    commits = len(backend.commits)
    backend.modal_open = False
    wait_for(lambda: backend.pose(uuid).locked, timeout=5.0)
    wait_for(lambda: run.daemon.get_session(sid).info()["queued_commands"] == 0)
    assert len(backend.commits) == commits + 1


def test_holds_release_never_unlocks_in_kicad(live: tuple[Running, ModelBackend]) -> None:
    run, backend = live
    sid = _open(run)
    auth = run.login(sid)
    cid, uuid = _comp(run, sid, "C1")
    locked_before = {p.uuid for p in backend.footprints() if p.locked}
    backend.user_edit(uuid, x=backend.pose(uuid).x + 1_000_000)
    s = run.daemon.get_session(sid)
    wait_for(lambda: s.info()["board"]["held"] == 1, timeout=5.0)
    r = _ui(run, sid, "/holds/release", {"ids": [cid]}, auth)
    assert r.status == 200, r.body
    assert s.info()["board"]["held"] == 0
    assert locked_before <= {p.uuid for p in backend.footprints() if p.locked}


def test_pause_stops_agents_but_not_the_human(live: tuple[Running, ModelBackend]) -> None:
    run, backend = live
    sid = _open(run)
    auth = run.login(sid)
    s = run.daemon.get_session(sid)
    assert _ui(run, sid, "/agents/pause", {}, auth).status == 200
    with pytest.raises(ServiceError) as exc:
        s.apply(_nudge("C1"), None, None, True, "agent:a")
    assert exc.value.code == "paused"
    cid, uuid = _comp(run, sid, "C2")
    assert _ui(run, sid, "/lock", {"ids": [cid]}, auth).status == 200
    assert backend.pose(uuid).locked
    assert _ui(run, sid, "/agents/resume", {}, auth).status == 200
    assert s.apply(_nudge("C1"), None, None, True, "agent:a")["txn"]["state"] in ("committed", "rolled_back")
