"""The chat panel's three wire formats against a local fake HTTP server. No real endpoint is ever called."""

from __future__ import annotations

import json
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from copperlint.chat.decisions import DecisionsChat
from copperlint.chat.providers import (
    CHAT_PROVIDERS,
    PRESETS,
    THINK_HEADROOM,
    AnthropicChat,
    OllamaChat,
    OpenAIChat,
    build_chat_provider,
    split_thinking,
)
from copperlint.placer_agent.providers import ProviderConfig, ProviderError, is_local, is_tailnet, transport

JsonDict = dict[str, Any]
TOOLS = [{"name": "get_board_summary", "description": "Summary.", "parameters": {"type": "object"}}]
CONVO: list[dict[str, Any]] = [
    {"role": "user", "text": "fix C3"},
    {
        "role": "assistant",
        "text": "",
        "calls": [{"id": "t1", "name": "get_board_summary", "args": {}}],
    },
    {"role": "tool", "id": "t1", "name": "get_board_summary", "text": '{"score":{}}', "error": False},
    {"role": "notice", "text": "shown to the person only"},
    {"role": "assistant", "text": "HARD is 0."},
    {"role": "user", "text": "thanks"},
]


class Fake:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.reply: Any = {}
        self.status = 200
        self.url = ""


@pytest.fixture
def fake() -> Iterator[Fake]:
    state = Fake()

    class H(BaseHTTPRequestHandler):
        def _answer(self, body: Any) -> None:
            state.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
            )
            raw = json.dumps(state.reply).encode()
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length", "0"))
            self._answer(json.loads(self.rfile.read(n)))

        def do_GET(self) -> None:
            self._answer(None)

        def log_message(self, *a: Any) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    state.url = f"http://127.0.0.1:{srv.server_port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield state
    srv.shutdown()


def _cfg(fake: Fake, provider: str, **kw: Any) -> ProviderConfig:
    return ProviderConfig(provider=provider, endpoint=fake.url, model="m", **kw)


def test_ollama_native_chat_sends_tools_and_context_and_reads_tool_calls(fake: Fake) -> None:
    fake.reply = {
        "message": {
            "role": "assistant",
            "content": "<think>look first</think>Reading the board.",
            "tool_calls": [{"function": {"name": "get_lint_report", "arguments": {"top": 5}}}],
        },
        "prompt_eval_count": 900,
        "eval_count": 40,
    }
    p = OllamaChat(_cfg(fake, "ollama"), num_ctx=8192)
    r = p.chat("SYS", CONVO, TOOLS, 512)
    req = fake.requests[-1]
    assert req["path"] == "/api/chat"
    body = req["body"]
    assert body["stream"] is False and body["options"] == {
        "num_ctx": 8192,
        "num_predict": 512 + THINK_HEADROOM,
    }
    assert "think" not in body
    assert body["tools"][0]["function"]["name"] == "get_board_summary"
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    assert body["messages"][2]["tool_calls"] == [{"function": {"name": "get_board_summary", "arguments": {}}}]
    assert body["messages"][3] == {
        "role": "tool",
        "content": '{"score":{}}',
        "tool_name": "get_board_summary",
    }
    assert r.text == "Reading the board." and r.thinking == "look first"
    assert [(c.name, c.args) for c in r.calls] == [("get_lint_report", {"top": 5})]
    assert r.calls[0].id and (r.input_tokens, r.output_tokens) == (900, 40)
    assert r.request["url"].endswith("/api/chat") and "Authorization" not in r.request["headers"]


def test_ollama_think_off_is_sent_and_leaves_room_only_for_the_reply(fake: Fake) -> None:
    fake.reply = {"message": {"role": "assistant", "content": "ok"}}
    p = OllamaChat(_cfg(fake, "ollama"))
    p.think = False
    r = p.chat("SYS", CONVO, TOOLS, 512)
    body = fake.requests[-1]["body"]
    assert body["think"] is False and body["options"]["num_predict"] == 512
    assert r.request["bytes"] == len(json.dumps(body).encode("utf-8"))


