"""Every action the window offers, through the HTTP API with a browser-style login."""

from __future__ import annotations

from typing import Any

import pytest

from copperlint.daemon import api
from copperlint.daemon.events import BusClosed

from .conftest import BOARD, MakeServer, Running
from .ui_fake import LiveFakeSession, create_live_fake


class Ui:
    """What the viewer's fetch calls look like: cookie, X-Copperlint-CSRF and a same-origin Origin."""

    def __init__(self, run: Running) -> None:
        self.run = run
        self.cookie, self.csrf = run.login()
        self.origin = f"http://127.0.0.1:{run.port}"

    def get(self, path: str) -> Any:
        return self.run.request("GET", path, bearer=None, cookie=self.cookie)

    def send(self, method: str, path: str, body: dict[str, Any] | None = None, csrf: str | None = "") -> Any:
        return self.run.request(
            method,
            path,
            body=body if method == "POST" else None,
            bearer=None,
            cookie=self.cookie,
            csrf=self.csrf if csrf == "" else csrf,
            origin=self.origin,
        )

    def post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        return self.send("POST", path, body or {})

    def events(self) -> list[tuple[str, dict[str, Any]]]:
        sub = self.run.daemon.bus.subscribe(None, 0)
        out: list[tuple[str, dict[str, Any]]] = []
        try:
            while True:
                ev = sub.get(0.01)
                if ev is None:
                    break
                out.append((ev.type, ev.data))
        except BusClosed:
            pass
        finally:
            sub.close()
        return out

    def types(self, name: str) -> list[dict[str, Any]]:
        return [d for t, d in self.events() if t == name]


@pytest.fixture
def ui(make_server: MakeServer) -> Ui:
    return Ui(make_server(factory=create_live_fake))


def live(ui: Ui) -> tuple[str, LiveFakeSession]:
    r = ui.post("/api/v1/sessions", {"mode": "live", "kicad_socket": "ipc://fake"})
    assert r.status == 200, r.body
    sid = r.json()["session"]
    sess = ui.run.daemon.get_session(sid)
    assert isinstance(sess, LiveFakeSession)
    return sid, sess


def first_violation(ui: Ui, sid: str) -> dict[str, Any]:
    rows = ui.get(f"/api/v1/sessions/{sid}/report?limit=50").json()["body"]["violations"]
    assert rows, "the fixture board must have at least one violation"
    return next((v for v in rows if v.get("refs")), rows[0])


def test_boot_lists_live_session_and_csrf(ui: Ui) -> None:
    sid, _ = live(ui)
    boot = ui.get("/api/v1/bootstrap").json()
    assert boot["csrf"] == ui.csrf and boot["active"] == sid
    info = boot["sessions"][0]
    assert info["mode"] == "live" and info["connection"] == "connected" and info["agents"]["paused"] is False
    assert (
        ui.post("/api/v1/sessions", {"mode": "live", "kicad_socket": "ipc://fake"}).json()["session"] == sid
    )


def test_select_in_kicad_by_violation_and_by_ids(ui: Ui) -> None:
    sid, sess = live(ui)
    v = first_violation(ui, sid)
    r = ui.post(f"/api/v1/sessions/{sid}/select", {"violation_id": v["id"], "zoom": True})
    assert r.status == 200 and r.json()["zoomed"] is True
    assert ("select_args", {"ids": [], "refs": [], "violation_id": v["id"], "zoom": True}) in sess.calls
    assert ui.types("selection")[-1]["refs"] == list(v.get("refs", []))
    r = ui.post(f"/api/v1/sessions/{sid}/select", {"ids": ["abc"], "zoom": False})
    assert r.json() == {"selected": ["abc"], "zoomed": False}
    assert ui.post(f"/api/v1/sessions/{sid}/select", {"violation_id": "NOPE:000000000000"}).status == 404
    assert ui.post(f"/api/v1/sessions/{sid}/select", {"zoom": "yes"}).status == 400


def test_select_is_refused_without_kicad(ui: Ui) -> None:
    r = ui.post("/api/v1/sessions", {"mode": "offline", "board_path": str(BOARD)})
    sid = r.json()["session"]
    err = ui.post(f"/api/v1/sessions/{sid}/select", {"ids": ["a"], "zoom": True})
    assert err.status == 503 and err.json()["error"]["code"] == "unavailable"


