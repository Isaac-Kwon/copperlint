"""The window's plan editor arguments on the two assembly routes."""

from __future__ import annotations

import pytest

from .asm_fake import create_asm_fake
from .conftest import MakeServer
from .test_asm_routes import live
from .test_ui_actions import Ui


@pytest.fixture
def ui(make_server: MakeServer) -> Ui:
    return Ui(make_server(factory=create_asm_fake))


def test_the_tree_is_read_with_full_ids(ui: Ui) -> None:
    _, base, sess = live(ui)
    ui.get(f"{base}?kind=tree")
    assert ("get", ("tree", None, None, "human:ui")) in sess.asm_calls


def test_editor_arguments_reach_the_session(ui: Ui) -> None:
    _, base, sess = live(ui)
    body = {
        "start": "sheets", "fill": False, "override_person": True, "auto_seed": True, "check": True,
        "view": "tree", "dry_run": True,
    }  # fmt: skip
    ui.post(f"{base}/plan", body)
    assert sess.asm_calls[-1] == ("plan", (body, "human:ui"))


@pytest.mark.parametrize(
    "body",
    [
        {"start": "planner"},
        {"start": "empty", "fill": True},
        {"start": "sheets", "fill": "all"},
        {"start": "empty", "view": "rows"},
        {"start": "empty", "check": "yes"},
        {"start": "empty", "override_person": 1},
        {"start": "empty", "auto_seed": "no"},
    ],
)
def test_bad_editor_arguments(ui: Ui, body: dict[str, object]) -> None:
    _, base, _ = live(ui)
    assert ui.post(f"{base}/plan", body).status == 400
