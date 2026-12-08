"""Both wire formats against a local fake HTTP server. No real endpoint is ever called."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from copperlint.placer_agent.providers import (
    AnthropicProvider,
    MockProvider,
    OpenAICompatProvider,
    ProviderConfig,
    ProviderError,
    build_provider,
)


class Fake:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.reply: Any = {}
        self.url = ""


@pytest.fixture
def fake() -> Iterator[Fake]:
    state = Fake()

    class H(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length", "0"))
            state.requests.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": json.loads(self.rfile.read(n)),
                }
            )
            raw = json.dumps(state.reply).encode() if not isinstance(state.reply, bytes) else state.reply
            self.send_response(state.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a: Any) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    state.url = f"http://127.0.0.1:{srv.server_port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield state
    srv.shutdown()
    srv.server_close()


def cfg(provider: str, url: str, **kw: Any) -> ProviderConfig:
    return ProviderConfig(provider=provider, endpoint=url, model="m1", **kw)


def test_openai_compatible_chat_completions(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_KEY", "secret-123")
    fake.reply = {
        "choices": [{"message": {"role": "assistant", "content": '{"choose": [1]}'}}],
        "usage": {"prompt_tokens": 42, "completion_tokens": 7},
    }
    p = build_provider(cfg("openai", fake.url + "/v1", api_key_env="MY_KEY"))
    assert isinstance(p, OpenAICompatProvider)
    r = p.complete("SYS", "USER", 123)
    assert r.text == '{"choose": [1]}' and (r.input_tokens, r.output_tokens) == (42, 7)
    req = fake.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["headers"]["authorization"] == "Bearer secret-123"
    assert (
        req["body"]["model"] == "m1" and req["body"]["max_tokens"] == 123 and req["body"]["temperature"] == 0
    )
    assert req["body"]["messages"] == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "USER"},
    ]
    assert "secret-123" not in json.dumps(r.request)  # what is logged never holds the key
    assert "Authorization" in r.request["headers"]


def test_openai_compatible_without_a_key_sends_no_authorization(fake: Fake) -> None:
    fake.reply = {"choices": [{"message": {"content": "stop"}}]}
    p = build_provider(cfg("openai", fake.url + "/v1"))
    r = p.complete("S", "U", 50)
    assert "authorization" not in fake.requests[0]["headers"]
    assert r.input_tokens > 0 and r.output_tokens > 0  # estimated when the server reports no usage


def test_anthropic_messages(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-xyz")
    fake.reply = {
        "content": [{"type": "text", "text": '{"choose": '}, {"type": "text", "text": "[0]}"}],
        "usage": {"input_tokens": 30, "output_tokens": 5},
    }
    p = build_provider(cfg("anthropic", fake.url))
    assert isinstance(p, AnthropicProvider)
    r = p.complete("SYS", "USER", 99)
    assert r.text == '{"choose": [0]}' and (r.input_tokens, r.output_tokens) == (30, 5)
    req = fake.requests[0]
    assert req["path"] == "/v1/messages"
    assert req["headers"]["x-api-key"] == "sk-test-xyz" and req["headers"]["anthropic-version"]
    assert req["body"]["system"] == "SYS" and req["body"]["max_tokens"] == 99
    assert req["body"]["messages"] == [{"role": "user", "content": "USER"}]
    assert "sk-test-xyz" not in json.dumps(r.request)


def test_an_http_error_is_a_provider_error(fake: Fake) -> None:
    fake.status = 500
    fake.reply = {"error": "boom"}
    p = build_provider(cfg("openai", fake.url + "/v1"))
    with pytest.raises(ProviderError, match="HTTP 500"):
        p.complete("S", "U", 10)
    fake.status = 200
    fake.reply = {"unexpected": True}
    with pytest.raises(ProviderError, match="no choices"):
        p.complete("S", "U", 10)
    fake.reply = b"not json"
    with pytest.raises(ProviderError, match="not JSON"):
        p.complete("S", "U", 10)


def test_unreachable_endpoint_is_a_provider_error() -> None:
    p = build_provider(ProviderConfig("openai", "http://127.0.0.1:9/v1", "m", timeout_s=2))
    with pytest.raises(ProviderError):
        p.complete("S", "U", 10)


def test_configuration_errors_are_plain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("NOPE", raising=False)
    with pytest.raises(ProviderError, match="--model"):
        build_provider(ProviderConfig("openai", "http://127.0.0.1:1/v1", None))
    with pytest.raises(ProviderError, match="API key"):
        build_provider(ProviderConfig("anthropic", None, "m"))
    with pytest.raises(ProviderError, match="NOPE"):
        build_provider(ProviderConfig("openai", "http://127.0.0.1:1/v1", "m", api_key_env="NOPE"))
    with pytest.raises(ProviderError, match="https"):
        build_provider(ProviderConfig("openai", "http://example.com/v1", "m"))
    with pytest.raises(ProviderError, match="credentials"):
        build_provider(ProviderConfig("openai", "https://u:p@example.com/v1", "m"))
    with pytest.raises(ProviderError, match="http"):
        build_provider(ProviderConfig("openai", "file:///etc/passwd", "m"))
    with pytest.raises(ProviderError, match="unknown provider"):
        build_provider(ProviderConfig("gemini"))


def test_flags_win_over_environment() -> None:
    env = {
        "COPPERLINT_AGENT_PROVIDER": "openai",
        "COPPERLINT_AGENT_MODEL": "from-env",
        "COPPERLINT_AGENT_ENDPOINT": "http://127.0.0.1:1/v1",
        "COPPERLINT_AGENT_API_KEY_ENV": "K",
    }
    c = ProviderConfig.from_env(env, model="from-flag", provider=None, endpoint=None, api_key_env=None)
    assert (c.provider, c.model, c.endpoint, c.api_key_env) == (
        "openai",
        "from-flag",
        "http://127.0.0.1:1/v1",
        "K",
    )
    assert ProviderConfig.from_env({}).provider == "none"


def test_mock_provider_defaults_to_fix_zero_and_can_script() -> None:
    p = MockProvider()
    assert p.complete("s", "u", 1).text == '{"choose": [0]}'
    q = MockProvider(["a"])
    assert [q.complete("s", "u", 1).text for _ in range(2)] == ["a", '{"choose": "stop"}']