def test_pause_resume_and_lock_still_works_while_paused(ui: Ui) -> None:
    sid, sess = live(ui)
    assert ui.post(f"/api/v1/sessions/{sid}/agents/pause").json()["agents"]["paused"] is True
    assert ui.get(f"/api/v1/sessions/{sid}/state").json()["agents"]["paused"] is True
    assert ui.post(f"/api/v1/sessions/{sid}/lock", {"ids": ["u1"]}).status == 200
    assert sess.locked == {"u1"}
    assert ui.post(f"/api/v1/sessions/{sid}/lock", {"ids": []}).status == 400
    sess.escalated = True
    info = ui.post(f"/api/v1/sessions/{sid}/agents/resume").json()
    assert info["agents"] == {"paused": False, "escalated": False}
    assert [d["paused"] for d in ui.types("agents")] == [True, False]


def test_human_write_during_agent_transaction_gets_409_then_commit_and_retry(ui: Ui) -> None:
    sid, sess = live(ui)
    sess.open_agent_txn("agent:mcp1")
    r = ui.post(f"/api/v1/sessions/{sid}/lint")
    assert r.status == 409 and r.json()["error"]["code"] == "transaction_open"
    assert r.json()["error"]["details"]["owner"] == "agent:mcp1"
    assert ui.get(f"/api/v1/sessions/{sid}/state").json()["txn"]["owner"] == "agent:mcp1"
    out = ui.post(f"/api/v1/sessions/{sid}/txn/commit").json()
    assert out["committed"] is True and out["rollback"] is None
    assert ui.get(f"/api/v1/sessions/{sid}/state").json()["txn"] is None
    assert ui.post(f"/api/v1/sessions/{sid}/lint").status == 200
    assert [d["state"] for d in ui.types("txn")] == ["open", "committed"]


def test_human_rollback_of_agent_work_and_nothing_to_roll_back(ui: Ui) -> None:
    sid, sess = live(ui)
    assert ui.post(f"/api/v1/sessions/{sid}/txn/rollback").status == 409
    sess.open_agent_txn()
    assert ui.post(f"/api/v1/sessions/{sid}/txn/rollback").status == 200
    assert ui.types("txn")[-1]["state"] == "rolled_back"


def test_revert_to_checkpoint(ui: Ui) -> None:
    sid, _ = live(ui)
    info = ui.get(f"/api/v1/sessions/{sid}/state").json()
    cp = info["checkpoints"][0]["id"]
    assert ui.post(f"/api/v1/sessions/{sid}/revert", {"checkpoint": cp}).status == 200
    assert ui.post(f"/api/v1/sessions/{sid}/revert", {"checkpoint": 99}).status == 400
    assert ui.post(f"/api/v1/sessions/{sid}/revert", {"checkpoint": -1}).status == 400
    assert ui.post(f"/api/v1/sessions/{sid}/revert", {}).status == 400


def test_release_hold_never_unlocks_in_kicad(ui: Ui) -> None:
    sid, sess = live(ui)
    ui.post(f"/api/v1/sessions/{sid}/lock", {"ids": ["u1", "u2"]})
    assert ui.get(f"/api/v1/sessions/{sid}/state").json()["board"]["held"] == 2
    out = ui.post(f"/api/v1/sessions/{sid}/holds/release", {"ids": ["u1"]}).json()
    assert out["released"] == ["u1"]
    assert sess.locked == {"u1", "u2"} and sess.held == {"u2"}
    assert ui.post(f"/api/v1/sessions/{sid}/holds/release", {"ids": "u1"}).status == 400


def test_decide_a_bulk_change_and_release_all_holds(ui: Ui) -> None:
    sid, sess = live(ui)
    base = f"/api/v1/sessions/{sid}/holds"
    err = ui.post(f"{base}/bulk", {"decision": "hold"})
    assert err.status == 409 and err.json()["error"]["code"] == "no_pending_bulk_change"
    assert ui.post(f"{base}/bulk", {"decision": "maybe"}).status == 400
    assert ui.post(f"{base}/bulk", {}).status == 400
    sess.pending_bulk = {"u1", "u2", "u3"}  # type: ignore[attr-defined]
    assert ui.post(f"{base}/bulk", {"decision": "leave"}).json() == {"decision": "leave", "count": 3}
    assert sess.held == set()
    sess.pending_bulk = {"u1", "u2"}  # type: ignore[attr-defined]
    assert ui.post(f"{base}/bulk", {"decision": "hold"}).json()["count"] == 2 and sess.held == {"u1", "u2"}
    sess.locked.add("u1")
    assert ui.post(f"{base}/release-all").json() == {"released": ["u1", "u2"]}
    assert sess.held == set() and sess.locked == {"u1"}
    # window only: the browser login is needed, the CSRF header too
    assert ui.send("POST", f"{base}/release-all", {}, csrf=None).status in (401, 403)


