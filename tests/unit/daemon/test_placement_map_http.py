"""The colour map route: a hand draft needs a window login; the bearer token may map the board as it is."""

from __future__ import annotations

import pytest

from .asm_fake import create_asm_fake
from .conftest import MakeServer
from .test_asm_routes import live
from .test_ui_actions import Ui


@pytest.fixture
def ui(make_server: MakeServer) -> Ui:
    return Ui(make_server(factory=create_asm_fake))


@pytest.mark.parametrize(
    "body", [{"ref": "R1", "cluster": "cl-2", "actions": []}, {"ref": "R1", "cluster": "cl-2"}]
)
def test_a_draft_from_the_bearer_token_is_refused(ui: Ui, body: dict[str, object]) -> None:
    _sid, base, _sess = live(ui)
    path = base.replace("/assembly", "/placement-map")
    r = ui.run.request("POST", path, body=body)
    assert r.status == 403 and r.json()["error"]["code"] == "person_only"