def _scripted_post(p: OllamaChat, answer: Any) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def post(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        sent.append(json.loads(json.dumps(body)))
        return answer(url, body)

    p._post = post  # pyright: ignore[reportPrivateUsage]
    return sent


def test_ollama_retries_once_without_think_when_the_server_refuses_it(fake: Fake) -> None:
    p = OllamaChat(_cfg(fake, "ollama"))
    p.think = False

    def answer(url: str, body: dict[str, Any]) -> dict[str, Any]:
        if "think" in body:
            raise ProviderError(f"{url}: HTTP 400: model does not support think")
        return {"message": {"role": "assistant", "content": "fine"}}

    sent = _scripted_post(p, answer)
    r = p.chat("SYS", CONVO, TOOLS, 512)
    assert r.text == "fine" and [("think" in b) for b in sent] == [True, False]
    assert "think" not in r.request["body"] and p.think is None
    assert sent[1]["options"]["num_predict"] == 512 + THINK_HEADROOM
    p.chat("SYS", CONVO, TOOLS, 512)
    assert len(sent) == 3 and "think" not in sent[-1]


def test_ollama_think_retry_needs_a_400_that_names_think(fake: Fake) -> None:
    p = OllamaChat(ProviderConfig(provider="ollama", endpoint=fake.url, model="think-model"))
    p.think = False

    def answer(url: str, body: dict[str, Any]) -> dict[str, Any]:
        raise ProviderError(f"{url}: HTTP 400: unknown option")

    sent = _scripted_post(p, answer)
    with pytest.raises(ProviderError, match="unknown option"):
        p.chat("SYS", CONVO, TOOLS, 512)
    assert len(sent) == 1 and p.think is False

    def answer500(url: str, body: dict[str, Any]) -> dict[str, Any]:
        raise ProviderError(f"{url}: HTTP 500: think failed")

    sent = _scripted_post(p, answer500)
    with pytest.raises(ProviderError, match="HTTP 500"):
        p.chat("SYS", CONVO, TOOLS, 512)
    assert len(sent) == 1


def test_ollama_reply_cut_off_by_thinking_is_an_error_not_an_empty_answer(fake: Fake) -> None:
    fake.reply = {"message": {"role": "assistant", "content": "", "thinking": "hmm"}, "done_reason": "length"}
    p = OllamaChat(_cfg(fake, "ollama"))
    with pytest.raises(ProviderError, match="thinking"):
        p.chat("SYS", CONVO, TOOLS, 512)


def test_ollama_endpoint_given_as_v1_still_uses_the_native_api(fake: Fake) -> None:
    fake.reply = {"models": [{"name": "qwen3:14b"}, {"name": "llama3.1:8b"}]}
    p = OllamaChat(ProviderConfig(provider="ollama", endpoint=fake.url + "/v1"), require_model=False)
    assert p.list_models() == ["llama3.1:8b", "qwen3:14b"]
    assert fake.requests[-1]["method"] == "GET" and fake.requests[-1]["path"] == "/api/tags"


def test_openai_compatible_chat_round_trips_tool_call_ids(
    fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAT_TEST_KEY", "sk-secret")
    fake.reply = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_9",
                            "type": "function",
                            "function": {
                                "name": "apply_fix",
                                "arguments": '{"violation_id": "HARD-OVERLAP:1"}',
                            },
                        },
                        {"id": "call_10", "function": {"name": "get_facts", "arguments": "not json"}},
                    ],
                }
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 3},
    }
    p = OpenAIChat(_cfg(fake, "openai", api_key_env="CHAT_TEST_KEY"))
    r = p.chat("SYS", CONVO, TOOLS, 512)
    req = fake.requests[-1]
    assert req["path"] == "/chat/completions"
    assert req["headers"]["authorization"] == "Bearer sk-secret"
    body = req["body"]
    assert "max_tokens" not in body
    assert body["messages"][2]["tool_calls"][0]["id"] == "t1"
    assert body["messages"][2]["tool_calls"][0]["function"]["arguments"] == "{}"
    assert body["messages"][3] == {"role": "tool", "tool_call_id": "t1", "content": '{"score":{}}'}
    assert [(c.id, c.name, c.args, bool(c.bad_args)) for c in r.calls] == [
        ("call_9", "apply_fix", {"violation_id": "HARD-OVERLAP:1"}, False),
        ("call_10", "get_facts", {}, True),
    ]
    assert "sk-secret" not in json.dumps(r.request)