def test_a_person_cancels_a_job_from_the_window(ui: Ui) -> None:
    sid, sess = live(ui)
    seen: list[tuple[str, str]] = []

    def cancel_job(job: str, actor: str = "human") -> dict[str, Any]:
        seen.append((job, actor))
        return {"job": job, "kind": "place", "status": "cancelled"}

    sess.cancel_job = cancel_job  # type: ignore[method-assign]
    out = ui.post(f"/api/v1/sessions/{sid}/jobs/job-9/cancel")
    assert out.status == 200 and out.json()["status"] == "cancelled"
    assert seen == [("job-9", "human:ui")]
    # window only: the CSRF header is needed
    assert ui.send("POST", f"/api/v1/sessions/{sid}/jobs/job-9/cancel", {}, csrf=None).status in (401, 403)


def test_overlay_layer_refresh_and_clear(ui: Ui) -> None:
    sid, sess = live(ui)
    err = ui.post(f"/api/v1/sessions/{sid}/overlays/refresh")
    assert err.status == 409 and err.json()["error"]["code"] == "overlay_layer_not_set"
    assert ui.post(f"/api/v1/sessions/{sid}/overlays/layer", {"layer": "F.Cu"}).status == 409
    assert ui.post(f"/api/v1/sessions/{sid}/overlays/layer", {"layer": ""}).status == 400
    assert (
        ui.post(f"/api/v1/sessions/{sid}/overlays/layer", {"layer": "User.1"}).json()["overlays"]["layer"]
        == "User.1"
    )
    assert ui.post(f"/api/v1/sessions/{sid}/overlays/refresh").status == 200
    assert ui.get(f"/api/v1/sessions/{sid}/state").json()["overlays"]["count"] == sess.overlay_count > 0
    assert ui.post(f"/api/v1/sessions/{sid}/overlays/clear").status == 200
    assert [d["count"] > 0 for d in ui.types("overlays")][-2:] == [True, False]


def test_drc_job_and_checkpoint_decision(ui: Ui) -> None:
    sid, sess = live(ui)
    job = ui.post(f"/api/v1/sessions/{sid}/drc").json()["job"]
    assert ui.get(f"/api/v1/sessions/{sid}/jobs/{job}").json()["status"] == "done"
    assert ui.types("job")[-1]["kind"] == "drc"
    cp = sess.request_checkpoint("approval", "Move the connector?", "agent:mcp1")
    assert ui.types("checkpoint_request")[-1]["message"] == "Move the connector?"
    out = ui.post(
        f"/api/v1/sessions/{sid}/checkpoints/{cp}", {"decision": "reject", "note": "keep it"}
    ).json()
    assert out["status"] == "reject" and out["note"] == "keep it"
    assert ui.post(f"/api/v1/sessions/{sid}/checkpoints/{cp}", {"decision": "maybe"}).status == 400
    assert ui.post(f"/api/v1/sessions/{sid}/checkpoints/job-9", {"decision": "approve"}).status == 404


def test_flow_skip_and_placer_from_the_window(ui: Ui) -> None:
    sid, sess = live(ui)
    assert ui.get(f"/api/v1/sessions/{sid}/flow").json()["current"] == "plan"
    out = ui.post(
        f"/api/v1/sessions/{sid}/flow/skip", {"stage": "plan", "by": "A. Designer", "note": "later"}
    )
    assert out.json()["skips"] == {"plan": "A. Designer"}
    assert ("skip_stage", ("plan", "A. Designer", "later", True)) in sess.calls
    ui.post(f"/api/v1/sessions/{sid}/flow/skip", {"stage": "plan", "skip": False})
    assert sess.skips == {}
    for bad in ({}, {"stage": 3}, {"stage": "plan", "skip": "yes"}, {"stage": "plan", "note": "x" * 501}):
        assert ui.post(f"/api/v1/sessions/{sid}/flow/skip", bad).status == 400, bad
    job = ui.post(f"/api/v1/sessions/{sid}/place", {"mode": "scratch", "seed": 7}).json()["job"]
    assert ui.get(f"/api/v1/sessions/{sid}/jobs/{job}").json()["status"] == "done"
    assert ("run_placer", ("scratch", 7, "human:ui")) in sess.calls
    assert ui.post(f"/api/v1/sessions/{sid}/place", {"mode": 1}).status == 400
    assert ui.post(f"/api/v1/sessions/{sid}/place", {"seed": True}).status == 400


