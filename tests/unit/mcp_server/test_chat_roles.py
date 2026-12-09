"""The assembler and planner roles of the chat manager, with a scripted provider and a fake tool caller
(no network, no board changes)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from conftest import MakeEnv
from test_chat_panel import Setup, reply

from copperlint.chat.manager import ROLE_TOOLS, ROLES, Budgets, ChatManager, ChatSettings, role_tools
from copperlint.daemon.errors import ServiceError
from copperlint.mcp import schemas
from copperlint.mcp.tools import McpSession, ToolEnv, call_tool

JsonDict = dict[str, Any]


def card(n: int, plan_hash: str = "ph1") -> JsonDict:
    return {
        "kind": "card",
        "step_id": f"st:cl-{n}:1",
        "n": n,
        "of": 3,
        "phase": "stage",
        "status": "ready",
        "plan_hash": plan_hash,
        "cluster": {
            "id": f"cl-{n}",
            "label": "U4 ADS8688",
            "kind": "converter",
            "parts": 2,
            "members": [["U4", "ADS8688", "TSSOP-38"], ["C41", "100nF", "0402"]],
            "ext_nets": ["REFIO"],
        },
        "local": {"hard": 0, "soft": 0.4, "by_rule": {}},
        "answers": ["accept", "retry", "split", "skip"],
        "default": "accept",
        "attempt": 1,
        "needs_person": False,
    }


class FakeAssembly:
    def __init__(self, n_cards: int = 3) -> None:
        self.n = n_cards
        self.i = 0
        self.calls: list[tuple[str, JsonDict]] = []
        self.plan_hash = "ph1"
        self.propose_error: JsonDict | None = None

    def __call__(self, env: ToolEnv, ms: McpSession, name: str, args: JsonDict) -> tuple[JsonDict, bool]:
        if name == "get_assembly":
            self.calls.append((name, dict(args)))
            kind = args.get("kind", "card")
            if kind == "summary":
                return {
                    "counts": {"todo": 3, "staged": 0, "placed": 0, "skipped": 0},
                    "loose": 0,
                    "review": {"state": "none", "by": None, "at": None},
                }, False
            if kind == "plan":
                return {"kind": "plan", "plan_hash": self.plan_hash, "clusters": [], "page": {}}, False
            if self.i >= self.n:
                return {"kind": "card", "status": "done", "plan_hash": self.plan_hash}, False
            return card(self.i + 1, self.plan_hash), False
        if name == "assembly_step":
            self.calls.append((name, dict(args)))
            self.i += 1
            return {"kind": "step", "answer": args["answer"], "result": "committed"}, False
        if name == "propose_assembly":
            self.calls.append((name, dict(args)))
            if self.propose_error:
                return self.propose_error, True
            return {"plan_hash_after": "ph2", "written": True}, False
        if name == "select_in_kicad":
            self.calls.append((name, dict(args)))
            return {"ok": True}, False
        return call_tool(env, ms, name, args)


def setup(env: Any, steps: list[Any], fake: FakeAssembly, **budgets: Any) -> Setup:
    s = Setup(env, steps)
    s.chats = ChatManager(
        env.daemon,
        provider_factory=lambda cfg, n, need: s.provider,
        budgets=Budgets(**{"rounds": 6, **budgets}),
        tool_caller=fake,
    )
    env.server.chats = s.chats
    return s


def test_every_role_tool_exists_and_the_assembler_is_a_role() -> None:
    assert "assembler" in ROLES
    for role, ops in ROLE_TOOLS.items():
        assert set(ops) <= set(schemas.OP_NAMES), role
        assert set(role_tools(role)) <= set(schemas.TOOL_NAMES) | set(schemas.ALIASES), role
    assert {"get_assembly", "propose_assembly"} <= set(ROLE_TOOLS["planner"])


def test_the_new_settings_are_checked() -> None:
    base: JsonDict = {"provider": "ollama", "model": "m", "role": "assembler"}
    s = ChatSettings.parse({**base, "show_default": False, "answer_mode": "choice", "max_steps": 40})
    assert (s.show_default, s.answer_mode, s.max_steps) == (False, "choice", 40)
    for bad in (
        {"answer_mode": "x"},
        {"answer_mode": "tools"},
        {"max_steps": 0},
        {"max_steps": 1001},
        {"show_default": "no"},
        {"num_ctx": 2048},
    ):
        with pytest.raises(ServiceError) as exc:
            ChatSettings.parse({**base, **bad})
        assert exc.value.code == "invalid_arguments"


def test_an_assembler_chat_runs_the_steps_with_fresh_contexts_and_discloses_each_request(
    make_env: MakeEnv,
) -> None:
    fake = FakeAssembly()
    s = setup(make_env(), [reply('{"choose": [0]}'), reply("nonsense"), reply("[3]"), reply("[0]")], fake)
    cid = s.start(role="assembler", api_key="sk-never-echoed", num_ctx=8192)
    items = s.say(cid, "assemble it")
    assert [m["kind"] for m in items if m["role"] == "notice" and m.get("kind")][:1] == ["egress"]
    steps = [m for m in items if m["role"] == "step"]
    assert [m["by"] for m in steps] == ["model", "model", "model"]
    assert [m["choice"] for m in steps] == [0, 3, 0]
    assert steps[1]["invalid"] == 1
    # one system and one user message per request (a re-ask has the reply and the note too), no tool list
    assert [len(m) for _, m, _ in s.provider.seen] == [1, 1, 3, 1]
    assert all(t == [] for _, _, t in s.provider.seen)
    _, view = s.api("GET", f"/api/v1/chats/{cid}")
    assert view["run"]["state"] == "done" and view["run"]["by_model"] == 3 and view["run"]["invalid"] == 1
    assert view["settings"]["show_default"] is True and view["tools"] == role_tools("assembler")
    _, sent = s.api("GET", f"/api/v1/chats/{cid}/sent")
    assert len(sent["requests"]) == 4
    assert all(r["step_id"].startswith("st:cl-") and r["bytes"] > 0 for r in sent["requests"])
    assert sent["egress"]["requests"] == 4 and sent["egress"]["bytes"] == sum(
        r["bytes"] for r in sent["requests"]
    )
    assert all(b"sk-never-echoed" not in b for b in s.bodies)
    assert [a["answer"] for n, a in fake.calls if n == "assembly_step"] == ["accept", "skip", "accept"]
    assert all(a["source"] == "model" for n, a in fake.calls if n == "assembly_step")


def test_the_person_hands_the_run_to_the_policy_and_back_and_continues(make_env: MakeEnv) -> None:
    fake = FakeAssembly(4)
    s = setup(make_env(), [reply("[0]"), reply("[0]")], fake)
    cid = s.start(role="assembler")
    s.say(cid, "2 steps")
    _, view = s.api("GET", f"/api/v1/chats/{cid}")
    assert view["run"]["state"] == "paused" and view["run"]["steps"] == 2 and view["run"]["max_steps"] == 2
    s.chats.run_action(cid, "decide_rest")
    s.chats.wait(cid)
    _, view = s.api("GET", f"/api/v1/chats/{cid}")
    assert view["run"]["state"] == "paused"  # max_steps of the message still applies
    assert view["run"]["policy_mode"] is True and view["run"]["by_policy"] == 2
    s.chats.run_action(cid, "model")
    assert s.chats.get(cid).run.policy_mode is False  # type: ignore[union-attr]
    with pytest.raises(ServiceError):
        s.chats.run_action(cid, "bogus")


def test_run_actions_need_an_assembler_chat(make_env: MakeEnv) -> None:
    s = setup(make_env(), [], FakeAssembly())
    cid = s.start(role="placer")
    with pytest.raises(ServiceError) as exc:
        s.chats.run_action(cid, "resume")
    assert exc.value.code == "invalid_arguments"


def test_the_planner_gets_the_assembly_tools_a_review_rule_and_the_plan_hash(make_env: MakeEnv) -> None:
    fake = FakeAssembly()
    s = setup(
        make_env(),
        [
            reply("", ("get_assembly", {"kind": "summary"})),
            reply("", ("get_assembly", {"kind": "plan"})),
            reply("", ("propose_assembly", {"ops": [{"op": "review", "state": "skipped"}]})),
            reply("done"),
        ],
        fake,
    )
    cid = s.start(role="planner", num_ctx=8192)
    s.say(cid, "plan it")
    system, _, tools = s.provider.seen[0]
    assert {"get_assembly", "propose_assembly"} <= {t["name"] for t in tools}
    assert "Never set the assembly review to skipped" in system
    prop = [a for n, a in fake.calls if n == "propose_assembly"][0]
    assert prop["expected_plan_hash"] == "ph1"
    notices = [m["text"] for m in s.chats.view(cid)["items"] if m.get("kind") == "warning"]
    assert any("long context" in t for t in notices)


def test_a_report_page_neither_carries_nor_moves_the_plan_hash(make_env: MakeEnv) -> None:
    fake = FakeAssembly()  # (the fake answers every propose with a written plan_hash_after ph2)
    s = setup(
        make_env(),
        [
            reply("", ("get_assembly", {"kind": "plan"})),
            reply("", ("propose_assembly", {"cursor": "c1"})),
            reply("", ("propose_assembly", {"ops": [{"op": "review", "state": "skipped"}]})),
            reply("done"),
        ],
        fake,
    )
    cid = s.start(role="planner")
    s.say(cid, "read on")
    page, edit = [a for n, a in fake.calls if n == "propose_assembly"]
    assert "expected_plan_hash" not in page and edit["expected_plan_hash"] == "ph1"


def test_a_stale_plan_reaches_the_planner_as_a_tool_error(make_env: MakeEnv) -> None:
    fake = FakeAssembly()
    fake.propose_error = {"error": {"code": "stale_plan", "message": "the plan changed", "retryable": False}}
    s = setup(
        make_env(),
        [
            reply("", ("get_assembly", {"kind": "plan"})),
            reply("", ("propose_assembly", {"ops": [{"op": "reset", "cluster": "cl-1"}]})),
            reply("ok"),
        ],
        fake,
    )
    cid = s.start(role="planner")
    items = s.say(cid, "edit")
    tool = [m for m in items if m["role"] == "tool" and m["name"] == "propose_assembly"][0]
    assert tool["error"] is True and json.loads(tool["text"])["error"]["code"] == "stale_plan"