def test_anthropic_chat_merges_tool_results_into_user_turns(fake: Fake) -> None:
    fake.reply = {
        "content": [
            {"type": "text", "text": "Let me look."},
            {"type": "tool_use", "id": "toolu_1", "name": "get_board_summary", "input": {}},
        ],
        "usage": {"input_tokens": 50, "output_tokens": 7},
    }
    p = AnthropicChat(_cfg(fake, "anthropic", api_key="k-in-memory"))
    convo = [*CONVO[:3], {"role": "user", "text": "and the caps?"}]
    r = p.chat("SYS", convo, TOOLS, 1024)
    req = fake.requests[-1]
    assert req["path"] == "/v1/messages"
    assert req["headers"]["x-api-key"] == "k-in-memory"
    body = req["body"]
    assert body["system"] == "SYS" and body["max_tokens"] == 1024
    assert body["tools"][0]["input_schema"] == {"type": "object"}
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert body["messages"][1]["content"] == [
        {"type": "tool_use", "id": "t1", "name": "get_board_summary", "input": {}}
    ]
    assert body["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "t1", "content": '{"score":{}}'},
        {"type": "text", "text": "and the caps?"},
    ]
    assert r.text == "Let me look." and r.calls[0].id == "toolu_1"
    assert "k-in-memory" not in json.dumps(r.request)


def test_errors_and_unknown_provider(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fake.status = 500
    fake.reply = {"error": "boom"}
    p = build_chat_provider(_cfg(fake, "openai"))
    with pytest.raises(ProviderError, match="HTTP 500"):
        p.chat("S", CONVO, [], 10)
    with pytest.raises(ProviderError, match="unknown provider"):
        build_chat_provider(ProviderConfig(provider="gpt", model="m"))
    with pytest.raises(ProviderError, match="https"):
        build_chat_provider(ProviderConfig(provider="openai", endpoint="http://example.com/v1", model="m"))
    with pytest.raises(ProviderError, match="API key"):
        build_chat_provider(
            ProviderConfig(provider="anthropic", endpoint=fake.url, model="m", api_key_env=None)
        )


def test_presets_cover_every_wire_format_and_only_remote_ones_ask_for_a_key() -> None:
    assert {p["provider"] for p in PRESETS} == set(CHAT_PROVIDERS)
    assert len({p["id"] for p in PRESETS}) == len(PRESETS)
    for p in PRESETS:
        if p["endpoint"].startswith("http://"):
            assert is_local(p["endpoint"]) and "key_env" not in p, p
        elif p["endpoint"]:
            assert p["endpoint"].startswith("https://") and "key_env" in p, p
        check = ProviderConfig(provider=p["provider"], endpoint=p["endpoint"] or None, api_key="k")
        assert build_chat_provider(check, require_model=False).endpoint


def test_split_thinking() -> None:
    assert split_thinking("plain") == ("plain", "")
    assert split_thinking("<think>a</think> x <think>b</think>") == ("x", "a\nb")


@pytest.mark.parametrize(
    ("endpoint", "allow_http", "expected"),
    [
        ("http://127.0.0.1:11434", False, "local"),
        ("http://localhost:1234/v1", False, "local"),
        ("http://100.101.102.103:11434", False, "tailnet"),
        ("http://100.64.0.1:11434", False, "tailnet"),
        ("http://[fd7a:115c:a1e0::1]:11434", False, "tailnet"),
        ("http://gpu-box.tail1234.ts.net:11434", False, "tailnet"),
        ("https://api.anthropic.com", False, "https"),
        ("http://192.168.1.20:11434", True, "http"),
        ("http://192.168.1.20:11434", False, None),
        ("http://100.128.0.1:11434", False, None),  # just outside 100.64.0.0/10
        ("http://example.com/v1", False, None),
        ("ftp://127.0.0.1/", True, None),
        ("http://user:pw@127.0.0.1:11434", False, None),
    ],
)
def test_transport_lets_tailscale_through_over_http_and_asks_for_other_plain_http(
    endpoint: str, allow_http: bool, expected: str | None
) -> None:
    if expected is None:
        with pytest.raises(ProviderError):
            transport(endpoint, allow_http)
    else:
        assert transport(endpoint, allow_http) == expected


def test_a_short_magicdns_name_counts_only_when_every_address_is_in_the_tailnet() -> None:
    assert is_tailnet("http://gpu-box:11434", resolve=lambda h: ["100.90.1.2", "fd7a:115c:a1e0::5"])
    assert not is_tailnet("http://gpu-box:11434", resolve=lambda h: ["100.90.1.2", "192.168.0.4"])
    assert not is_tailnet("http://gpu-box:11434", resolve=lambda h: [])
    looked: list[str] = []
    assert not is_tailnet("http://box.example.org", resolve=lambda h: looked.append(h) or ["100.90.1.2"])
    assert looked == []  # dotted names other than *.ts.net are never looked up


def test_a_tailnet_or_lan_endpoint_skips_the_system_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(var, "http://proxy.invalid:3128")
    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    for endpoint, allow, direct in (
        ("http://100.101.102.103:11434", False, True),
        ("http://192.168.1.20:11434", True, True),
        ("https://api.openai.com/v1", False, False),
    ):
        p = OpenAIChat(ProviderConfig(provider="openai", endpoint=endpoint, model="m", allow_http=allow))
        handlers: list[object] = getattr(p._opener, "handlers")  # pyright: ignore[reportPrivateUsage]  # noqa: B009
        proxied = any(isinstance(h, urllib.request.ProxyHandler) for h in handlers)
        assert proxied is not direct, endpoint


def test_every_attempt_is_recorded_also_the_refused_one_and_a_failure(fake: Fake) -> None:
    p = OllamaChat(_cfg(fake, "ollama"))
    p.think = False
    calls: list[dict[str, Any]] = []

    def send(url: str, headers: dict[str, str], data: bytes | None) -> dict[str, Any]:
        calls.append(json.loads(data or b"{}"))
        if "think" in calls[-1]:
            raise ProviderError(f"{url}: HTTP 400: model does not support think")
        return {"message": {"role": "assistant", "content": "fine"}}

    p._send = send  # pyright: ignore[reportPrivateUsage]
    p.chat("SYS", CONVO, TOOLS, 512)
    got = p.drain_attempts()
    assert [("think" in a["body"]) for a in got] == [True, False]
    assert all(a["bytes"] == len(json.dumps(a["body"]).encode("utf-8")) for a in got)
    assert p.drain_attempts() == []

    def boom(url: str, headers: dict[str, str], data: bytes | None) -> dict[str, Any]:
        raise ProviderError(f"{url}: HTTP 500: down")

    p._send = boom  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ProviderError):
        p.chat("SYS", CONVO, TOOLS, 512)
    assert len(p.drain_attempts()) == 1


