"""The chat panel: a scripted model works on a fake board through the MCP tools, behind the same gates as
any MCP agent; the UI API never returns the API key."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Callable, Sequence
from typing import Any

from conftest import Env, MakeEnv
from mcp_fakes import BOARD

from copperlint.chat.manager import (
    ROLE_TOOLS,
    Budgets,
    ChatManager,
    ChatSettings,
    explain,
    fit_context,
    role_tools,
    tool_specs,
)
from copperlint.chat.providers import ChatReply, ToolCall
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import SessionSpec
from copperlint.mcp import schemas
from copperlint.placer_agent.providers import ProviderConfig

JsonDict = dict[str, Any]
Step = ChatReply | Callable[[], ChatReply]


def reply(text: str = "", *calls: tuple[str, JsonDict]) -> ChatReply:
    return ChatReply(
        text,
        "",
        [ToolCall(f"t{i}-{name}", name, args) for i, (name, args) in enumerate(calls)],
        10,
        5,
        {"url": "http://127.0.0.1:1/api/chat", "headers": ["Accept"], "body": {"n": 1}},
    )


class Scripted:
    name = "ollama"
    model = "scripted"
    endpoint = "http://127.0.0.1:11434"
    transport = "local"

    def __init__(self, steps: Sequence[Step]) -> None:
        self.steps = list(steps)
        self.seen: list[tuple[str, list[JsonDict], list[JsonDict]]] = []

    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply:
        self.seen.append((system, [dict(m) for m in messages], list(tools)))
        step = self.steps.pop(0) if self.steps else reply("done")
        return step() if callable(step) else step

    def list_models(self) -> list[str]:
        return ["a", "b"]


class Setup:
    def __init__(self, env: Env, steps: Sequence[Step]) -> None:
        self.env = env
        self.provider = Scripted(steps)
        self.configs: list[ProviderConfig] = []

        def factory(cfg: ProviderConfig, num_ctx: int, need: bool) -> Scripted:
            self.configs.append(cfg)
            return self.provider

        self.chats = ChatManager(env.daemon, provider_factory=factory, budgets=Budgets(rounds=6))
        env.server.chats = self.chats
        self.sid = env.daemon.open_session(SessionSpec("offline", board_path=BOARD))["session"]
        self.bodies: list[bytes] = []

    def api(self, method: str, path: str, body: JsonDict | None = None) -> tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.env.server.port, timeout=30)
        try:
            data = json.dumps(body or {}).encode() if method == "POST" else b""
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", f"127.0.0.1:{self.env.server.port}")
            conn.putheader("Authorization", f"Bearer {self.env.token}")
            if method == "POST":
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", str(len(data)))
            conn.endheaders(data or None)
            r = conn.getresponse()
            raw = r.read()
            self.bodies.append(raw)
            return r.status, json.loads(raw) if raw else {}
        finally:
            conn.close()

    def start(self, **settings: Any) -> str:
        doc = {"provider": "ollama", "model": "scripted", **settings}
        status, out = self.api("POST", f"/api/v1/sessions/{self.sid}/chats", doc)
        assert status == 200, out
        return out["chat"]

    def say(self, cid: str, text: str) -> list[JsonDict]:
        status, out = self.api("POST", f"/api/v1/chats/{cid}/messages", {"text": text})
        assert status == 202, out
        self.chats.wait(cid)
        status, view = self.api("GET", f"/api/v1/chats/{cid}")
        assert status == 200 and view["status"] == "idle", view
        return view["items"]


def tools_of(items: list[JsonDict]) -> list[tuple[str, JsonDict]]:
    return [(m["name"], json.loads(m["text"])) for m in items if m["role"] == "tool"]


def test_the_model_fixes_the_board_through_the_tools_and_cannot_raise_hard(make_env: MakeEnv) -> None:
    env = make_env()
    raise_hard = {"tool": "move_to", "args": {"ref": "C3", "x_mm": 50.0, "y_mm": 50.0}}
    fix = {"tool": "nudge", "args": {"ref": "C99", "dx_mm": 1.0, "dy_mm": 0.0}}
    s = Setup(
        env,
        [
            reply(
                "Looking.",
                ("get_lint_report", {"session": "s99", "top": 5}),
                ("apply_actions", {"actions": [raise_hard], "allow_hard_increase": True}),
            ),
            reply("", ("apply_actions", {"actions": [fix]})),
            reply("HARD is 0 now."),
        ],
    )
    cid = s.start(api_key="sk-never-echoed", role="placer")
    c99 = env.board.parts["C99"]["x"]
    items = s.say(cid, "fix the overlap")
    assert [m["role"] for m in items] == [
        "user",
        "assistant",
        "tool",
        "tool",
        "assistant",
        "tool",
        "assistant",
    ]
    (n1, report), (n2, refused), (n3, applied) = tools_of(items)
    assert n1 == "get_lint_report" and report["session"] == s.sid
    assert n2 == "apply_actions" and refused["error"]["code"] == "would_raise_hard"
    assert n3 == "apply_actions" and applied["applied"] is True
    assert env.board.parts["C99"]["x"] == c99 + 1.0 and env.board.parts["C3"]["x"] != 50.0
    assert items[-1]["text"] == "HARD is 0 now."
    # the model sees the placer's tools, never a session or allow_hard_increase argument
    system, _msgs, tools = s.provider.seen[0]
    assert f"Board session {s.sid}" in system and "copperlint placer" in system
    assert [t["name"] for t in tools] == role_tools("placer")
    assert {"apply_actions", "transaction", "overlays", "get_lint_report"} <= set(role_tools("placer"))
    assert not set(role_tools("placer")) & set(schemas.ALIASES)  # the placer may run every operation
    flat = json.dumps(tools)
    assert '"session"' not in flat and "allow_hard_increase" not in flat and "$ref" not in flat
    # the key reached the provider and never came back through the API
    assert s.configs[0].api_key == "sk-never-echoed" and "sk-never-echoed" not in repr(s.configs[0])
    status, sent = s.api("GET", f"/api/v1/chats/{cid}/sent")
    assert status == 200 and len(sent["requests"]) == 3
    s.api("GET", "/api/v1/chats")
    assert not any(b"sk-never-echoed" in b for b in s.bodies)
    # it is an MCP agent like any other: listed with its accounting
    status, mcp = s.api("GET", "/api/v1/mcp-sessions")
    row = next(r for r in mcp["mcp_sessions"] if r["mcp_session"] == f"chat-{cid}")
    assert row["calls_by_tool"] == {"apply_actions": 2, "get_lint_report": 1}


def test_paused_agents_stop_chat_writes_and_ask_has_no_write_tools(make_env: MakeEnv) -> None:
    env = make_env()
    nudge = {"actions": [{"tool": "nudge", "args": {"ref": "C99", "dx_mm": 1.0, "dy_mm": 0.0}}]}
    s = Setup(
        env, [reply("", ("apply_actions", nudge)), reply("paused"), reply("", ("apply_actions", nudge))]
    )
    before = json.dumps(env.board.parts, sort_keys=True)
    cid = s.start()
    env.board.pause_agents()
    (name, out), *_ = tools_of(s.say(cid, "move it"))
    assert name == "apply_actions" and out["error"]["code"] == "paused"
    ask = s.start(role="ask")
    (name, out), *_ = tools_of(s.say(ask, "move it anyway"))
    assert (
        out["error"]["code"] == "invalid_arguments" and "no tool 'apply_actions'" in out["error"]["message"]
    )
    assert json.dumps(env.board.parts, sort_keys=True) == before
    assert "apply_actions" not in {t["name"] for t in s.provider.seen[-1][2]}


def test_a_role_that_may_only_preview_cannot_apply_through_the_merged_tool(make_env: MakeEnv) -> None:
    """Roles allow operations, not tool names: ask may run apply_actions dry_run (a preview), under either
    name, but apply_actions without dry_run, and transaction, stay refused."""
    env = make_env()
    nudge = {"actions": [{"tool": "nudge", "args": {"ref": "C99", "dx_mm": 1.0, "dy_mm": 0.0}}]}
    s = Setup(
        env,
        [
            reply(
                "",
                ("preview_actions", nudge),
                ("apply_actions", {**nudge, "dry_run": True}),
                ("apply_actions", nudge),
                ("apply_actions", {**nudge, "dry_run": False}),
                ("transaction", {"op": "begin"}),
            ),
            reply("done"),
        ],
    )
    before = json.dumps(env.board.parts, sort_keys=True)
    ask = s.start(role="ask")
    (_, p1), (_, p2), (_, a3), (_, a4), (_, t5) = tools_of(s.say(ask, "what would moving it do?"))
    assert p1 == p2 and "score_after" in p1 and "applied" not in p1
    for out in (a3, a4):
        assert out["error"]["code"] == "invalid_arguments"
        assert "no tool 'apply_actions'" in out["error"]["message"]
    assert "no tool 'begin'" in t5["error"]["message"]
    assert json.dumps(env.board.parts, sort_keys=True) == before
    _status, mcp = s.api("GET", "/api/v1/mcp-sessions")
    row = next(r for r in mcp["mcp_sessions"] if r["mcp_session"] == f"chat-{ask}")
    assert row["calls_by_tool"] == {"preview_actions": 2}


def test_stop_answers_the_pending_calls_and_a_busy_chat_refuses_a_second_message(make_env: MakeEnv) -> None:
    env = make_env()
    gate = threading.Event()
    entered = threading.Event()

    def slow() -> ChatReply:
        entered.set()
        gate.wait(10)
        return reply("", ("get_board_summary", {}), ("get_lint_report", {}))

    s = Setup(env, [slow])
    cid = s.start()
    status, _ = s.api("POST", f"/api/v1/chats/{cid}/messages", {"text": "go"})
    assert status == 202 and entered.wait(10)
    status, out = s.api("POST", f"/api/v1/chats/{cid}/messages", {"text": "again"})
    assert status == 409 and out["error"]["code"] == "chat_busy"
    status, out = s.api("POST", f"/api/v1/chats/{cid}/stop")
    assert out["status"] == "stopping"
    gate.set()
    s.chats.wait(cid)
    items = s.chats.view(cid)["items"]
    assert [json.loads(m["text"])["error"]["code"] for m in items if m["role"] == "tool"] == ["stopped"] * 2
    assert items[-1] == {"role": "notice", "text": "Stopped.", "n": len(items) - 1}
    assert s.chats.view(cid)["status"] == "idle"


def test_ending_a_chat_commits_its_transaction_through_the_gate(make_env: MakeEnv) -> None:
    env = make_env()
    nudge = {"actions": [{"tool": "nudge", "args": {"ref": "C99", "dx_mm": 1.0, "dy_mm": 0.0}}]}
    s = Setup(
        env, [reply("", ("begin", {"label": "chat"})), reply("", ("apply_actions", nudge)), reply("ok")]
    )
    cid = s.start()
    s.say(cid, "start a group")
    assert env.board.txn is not None and env.board.txn["owner"] == f"agent:chat-{cid}"
    status, _ = s.api("DELETE", f"/api/v1/chats/{cid}")
    assert status == 200 and env.board.txn is None
    status, mcp = s.api("GET", "/api/v1/mcp-sessions")
    assert all(r["mcp_session"] != f"chat-{cid}" for r in mcp["mcp_sessions"])
    status, out = s.api("GET", f"/api/v1/chats/{cid}")
    assert status == 404


def test_settings_are_checked_and_models_are_listed(make_env: MakeEnv) -> None:
    s = Setup(make_env(), [])
    status, out = s.api("POST", "/api/v1/chat/models", {"provider": "ollama"})
    assert status == 200 and out["models"] == ["a", "b"]
    for bad in (
        {"provider": "gpt", "model": "m"},
        {"provider": "ollama"},
        {"provider": "ollama", "model": "m", "role": "boss"},
        {"provider": "ollama", "model": "m", "num_ctx": 10},
        {"provider": "ollama", "model": "m", "api_key_env": "A B"},
    ):
        status, out = s.api("POST", f"/api/v1/sessions/{s.sid}/chats", bad)
        assert status == 400 and out["error"]["code"] == "invalid_arguments", bad
    status, out = s.api("POST", "/api/v1/sessions/s9/chats", {"provider": "ollama", "model": "m"})
    assert status == 404


def test_old_tool_results_are_dropped_first_when_the_context_is_full() -> None:
    big = "x" * 4000
    msgs: list[JsonDict] = [{"role": "user", "text": "hi"}]
    for i in range(6):
        msgs.append({"role": "assistant", "text": "", "calls": [{"id": f"{i}", "name": "n", "args": {}}]})
        msgs.append({"role": "tool", "id": f"{i}", "name": "n", "text": big})
    msgs.append({"role": "notice", "text": "never sent"})
    out = fit_context(msgs, 2500)
    assert all(m["role"] != "notice" for m in out)
    assert out[2]["text"].startswith('{"dropped"') and out[-1]["text"] == big
    assert msgs[2]["text"] == big  # the stored conversation is untouched
    assert fit_context(msgs, 10**6)[2]["text"] == big


def test_every_role_offers_only_known_tools() -> None:
    """A role is offered a merged tool only when it may run every operation of it; otherwise the old name
    of each operation it may run. Either way the offered tools cover exactly the role's operations."""
    for role, ops in ROLE_TOOLS.items():
        specs = tool_specs(role)
        names = [t["name"] for t in specs]
        assert names and names == role_tools(role), role
        covered = {op for n in names for op in schemas.OPS_OF.get(n, (n,))}
        assert covered == set(ops), role
        for t in specs:
            assert "$ref" not in json.dumps(t) and "session" not in t["parameters"]["properties"], t["name"]
    # ask and planner may preview but not apply: they see preview_actions (its own text), no apply_actions
    for role in ("ask", "planner"):
        names = role_tools(role)
        assert "preview_actions" in names and "apply_actions" not in names, role
        spec = next(t for t in tool_specs(role) if t["name"] == "preview_actions")
        assert spec["description"].startswith("Dry run") and set(spec["parameters"]["properties"]) == {
            "actions",
            "expected_state_hash",
            "auto_legalise",
        }


