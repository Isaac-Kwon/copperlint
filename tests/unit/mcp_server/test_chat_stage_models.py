"""A model per flow stage in the chat (window setting ``chat.stage_models``): the setting is checked and
saved, a chat switches model as the board's stage moves and says where board data now goes, role chats keep
to their own stages, and the chat's typed key goes only to the same service at the same endpoint."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from conftest import MakeEnv
from test_chat_panel import Setup, Step, reply

from copperlint.chat.decisions import Decision, DecisionsChat
from copperlint.chat.manager import (
    ROLE_HOME,
    ROLE_STAGES,
    ChatSettings,
    parse_stage_models,
    stage_of,
    stage_settings,
)
from copperlint.chat.providers import ChatReply
from copperlint.daemon import settings
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.runtime import Config
from copperlint.flow.model import STAGES
from copperlint.placer_agent.providers import ProviderConfig, ProviderError

JsonDict = dict[str, Any]


class Model:
    """One scripted model; every model of a test answers from one shared list of steps."""

    name = "ollama"

    def __init__(self, cfg: ProviderConfig, steps: list[Step], log: list[str]) -> None:
        self.model = cfg.model or "?"
        self.endpoint = cfg.endpoint or "http://127.0.0.1:11434"
        self.transport = "tailnet" if "100.64" in self.endpoint else "local"
        self.cfg = cfg
        self.steps = steps
        self.log = log

    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply:
        self.log.append(self.model)
        step = self.steps.pop(0) if self.steps else reply("done")
        return step() if callable(step) else step

    def list_models(self) -> list[str]:
        return [self.model]


def staged(
    make_env: MakeEnv, steps: Sequence[Step], table: JsonDict
) -> tuple[Setup, list[str], list[ProviderConfig]]:
    env = make_env(Config(chat_stage_models=parse_stage_models(table)))
    s = Setup(env, [])
    shared = list(steps)
    log: list[str] = []
    configs: list[ProviderConfig] = []

    def factory(cfg: ProviderConfig, num_ctx: int, need: bool) -> Model:
        if (cfg.endpoint or "").startswith("http://bad"):
            raise ProviderError("the endpoint is refused")
        configs.append(cfg)
        return Model(cfg, shared, log)

    s.chats._factory = factory  # pyright: ignore[reportPrivateUsage]
    return s, log, configs


TAILNET = "http://100.64.0.7:11434"


def test_the_setting_is_checked_and_normalised() -> None:
    out = parse_stage_models(
        {
            "assemble": {"provider": "ollama", "endpoint": TAILNET + " ", "model": "asm-3b", "num_ctx": 8192},
            "plan": {"provider": "anthropic", "model": "claude-x", "api_key_env": "ANTHROPIC_API_KEY"},
            "place": None,
            "refine": {},
        }
    )
    assert list(out) == ["plan", "assemble"]  # flow order; empty entries dropped
    assert out["assemble"] == {"provider": "ollama", "endpoint": TAILNET, "model": "asm-3b", "num_ctx": 8192}
    assert out["plan"] == {"provider": "anthropic", "model": "claude-x", "api_key_env": "ANTHROPIC_API_KEY"}


@pytest.mark.parametrize(
    ("table", "said"),
    [
        ([], "must be an object"),
        ({"layout": {"provider": "ollama", "model": "m"}}, "unknown flow stage 'layout'"),
        ({"plan": "qwen"}, "chat.stage_models.plan must be an object"),
        ({"plan": {"provider": "ollama", "model": "m", "api_key": "sk-1"}}, "an API key is never saved"),
        ({"plan": {"provider": "ollama", "model": "m", "role": "placer"}}, "unknown fields role"),
        ({"plan": {"provider": "nope", "model": "m"}}, "chat.stage_models.plan: provider must be one of"),
        ({"plan": {"provider": "ollama"}}, "chat.stage_models.plan: model is required"),
        ({"assemble": {"provider": "ollama", "model": "m", "num_ctx": 2048}}, "at least 4096"),
    ],
)
def test_a_bad_setting_is_refused(table: Any, said: str) -> None:
    with pytest.raises(ServiceError, match=said):
        parse_stage_models(table)


def test_which_stage_a_chat_uses() -> None:
    for stage in STAGES:  # flow and ask follow the board
        assert stage_of("flow", stage) == stage
        assert stage_of("ask", stage) == stage
    assert stage_of("flow", None) is None  # placed and checked: the chat's own model
    assert stage_of("planner", "datasheets") == "datasheets"
    assert stage_of("planner", "assemble") == "plan"  # the assembly plan is not the assemble model's
    assert stage_of("placer", "refine") == "refine"
    assert stage_of("placer", "plan") == "place"
    assert stage_of("assembler", "place") == "assemble"
    assert sorted(s for v in ROLE_STAGES.values() for s in v) == sorted(STAGES)  # every stage has one role
    assert all(ROLE_HOME[r] in ROLE_STAGES[r] for r in ROLE_HOME)


def test_the_typed_key_goes_only_to_the_same_service_and_endpoint() -> None:
    base = ChatSettings.parse(
        {"provider": "anthropic", "model": "claude-x", "api_key": "sk-typed", "role": "planner"}
    )
    same = stage_settings(
        base, {"provider": "anthropic", "model": "claude-y", "api_key_env": "ANTHROPIC_API_KEY"}
    )
    assert same.api_key == "sk-typed" and same.model == "claude-y" and same.role == "planner"
    other = stage_settings(base, {"provider": "openai", "model": "gpt", "endpoint": "https://example.org/v1"})
    assert other.api_key == "" and other.api_key_env is None
    moved = stage_settings(base, {"provider": "anthropic", "model": "c", "endpoint": "https://proxy.example"})
    assert moved.api_key == ""  # same service, another endpoint: never the typed key


def test_the_window_setting_is_saved_and_read_back(make_env: MakeEnv) -> None:
    env = make_env()
    d = env.daemon
    view = settings.update(
        d.paths,
        d.config,
        {"chat.stage_models": {"assemble": {"provider": "ollama", "model": "a", "endpoint": TAILNET}}},
    )
    row = next(r for r in view["settings"] if r["key"] == "chat.stage_models")
    assert row["kind"] == "table" and row["saved"] is True
    assert row["value"] == {"assemble": {"provider": "ollama", "model": "a", "endpoint": TAILNET}}
    assert d.config.chat_stage_models == row["value"]
    with pytest.raises(ServiceError, match="unknown flow stage"):  # all or nothing
        settings.update(d.paths, d.config, {"chat.stage_tools": False, "chat.stage_models": {"x": {}}})
    assert d.config.chat_stage_tools is True
    fresh = Config()
    settings.apply_saved(d.paths, fresh)
    assert fresh.chat_stage_models == row["value"] and not fresh.warnings


def test_a_flow_chat_switches_model_with_the_stage_and_says_where_data_goes(make_env: MakeEnv) -> None:
    s, log, _ = staged(
        make_env,
        [reply("a"), reply("b"), reply("c")],
        {"place": {"provider": "ollama", "endpoint": TAILNET, "model": "small-3b", "num_ctx": 8192}},
    )
    env = s.env
    assert env.board.flow()["current"] != "place"
    cid = s.start(role="flow", model="own-model")
    assert s.chats.view(cid)["model"] == "own-model" and s.chats.view(cid)["model_stage"] is None
    s.say(cid, "where are we")
    real = env.board.flow
    env.board.flow = lambda: {**real(), "current": "place"}  # type: ignore[method-assign]
    items = s.say(cid, "place it")
    assert log == ["own-model", "small-3b"]
    said = [m["text"] for m in items if m["role"] == "notice" and "now uses" in m.get("text", "")]
    assert said == [
        f"The stage place: this chat now uses small-3b at {TAILNET} over your Tailscale network "
        "(encrypted by Tailscale)."
    ]
    view = s.chats.view(cid)
    assert (view["model"], view["model_stage"], view["num_ctx"]) == ("small-3b", "place", 8192)
    rows = s.chats.sent(cid)["requests"]
    assert [(r["model"], r["stage"], r["endpoint"]) for r in rows] == [
        ("own-model", None, "http://127.0.0.1:11434"),
        ("small-3b", "place", TAILNET),
    ]
    env.board.flow = lambda: {**real(), "current": "refine"}  # type: ignore[method-assign]
    items = s.say(cid, "and now")
    assert log[-1] == "own-model"
    assert any(
        "now uses its own model own-model" in m.get("text", "") for m in items if m["role"] == "notice"
    )


def test_a_planner_chat_keeps_the_plan_model_during_assembly(make_env: MakeEnv) -> None:
    s, log, _ = staged(
        make_env,
        [reply("ok")],
        {
            "plan": {"provider": "ollama", "model": "big-plan"},
            "assemble": {"provider": "ollama", "endpoint": TAILNET, "model": "small-asm", "num_ctx": 8192},
        },
    )
    real = s.env.board.flow
    s.env.board.flow = lambda: {**real(), "current": "assemble"}  # type: ignore[method-assign]
    cid = s.start(role="planner", model="own")
    s.say(cid, "write the assembly plan")
    assert log == ["big-plan"]
    assert s.chats.view(cid)["model_stage"] == "plan"


def test_an_assembler_chat_starts_on_the_assemble_model(make_env: MakeEnv) -> None:
    s, _log, configs = staged(
        make_env,
        [],
        {"assemble": {"provider": "ollama", "endpoint": TAILNET, "model": "small-asm", "num_ctx": 8192}},
    )
    cid = s.start(role="assembler", model="own", num_ctx=8192)
    view = s.chats.view(cid)
    assert (view["model"], view["model_stage"]) == ("small-asm", "assemble")
    assert [c.model for c in configs] == ["own", "small-asm"]
    notes = [m["text"] for m in view["items"] if m["role"] == "notice"]
    assert any(f"sent to {TAILNET}" in n and "the model of the stage assemble" in n for n in notes)


def test_a_chat_may_keep_its_own_model(make_env: MakeEnv) -> None:
    s, log, _ = staged(
        make_env, [reply("ok")], {stage: {"provider": "ollama", "model": "staged"} for stage in STAGES}
    )
    cid = s.start(role="flow", model="own", stage_models=False)
    s.say(cid, "hello")
    assert log == ["own"] and s.chats.view(cid)["stage_models"] is False


def test_a_stage_model_that_cannot_be_used_is_named(make_env: MakeEnv) -> None:
    s, _log, _ = staged(
        make_env, [], {"assemble": {"provider": "ollama", "endpoint": "http://bad:1", "model": "m"}}
    )
    status, out = s.api(
        "POST", f"/api/v1/sessions/{s.sid}/chats", {"provider": "ollama", "model": "own", "role": "assembler"}
    )
    assert status != 200
    assert "the model of the stage assemble: the endpoint is refused" in out["error"]["message"]


def test_the_presets_list_the_flow_stages(make_env: MakeEnv) -> None:
    s = Setup(make_env(), [])
    status, out = s.api("GET", "/api/v1/chat/presets")
    assert status == 200 and out["stages"] == list(STAGES)


# ---- decision models: only the assembler, only the assemble stage ------------------------------------------


def test_a_decision_model_is_only_for_the_assembler_and_the_assemble_stage() -> None:
    with pytest.raises(ServiceError, match="only the assembler"):
        ChatSettings.parse({"provider": "decisions", "model": "d", "role": "flow"})
    ok = ChatSettings.parse(
        {"provider": "decisions", "model": "d", "role": "assembler", "min_confidence": 0.6}
    )
    assert ok.min_confidence == 0.6
    for bad in (-0.1, 1.5, "high", True):
        with pytest.raises(ServiceError, match="min_confidence"):
            ChatSettings.parse(
                {"provider": "decisions", "model": "d", "role": "assembler", "min_confidence": bad}
            )
    with pytest.raises(ServiceError, match="chat.stage_models.place: a decision model can only be"):
        parse_stage_models({"place": {"provider": "decisions", "model": "d"}})
    table = parse_stage_models(
        {"assemble": {"provider": "decisions", "model": "perplexity/pplx-decider-v1.2"}}
    )
    assert table == {"assemble": {"provider": "decisions", "model": "perplexity/pplx-decider-v1.2"}}


def test_a_flow_chat_at_the_assemble_stage_keeps_its_own_model_when_that_stage_has_a_decision_model(
    make_env: MakeEnv,
) -> None:
    s, log, _ = staged(make_env, [reply("ok")], {"assemble": {"provider": "decisions", "model": "decider"}})
    real = s.env.board.flow
    s.env.board.flow = lambda: {**real(), "current": "assemble"}  # type: ignore[method-assign]
    cid = s.start(role="flow", model="own")
    s.say(cid, "where are we")
    assert log == ["own"] and s.chats.view(cid)["model_stage"] is None


class FakeDecider(DecisionsChat):
    """A decision model without a network: every step gets option 0."""

    def choose(self, instructions: str, state: str, options: Mapping[str, str]) -> Decision:
        self.attempts.append(
            {"url": self.endpoint + "/decisions", "headers": [], "body": {"state": state}, "bytes": 10}
        )
        return Decision("0", {"0": 0.9}, 0.9, ChatReply('{"choose":[0]}', "", [], 400, 2, {}))


def test_an_assembler_chat_on_a_decision_model_asks_it_and_books_the_request(make_env: MakeEnv) -> None:
    s = Setup(make_env(), [])
    s.chats._factory = lambda cfg, num_ctx, need: FakeDecider(cfg)  # pyright: ignore[reportPrivateUsage]
    cid = s.start(
        role="assembler",
        provider="decisions",
        model="decider",
        endpoint="http://127.0.0.1:9",
        min_confidence=0.7,
    )
    chat = s.chats.get(cid)
    run = chat.run
    assert run is not None and run.host.decide is not None and run.min_confidence == 0.7
    dec = run.host.decide("I", "S", {"0": "accept"}, "st:cl-1:1")
    assert dec.choice == "0"
    rows = s.chats.sent(cid)["requests"]
    assert [(r["step_id"], r["model"]) for r in rows] == [("st:cl-1:1", "decider")]
    assert s.chats.view(cid)["settings"]["min_confidence"] == 0.7
    status, out = s.api(
        "POST", f"/api/v1/sessions/{s.sid}/chats", {"provider": "decisions", "model": "d", "role": "placer"}
    )
    assert status != 200 and "only the assembler" in out["error"]["message"]