# ---- decision models (provider "decisions") ---------------------------------------------------------------


def test_decision_model_sends_one_choice_question_and_reads_the_probabilities(fake: Fake) -> None:
    fake.reply = {
        "answers": {
            "step": {
                "type": "choice",
                "choice": "1",
                "probabilities": {"0": 0.2, "1": 0.8},
                "confidence": 0.6,
            }
        },
        "usage": {"input_tokens": 321, "output_tokens": 2},
    }
    p = build_chat_provider(_cfg(fake, "decisions", api_key="sk-test"))
    assert isinstance(p, DecisionsChat)
    dec = p.choose("How to choose.", "Step 4 stage ...", {"0": "accept", "1": "retry"})
    req = fake.requests[-1]
    assert req["path"] == "/decisions"
    assert req["headers"]["authorization"] == "Bearer sk-test"
    assert req["body"] == {
        "model": "m",
        "state": "Step 4 stage ...",
        "questions": {
            "step": {
                "type": "choice",
                "instructions": "How to choose.",
                "criteria": {"0": "accept", "1": "retry"},
            }
        },
    }
    assert (dec.choice, dec.probabilities, dec.confidence) == ("1", {"0": 0.2, "1": 0.8}, 0.6)
    assert (dec.reply.input_tokens, dec.reply.output_tokens) == (321, 2)
    assert json.loads(dec.reply.text) == {"choose": [1], "p": {"0": 0.2, "1": 0.8}, "confidence": 0.6}
    assert "sk-test" not in json.dumps(dec.reply.request)
    assert len(p.drain_attempts()) == 1


def test_decision_model_without_choice_or_confidence_takes_the_most_probable_option(fake: Fake) -> None:
    fake.reply = {"answers": {"step": {"type": "choice", "probabilities": {"0": 0.3, "1": 0.7, "x": 0.9}}}}
    p = build_chat_provider(_cfg(fake, "decisions"))
    assert isinstance(p, DecisionsChat)
    dec = p.choose("I", "S", {"0": "a", "1": "b"})
    assert (dec.choice, dec.confidence, dec.probabilities) == ("1", 0.7, {"0": 0.3, "1": 0.7})


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ({"answers": {"step": {"type": "refusal"}}}, "declined"),
        ({"answers": {}}, "no answers.step"),
        ({"answers": {"step": {"type": "choice", "choice": "7"}}}, "names no option"),
    ],
)
def test_decision_model_errors(fake: Fake, reply: Any, message: str) -> None:
    fake.reply = reply
    p = build_chat_provider(_cfg(fake, "decisions"))
    assert isinstance(p, DecisionsChat)
    with pytest.raises(ProviderError, match=message):
        p.choose("I", "S", {"0": "a"})