def test_busy_kicad_queues_then_runs_once_and_cancel(ui: Ui) -> None:
    sid, sess = live(ui)
    sess.set_busy(True)
    r = ui.post(f"/api/v1/sessions/{sid}/lock", {"ids": ["u1"]})
    assert r.status == 202 and r.json() == {"queued": True, "command": 1}
    r2 = ui.post(f"/api/v1/sessions/{sid}/lock", {"ids": ["u2"]})
    assert r2.json()["command"] == 2
    assert ui.get(f"/api/v1/sessions/{sid}/state").json()["queued_commands"] == 2
    assert ui.send("DELETE", f"/api/v1/sessions/{sid}/commands/2").status == 200
    assert ui.send("DELETE", f"/api/v1/sessions/{sid}/commands/2").status == 404
    sess.set_busy(False)
    assert sess.locked == {"u1"}
    done = [(d["n"], d["status"]) for d in ui.types("command")]
    assert done == [(2, "cancelled"), (1, "done")]


def test_export_and_reload_are_offline_only(ui: Ui, tmp_path: Any) -> None:
    sid, _ = live(ui)
    assert ui.post(f"/api/v1/sessions/{sid}/export", {}).status == 503
    assert ui.post(f"/api/v1/sessions/{sid}/reload", {"discard": False}).status == 503
    off = ui.post("/api/v1/sessions", {"mode": "offline", "board_path": str(BOARD)}).json()["session"]
    assert ui.post(f"/api/v1/sessions/{off}/export", {}).status == 200
    dest = tmp_path / "out"
    assert ui.post(f"/api/v1/sessions/{off}/export", {"dest_dir": str(dest)}).json()["path"].endswith("out")
    assert ui.post(f"/api/v1/sessions/{off}/export", {"dest_dir": str(BOARD.parent)}).status == 400
    assert ui.post(f"/api/v1/sessions/{off}/reload", {"discard": True}).status == 200
    assert ui.post(f"/api/v1/sessions/{off}/reload", {"discard": "yes"}).status == 400


def test_lint_now_announces_a_report_and_history_log_meta_svg(ui: Ui) -> None:
    sid, sess = live(ui)
    assert ui.post(f"/api/v1/sessions/{sid}/lint").status == 200
    assert ui.types("report")
    hist = ui.get(f"/api/v1/sessions/{sid}/history").json()["points"]
    assert hist[0]["source"] == "initial" and {"hard", "soft_cost"} <= set(hist[0])
    log = ui.get(f"/api/v1/sessions/{sid}/log?after_seq=0&limit=10").json()["events"]
    assert log[0]["event"] == "open"
    assert ui.get(f"/api/v1/sessions/{sid}/log?limit=201").status == 400
    meta = ui.get(f"/api/v1/sessions/{sid}/board-meta").json()
    assert len(meta["frame"]["view_box"]) == 4 and meta["footprints"][0]["bbox_mm"]
    svg = ui.get(f"/api/v1/sessions/{sid}/board.svg?width=600&v=abc")
    assert svg.status == 200 and svg.headers["Content-Security-Policy"].startswith("default-src 'none'")
    v = first_violation(ui, sid)
    assert ui.get(f"/api/v1/sessions/{sid}/board.svg?focus={v['id']}&width=400").status == 200
    assert ui.get("/api/v1/mcp-sessions").json() == {"mcp_sessions": []}
    assert sess.calls.count(("lint", None)) == 1


def test_visibility_and_close(ui: Ui) -> None:
    sid, sess = live(ui)
    assert ui.post("/api/v1/ui/visibility", {"visible": False, "session": sid}).status == 200
    assert ui.post("/api/v1/ui/visibility", {"visible": "no"}).status == 400
    assert ("visible", False) in sess.calls
    assert ui.send("DELETE", f"/api/v1/sessions/{sid}").status == 200 and sess.closed == 1
    assert ui.get(f"/api/v1/sessions/{sid}/state").status == 404