def test_the_chat_says_how_board_data_travels_and_plain_http_is_opt_in(make_env: MakeEnv) -> None:
    s = Setup(make_env(), [])
    s.provider.transport = "tailnet"
    view = s.chats.view(s.start(endpoint="http://100.101.102.103:11434"))
    assert view["transport"] == "tailnet" and not view["local"]
    assert "Tailscale" in view["items"][0]["text"] and view["items"][0]["role"] == "notice"
    status, out = s.api(
        "POST", f"/api/v1/sessions/{s.sid}/chats", {"provider": "ollama", "model": "m", "allow_http": "yes"}
    )
    assert status == 400 and "allow_http" in out["error"]["message"]
    s.start(endpoint="http://192.168.1.20:11434", allow_http=True)
    assert s.configs[-1].allow_http is True and s.configs[0].allow_http is False
    # the real providers: a LAN address over http needs the opt-in, a tailnet address does not
    real = ChatManager(s.env.daemon)
    for doc, ok in (
        ({"endpoint": "http://192.168.1.20:11434"}, False),
        ({"endpoint": "http://192.168.1.20:11434", "allow_http": True}, True),
        ({"endpoint": "http://100.101.102.103:11434"}, True),
    ):
        settings = ChatSettings.parse({"provider": "ollama", "model": "m", **doc})
        if ok:
            assert real.create(s.sid, settings)["transport"] in ("tailnet", "http")
        else:
            try:
                real.create(s.sid, settings)
            except ServiceError as exc:
                assert exc.code == "provider_error" and "Tailscale" in exc.message
            else:
                raise AssertionError("plain http to a LAN host was accepted without the opt-in")


