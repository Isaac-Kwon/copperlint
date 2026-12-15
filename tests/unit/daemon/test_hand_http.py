"""The hand routes of the window API: every write is a window action (the bearer token is refused), reads
accept both, and ``let_ai`` is a window answer."""

from __future__ import annotations

import pytest

from .asm_fake import AsmFakeSession, create_asm_fake
from .conftest import MakeServer
from .test_asm_routes import live
from .test_ui_actions import Ui

ROUTES = {
    "hand/preview": {"cluster": "cl-2", "actions": [], "expected_state_hash": "h"},
    "hand/apply": {"cluster": "cl-2", "actions": [], "expected_state_hash": "h"},
    "hand/done": {"cluster": "cl-2"},
    "hand/state": {"cluster": "cl-2", "to": "open"},
    "hand/suggest": {"cluster": "cl-2", "mode": "arrange", "seed": 3},
}


@pytest.fixture
def ui(make_server: MakeServer) -> Ui:
    return Ui(make_server(factory=create_asm_fake))


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_hand_posts_are_window_only(ui: Ui, route: str) -> None:
    _sid, base, sess = live(ui)
    path = base.replace("/assembly", "/" + route)
    assert ui.run.request("POST", path, body=ROUTES[route]).status in (401, 403)  # api token
    assert ui.send("POST", path, ROUTES[route], csrf=None).status in (401, 403)  # cookie without csrf
    r = ui.post(path, ROUTES[route])
    assert r.status == 200, r.json()
    assert isinstance(sess, AsmFakeSession)
    tool, args = [c for c in sess.asm_calls if c[0].startswith("hand")][-1]
    assert tool == "hand_" + route.split("/")[1] and "human:ui" in repr(args)


def test_hand_read_takes_the_api_token(ui: Ui) -> None:
    _sid, base, _sess = live(ui)
    assert ui.run.request("GET", f"{base}?kind=hand").json()["kind"] == "hand"
    assert ui.get(f"{base}?kind=hand&cluster=cl-2").status == 200


def test_suggest_is_a_job_and_its_kind_cancels(ui: Ui) -> None:
    sid, base, _sess = live(ui)
    path = base.replace("/assembly", "/hand/suggest")
    assert ui.post(path, ROUTES["hand/suggest"]).json() == {"job": "job-9"}
    bad = ui.post(path, {"cluster": "cl-2", "seed": True})
    assert bad.status == 400 and bad.json()["error"]["code"] == "invalid_arguments"


def test_let_ai_is_a_window_answer_for_hand_cards_only(ui: Ui) -> None:
    _sid, base, sess = live(ui)
    body = {"answer": "let_ai", "step_id": "ha:cl-2", "expected_card": "card:0"}
    assert ui.run.request("POST", f"{base}/step", body=body).status == 403
    r = ui.post(f"{base}/step", body)
    assert r.status == 200
    call = [c for c in sess.asm_calls if c[0] == "hand_state"][-1][1]
    assert call[0]["cluster"] == "cl-2" and call[0]["to"] == "ai" and call[1] == "human:ui"
    other = ui.post(f"{base}/step", {**body, "step_id": "st:cl-2"})
    assert other.status == 409 and other.json()["error"]["code"] == "hand_scope"


@pytest.mark.parametrize("bad", [7, "", "x" * 101, ["h"]])
def test_hand_preview_validates_the_state_hash(ui: Ui, bad: object) -> None:
    _sid, base, _sess = live(ui)
    path = base.replace("/assembly", "/hand/preview")
    r = ui.post(path, {**ROUTES["hand/preview"], "expected_state_hash": bad})
    assert r.status == 400 and r.json()["error"]["code"] == "invalid_arguments"