def test_a_decision_model_cannot_chat_and_lists_models_of_its_server(fake: Fake) -> None:
    p = build_chat_provider(_cfg(fake, "decisions"))
    with pytest.raises(ProviderError, match="only the assembler"):
        p.chat("S", CONVO, [], 10)
    fake.reply = {"data": [{"id": "pplx-decider-v1.3"}, {"id": "pplx-decider-flash-v1.3"}]}
    assert p.list_models() == ["pplx-decider-flash-v1.3", "pplx-decider-v1.3"]
    assert fake.requests[-1]["path"] == "/models"


def test_decision_models_default_to_openrouter_and_list_its_decision_models() -> None:
    p = build_chat_provider(
        ProviderConfig(provider="decisions", model="perplexity/pplx-decider-v1.2", api_key="k")
    )
    assert isinstance(p, DecisionsChat)
    assert p.endpoint == "https://openrouter.ai/api/alpha"
    assert p._url() == "https://openrouter.ai/api/alpha/decisions"  # pyright: ignore[reportPrivateUsage]
    assert p._models_url() == "https://openrouter.ai/api/v1/models?output_modalities=decisions"  # pyright: ignore[reportPrivateUsage]
    roles = {p["id"]: p.get("roles") for p in PRESETS}
    assert roles["openrouter-decisions"] == roles["decisions-custom"] == ["assembler"]


# ---- NVIDIA's API ------------------------------------------------------------------------------------------


def test_max_tokens_goes_only_to_hosts_with_a_small_default(fake: Fake) -> None:
    fake.reply = {"choices": [{"message": {"content": "ok"}}]}
    p = build_chat_provider(_cfg(fake, "openai"))
    p.chat("S", CONVO, [], 512)
    assert "max_tokens" not in fake.requests[-1]["body"]
    nv = build_chat_provider(
        ProviderConfig(
            provider="openai", endpoint="https://integrate.api.nvidia.com/v1", model="m", api_key="k"
        )
    )
    assert isinstance(nv, OpenAIChat) and nv.max_tokens_headroom == THINK_HEADROOM


def test_a_refused_max_tokens_is_sent_once_more_without_the_thinking_room(fake: Fake) -> None:
    p = build_chat_provider(_cfg(fake, "openai"))
    assert isinstance(p, OpenAIChat)
    p.max_tokens_headroom = THINK_HEADROOM  # as for NVIDIA's host
    sent: list[JsonDict] = []
    answers: list[Any] = [
        ProviderError(f"{fake.url}/chat/completions: HTTP 400: max_tokens is too large for this model"),
        {"choices": [{"message": {"content": "ok"}}]},
    ]

    def post(url: str, headers: dict[str, str], body: JsonDict) -> JsonDict:
        sent.append(dict(body))
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    p._post = post  # type: ignore[method-assign]
    assert p.chat("S", CONVO, [], 512).text == "ok"
    assert [b["max_tokens"] for b in sent] == [512 + THINK_HEADROOM, 512]
    assert p.max_tokens_headroom == 0


def test_nvidia_presets_and_its_decision_model_list(fake: Fake) -> None:
    ids = {p["id"]: p for p in PRESETS}
    assert ids["nvidia"]["provider"] == "openai" and ids["nvidia"]["key_env"] == "NVIDIA_API_KEY"
    d = ids["nvidia-decisions"]
    assert (d["provider"], d["model"], d["roles"]) == (
        "decisions",
        "perplexity-ai/pplx-decider-v1.3",
        ["assembler"],
    )
    p = build_chat_provider(
        ProviderConfig(provider="decisions", endpoint=d["endpoint"], model=d["model"], api_key="k")
    )
    assert isinstance(p, DecisionsChat)
    assert p._url() == "https://integrate.api.nvidia.com/v1/decisions"  # pyright: ignore[reportPrivateUsage]
    assert p._models_url() == "https://integrate.api.nvidia.com/v1/models"  # pyright: ignore[reportPrivateUsage]
    fake.reply = {
        "data": [
            {
                "id": "perplexity-ai/pplx-decider-v1.3",
                "supported_endpoints": ["/v1/decisions", "/v1/systemone"],
            },
            {"id": "google/gemma-3-4b-it", "supported_endpoints": ["/v1/chat/completions"]},
            {"id": "plain-server-model"},
        ]
    }
    local = build_chat_provider(_cfg(fake, "decisions"))
    assert local.list_models() == ["perplexity-ai/pplx-decider-v1.3", "plain-server-model"]
