"""The assembly routes of the window API: person actions need the window's login, reads accept both."""

from __future__ import annotations

from typing import Any

import pytest

from .asm_fake import AsmFakeSession, create_asm_fake
from .conftest import MakeServer
from .test_ui_actions import Ui


@pytest.fixture
def ui(make_server: MakeServer) -> Ui:
    return Ui(make_server(factory=create_asm_fake))


def live(ui: Ui, plan: bool = True) -> tuple[str, str, AsmFakeSession]:
    r = ui.post("/api/v1/sessions", {"mode": "live", "kicad_socket": "ipc://fake"})
    sid = r.json()["session"]
    sess = ui.run.daemon.get_session(sid)
    assert isinstance(sess, AsmFakeSession)
    if plan:
        sess.make_plan()
    return sid, f"/api/v1/sessions/{sid}/assembly", sess


def test_reads_accept_cookie_and_bearer(ui: Ui) -> None:
    sid, base, sess = live(ui)
    for kind in ("card", "summary", "plan", "proposal"):
        assert ui.get(f"{base}?kind={kind}").json()["kind"] == kind
    assert ui.get(base).json()["kind"] == "card"
    assert ui.get(f"{base}?kind=cluster&cluster=cl-2").json()["cluster"]["id"] == "cl-2"
    bearer = ui.run.request("GET", f"{base}?kind=summary")
    assert bearer.status == 200 and bearer.json()["plan_hash"].startswith("sha256:")
    assert ui.get(f"{base}/shapes").json()["shapes"]
    assert [s["id"] for s in ui.get(f"{base}/shapes?focus=cl-2").json()["shapes"]] == ["cl-2"]
    assert ui.run.request("GET", f"{base}/shapes").status == 200
    assert ("get", ("card", None, None, "human:ui")) in sess.asm_calls


def test_bad_queries(ui: Ui) -> None:
    _, base, _ = live(ui)
    assert ui.get(f"{base}?kind=nope").status == 400
    assert ui.get(f"{base}?kind=cluster").status == 400
    assert ui.get(f"{base}?kind=cluster&cluster=cl-99").status == 404


def test_no_plan_is_a_clear_error(ui: Ui) -> None:
    _, base, _ = live(ui, plan=False)
    r = ui.get(f"{base}?kind=summary")
    assert r.status == 404 and r.json()["error"]["code"] == "no_plan"
    assert ui.get(f"{base}?kind=proposal").status == 200


def test_step_is_a_person_action(ui: Ui) -> None:
    sid, base, sess = live(ui)
    card = ui.get(base).json()
    body = {"answer": "accept", "step_id": card["step_id"]}
    assert ui.run.request("POST", f"{base}/step", body=body).status == 403  # bearer only
    assert ui.send("POST", f"{base}/step", body, csrf=None).status in (401, 403)
    r = ui.post(f"{base}/step", body)
    assert r.status == 200 and r.json()["result"] == "committed"
    args, actor, source = [c for c in sess.asm_calls if c[0] == "step"][-1][1]
    assert (actor, source) == ("human:ui", "person") and args["answer"] == "accept"
    assert ui.types("assembly")[-1]["counts"]["staged"] == 1
    stale = ui.post(f"{base}/step", body)
    assert stale.status == 409 and stale.json()["error"]["code"] == "stale_step"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"answer": "dance", "step_id": "x"},
        {"answer": "accept"},
        {"answer": "choose", "step_id": "x", "index": -1},
        {"answer": "choose", "step_id": "x", "index": True},
        {"answer": "auto", "max_steps": 0},
        {"answer": "auto", "max_steps": 1001},
        {"answer": "auto", "wait_s": -1},
        {"answer": "merge_into", "step_id": "x", "into": 3},
    ],
)
def test_step_bodies_are_validated(ui: Ui, body: dict[str, Any]) -> None:
    _, base, _ = live(ui)
    r = ui.post(f"{base}/step", body)
    assert r.status == 400 and r.json()["error"]["code"] == "invalid_arguments"


def test_auto_run_needs_no_step_id_and_can_be_cancelled(ui: Ui) -> None:
    sid, base, sess = live(ui)
    sess.auto_hold.clear()
    r = ui.post(f"{base}/step", {"answer": "auto", "max_steps": 5, "wait_s": 0})
    assert r.status == 200 and r.json()["result"] == "running" and r.json()["job"] == "job-7"
    assert ui.get(f"/api/v1/sessions/{sid}/jobs/job-7").json()["status"] == "running"
    out = ui.post(f"/api/v1/sessions/{sid}/jobs/job-7/cancel")
    assert out.json()["status"] == "cancelled"