def test_report_session_is_read_only(ui: Ui) -> None:
    from .conftest import EXAMPLE_REPORT

    sid = ui.post("/api/v1/sessions", {"mode": "report", "report_path": str(EXAMPLE_REPORT)}).json()[
        "session"
    ]
    assert ui.get(f"/api/v1/sessions/{sid}/state").json()["connection"] == "report"
    for path, body in (("lint", {}), ("agents/pause", {}), ("lock", {"ids": ["a"]}), ("overlays/clear", {})):
        r = ui.post(f"/api/v1/sessions/{sid}/{path}", body)
        assert r.status == 409 and r.json()["error"]["code"] == "read_only", path


MUTATING = [r for r in api.ROUTES if r.method in ("POST", "DELETE") and r.auth == "api"]


@pytest.mark.parametrize("route", MUTATING, ids=lambda r: f"{r.method} {r.pattern.pattern}")
def test_every_cookie_write_needs_the_csrf_header_and_a_same_origin(ui: Ui, route: api.Route) -> None:
    sid, _ = live(ui)
    path = (
        route.pattern.pattern.removesuffix(r"\Z")
        .replace("(?P<sid>s[1-9][0-9]*)", sid)
        .replace("(?P<job>[A-Za-z0-9_-]{1,64})", "job-1")
        .replace("(?P<n>[0-9]{1,9})", "1")
        .replace("(?P<cid>c[1-9][0-9]{0,8})", "c1")
        .replace("\\", "")
    )
    for csrf in (None, "wrong"):
        r = ui.send(route.method, path, {}, csrf=csrf)
        assert r.status == 403, (path, csrf, r.status)
    r = ui.run.request(
        route.method,
        path,
        body={} if route.method == "POST" else None,
        bearer=None,
        cookie=ui.cookie,
        csrf=ui.csrf,
        origin="http://evil.example",
    )
    assert r.status == 403


ACTION_PATHS = [
    ("POST", "lint", {}),
    ("POST", "select", {"ids": ["a"]}),
    ("POST", "agents/pause", {}),
    ("POST", "agents/resume", {}),
    ("POST", "txn/commit", {}),
    ("POST", "txn/rollback", {}),
    ("POST", "revert", {"checkpoint": 1}),
    ("POST", "lock", {"ids": ["a"]}),
    ("POST", "holds/release", {"ids": ["a"]}),
    ("POST", "overlays/layer", {"layer": "User.1"}),
    ("POST", "overlays/refresh", {}),
    ("POST", "overlays/clear", {}),
    ("POST", "drc", {}),
    ("POST", "flow/skip", {"stage": "plan", "by": "A"}),
    ("POST", "place", {"mode": "scratch"}),
    ("POST", "checkpoints/job-1", {"decision": "approve"}),
    ("POST", "export", {}),
    ("POST", "reload", {}),
    ("DELETE", "commands/1", None),
]


@pytest.mark.parametrize(("method", "path", "body"), ACTION_PATHS, ids=[p[1] for p in ACTION_PATHS])
def test_stub_session_answers_every_action_with_a_structured_error_never_500(
    running: Running, method: str, path: str, body: dict[str, Any] | None
) -> None:
    sid = running.open_report_session()
    cookie, csrf = running.login()
    r = running.request(
        method,
        f"/api/v1/sessions/{sid}/{path}",
        body=body,
        bearer=None,
        cookie=cookie,
        csrf=csrf,
        origin=f"http://127.0.0.1:{running.port}",
    )
    assert r.status in (404, 409, 501, 503), (path, r.status, r.body)
    assert r.json()["error"]["code"] in ("not_implemented", "read_only", "unavailable", "not_found")


@pytest.mark.parametrize("path", ["holds/release", "holds/release-all", "holds/bulk", "jobs/job-1/cancel"])
def test_hold_decisions_refuse_the_agent_token(path: str, running: Running) -> None:
    sid = running.open_report_session()
    r = running.request("POST", f"/api/v1/sessions/{sid}/{path}", body={"ids": ["a"], "decision": "hold"})
    assert r.status == 403 and r.json()["error"]["code"] == "forbidden"
