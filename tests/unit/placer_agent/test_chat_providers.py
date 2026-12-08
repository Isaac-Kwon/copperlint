"""The chat panel's three wire formats against a local fake HTTP server. No real endpoint is ever called."""

from __future__ import annotations

import json
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from copperlint.chat.providers import (
    CHAT_PROVIDERS,
    PRESETS,
    AnthropicChat,
    OllamaChat,
    OpenAIChat,
    build_chat_provider,
    split_thinking,
)
from copperlint.placer_agent.providers import ProviderConfig, ProviderError, is_local, is_tailnet, transport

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
    assert body["stream"] is False and body["options"] == {"num_ctx": 8192, "num_predict": 512}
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
