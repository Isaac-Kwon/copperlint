"""The window's chat routes for an assembler run: the run buttons, the step log download and the per-step
request list. The run buttons are a person's decisions: the API bearer must not reach them."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from copperlint.chat.manager import ROLES, ChatManager
from copperlint.chat.providers import ChatReply

from .asm_fake import AsmFakeSession, create_asm_fake
from .conftest import MakeServer
from .test_ui_actions import Ui


class Idle:
    name = "ollama"
    model = "scripted"
    endpoint = "http://127.0.0.1:11434"
    transport = "local"

    def chat(
        self,
        system: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        max_tokens: int,
    ) -> ChatReply:
        return ChatReply("[0]", "", [], 1, 1, {"url": "http://127.0.0.1:1/", "headers": [], "body": {}})

    def list_models(self) -> list[str]:
        return []


@pytest.fixture
def ui(make_server: MakeServer) -> Ui:
    u = Ui(make_server(factory=create_asm_fake))
    u.run.server.chats = ChatManager(u.run.daemon, provider_factory=lambda cfg, num_ctx, need: Idle())  # type: ignore[arg-type,return-value]
    return u


def chat(ui: Ui, role: str = "assembler") -> tuple[str, str]:
    sid = ui.post("/api/v1/sessions", {"mode": "live", "kicad_socket": "ipc://fake"}).json()["session"]
    sess = ui.run.daemon.get_session(sid)
    assert isinstance(sess, AsmFakeSession)
    sess.make_plan()
    r = ui.post(f"/api/v1/sessions/{sid}/chats", {"provider": "ollama", "model": "m", "role": role})
    assert r.status == 200, r.body
    return sid, r.json()["chat"]


def test_presets_list_the_roles_of_the_manager(ui: Ui) -> None:
    doc = ui.get("/api/v1/chat/presets").json()
    assert doc["roles"] == list(ROLES) and "assembler" in doc["roles"] and doc["presets"]


def test_run_buttons_are_the_windows_and_checked(ui: Ui) -> None:
    _, cid = chat(ui)
    url = f"/api/v1/chats/{cid}/run"
    assert ui.run.request("POST", url, body={"action": "policy"}).status == 403  # the bearer
    assert ui.send("POST", url, {"action": "policy"}, csrf=None).status in (401, 403)
    for bad in ({}, {"action": "dance"}, {"action": 3}, {"action": ["policy"]}):
        r = ui.post(url, bad)
        assert r.status == 400 and r.json()["error"]["code"] == "invalid_arguments", bad
    r = ui.post(url, {"action": "policy"})
    assert r.status == 200 and r.json()["run"]["policy_mode"] is True
    assert ui.post(url, {"action": "model"}).json()["run"]["policy_mode"] is False
    assert ui.post("/api/v1/chats/c999/run", {"action": "policy"}).status == 404


def test_run_buttons_need_an_assembler_chat(ui: Ui) -> None:
    _, cid = chat(ui, "placer")
    r = ui.post(f"/api/v1/chats/{cid}/run", {"action": "policy"})
    assert r.status == 400 and r.json()["error"]["code"] == "invalid_arguments"
    assert ui.get(f"/api/v1/chats/{cid}/steps.jsonl").status == 400


def test_the_step_log_is_a_window_download(ui: Ui) -> None:
    _, cid = chat(ui)
    run = ui.run.server.chats.get(cid).run
    assert run is not None
    run.step_log.append({"kind": "step", "step_id": "stage:cl-2:1", "by": "model"})
    url = f"/api/v1/chats/{cid}/steps.jsonl"
    assert ui.run.request("GET", url).status == 403  # the bearer
    r = ui.get(url)
    lines = r.body.decode("utf-8").splitlines()
    assert r.status == 200 and len(lines) == 2  # the header line, then the step
    assert json.loads(lines[0])["schema"] == "copperlint/assembly-steps@0"
    assert lines[1] == '{"by": "model", "kind": "step", "step_id": "stage:cl-2:1"}'
    assert "ndjson" in r.headers.get("Content-Type", "")
    assert "attachment" in r.headers.get("Content-Disposition", "")


def test_sent_passes_the_step_filter_on(ui: Ui, monkeypatch: pytest.MonkeyPatch) -> None:
    _, cid = chat(ui)
    seen: list[tuple[str, str | None]] = []
    chats = ui.run.server.chats
    real = chats.sent
    monkeypatch.setattr(chats, "sent", lambda c, step=None: (seen.append((c, step)), real(c, step))[1])
    assert ui.get(f"/api/v1/chats/{cid}/sent").status == 200
    assert ui.get(f"/api/v1/chats/{cid}/sent?step=stage:cl-2:1").status == 200
    assert ui.get(f"/api/v1/chats/{cid}/sent?step={'x' * 201}").status == 400
    assert seen == [(cid, None), (cid, "stage:cl-2:1")]