def test_an_unreachable_remote_ollama_names_the_usual_cause() -> None:
    p = Scripted([])
    p.transport = "tailnet"
    assert "OLLAMA_HOST=0.0.0.0" in explain(p, "http://100.1.2.3:11434/api/tags: <urlopen error timed out>")
    assert explain(p, "HTTP 404: model not found") == "HTTP 404: model not found"
    p.transport = "local"
    assert "OLLAMA_HOST" not in explain(p, "connection refused")


def test_confirm_send_asks_first_and_cancel_sends_nothing(make_env: MakeEnv) -> None:
    env = make_env()
    env.daemon.config.chat_confirm_send = True
    s = Setup(env, [reply("hello")])
    cid = s.start()
    path = f"/api/v1/chats/{cid}/messages"
    # this client holds the daemon token, so its "confirm" is ignored: only the window's person confirms
    for body in ({"text": "hi"}, {"text": "hi", "confirm": True}):
        status, out = s.api("POST", path, body)
        assert status == 200 and out["confirm_required"], out
        assert out["endpoint"] == s.provider.endpoint and out["body"]["messages"][-1]["text"] == "hi"
    assert s.provider.seen == []
    s.chats.send(cid, "hi", confirm=True)
    s.chats.wait(cid)
    assert len(s.provider.seen) == 1
    s.say(cid, "again")  # same board session and endpoint: not asked again
    assert len(s.provider.seen) == 2