def test_plan_start_and_ops(ui: Ui) -> None:
    sid, base, sess = live(ui, plan=False)
    assert ui.run.request("POST", f"{base}/plan", body={"start": "proposal"}).status == 403
    r = ui.post(f"{base}/plan", {"start": "proposal"})
    assert r.status == 200 and r.json()["written"] is True
    h = ui.get(f"{base}?kind=summary").json()["plan_hash"]
    ops = [{"op": "set", "cluster": "cl-2", "fields": {"slack_mm": 0.7}}]
    r = ui.post(f"{base}/plan", {"ops": ops, "expected_plan_hash": h})
    assert r.status == 200
    rows = {c["id"]: c for c in ui.get(f"{base}?kind=plan").json()["clusters"]}
    assert rows["cl-2"]["slack_mm"] == 0.7
    assert [c for c in sess.asm_calls if c[0] == "plan"][-1][1][1] == "human:ui"
    stale = ui.post(f"{base}/plan", {"ops": ops, "expected_plan_hash": h})
    assert stale.status == 409 and stale.json()["error"]["code"] == "stale_plan"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"start": "scratch"},
        {"ops": "x"},
        {"ops": [1]},
        {"ops": [{"op": "set"}] * 201},
        {"ops": [{"op": "set"}], "replace": "yes"},
        {"ops": [{"op": "set"}], "expected_plan_hash": 5},
    ],
)
def test_plan_bodies_are_validated(ui: Ui, body: dict[str, Any]) -> None:
    _, base, _ = live(ui)
    r = ui.post(f"{base}/plan", body)
    assert r.status == 400 and r.json()["error"]["code"] == "invalid_arguments"


def test_review_only_a_person_marks_reviewed(ui: Ui) -> None:
    sid, base, sess = live(ui)
    assert ui.run.request("POST", f"{base}/review", body={"state": "reviewed", "by": "Ann"}).status == 403
    assert ui.send("POST", f"{base}/review", {"state": "reviewed", "by": "Ann"}, csrf=None).status in (
        401,
        403,
    )
    r = ui.post(f"{base}/review", {"state": "reviewed", "by": " Ann "})
    assert r.status == 200 and r.json()["review"]["by"] == "Ann" and r.json()["review"]["state"] == "reviewed"
    assert ui.get(f"{base}?kind=summary").json()["review"]["state"] == "reviewed"
    assert [c for c in sess.asm_calls if c[0] == "review"][-1][1] == ("reviewed", "Ann", "human:ui")
    assert ui.post(f"{base}/review", {"state": "skipped", "by": "Ann"}).json()["review"]["state"] == "skipped"
    for bad in (
        {"state": "none", "by": "A"},
        {"state": "reviewed"},
        {"state": "reviewed", "by": ""},
        {"state": "reviewed", "by": "  "},
        {"state": "reviewed", "by": "x" * 201},
        {"state": "reviewed", "by": 3},
    ):
        r = ui.post(f"{base}/review", bad)
        assert r.status == 400 and r.json()["error"]["code"] == "invalid_arguments", bad


def test_no_mcp_path_sets_reviewed() -> None:
    from copperlint.mcp import schemas

    text = repr(schemas.TOOLS if hasattr(schemas, "TOOLS") else vars(schemas))
    assert "'state': {'const': 'skipped'}" in text
    assert "'state': {'const': 'reviewed'}" not in text


def test_overlays(ui: Ui) -> None:
    sid, base, sess = live(ui)
    r = ui.post(f"{base}/overlays", {"show": True})
    assert r.status == 409 or r.status >= 400  # no layer chosen yet
    assert r.json()["error"]["code"] == "overlay_layer_not_set"
    ui.post(f"/api/v1/sessions/{sid}/overlays/layer", {"layer": "User.1"})
    r = ui.post(f"{base}/overlays", {"show": True, "parts": ["regions", "bodies"], "focus": "cl-2"})
    assert r.status == 200 and r.json()["created"] == 3 and r.json()["layer"] == "User.1"
    assert [c for c in sess.asm_calls if c[0] == "overlays"][-1][1] == (
        ["regions", "bodies"],
        "cl-2",
        "human:ui",
    )
    r = ui.post(f"{base}/overlays", {"show": False})
    assert r.json()["deleted"] == 3
    # bearer works too, as an agent (a pause or an escalation applies to it)
    assert ui.run.request("POST", f"{base}/overlays", body={"show": False}).status == 200
    assert [c for c in sess.asm_calls if c[0] == "clear"][-1] == ("clear", "agent:api")
    body = {"show": True, "parts": ["bodies"]}
    assert ui.run.request("POST", f"{base}/overlays", body=body).status == 200
    assert [c for c in sess.asm_calls if c[0] == "overlays"][-1][1] == (["bodies"], None, "agent:api")
    for bad in (
        {},
        {"show": "yes"},
        {"show": True, "parts": ["slots", "x"]},
        {"show": True, "parts": "slots"},
        {"show": True, "focus": 4},
    ):
        assert ui.post(f"{base}/overlays", bad).status == 400, bad


def test_no_route_writes_a_file(ui: Ui, monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real = builtins.open
    writes: list[Any] = []

    def spy(file: Any, mode: str = "r", *a: Any, **k: Any) -> Any:
        if any(c in mode for c in "wax+"):
            writes.append(file)
        return real(file, mode, *a, **k)

    sid, base, _ = live(ui)
    monkeypatch.setattr(builtins, "open", spy)
    ui.get(f"{base}?kind=plan")
    ui.get(f"{base}/shapes")
    ui.post(f"{base}/review", {"state": "skipped", "by": "Ann"})
    assert [w for w in writes if "assembly" in str(w)] == []
