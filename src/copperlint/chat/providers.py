"""Tool-calling chat adapters for the chat panel.

Three wire formats cover the usual endpoints:

- ``ollama``: Ollama's native ``POST /api/chat`` (lets the panel set the context length, ``num_ctx``).
- ``openai``: OpenAI-compatible chat completions (OpenAI, LM Studio, vLLM, llama.cpp server, Gemini's,
  OpenRouter's and NVIDIA's compatible endpoints, Ollama's ``/v1``).
- ``anthropic``: the Anthropic Messages API (Claude).
- ``decisions``: a decision model (``POST /decisions``, OpenRouter's shape; ``copperlint.chat.decisions``).
  It returns probabilities over a step's options instead of text, so only the assembler uses it.

The conversation is kept in one neutral shape and converted per format:

- ``{"role": "user", "text": str}``
- ``{"role": "assistant", "text": str, "thinking": str, "calls": [{"id", "name", "args"}]}``
- ``{"role": "tool", "id": str, "name": str, "text": str, "error": bool}``
- ``{"role": "notice", "text": str}`` (shown to the person, never sent)

HTTP goes through the placement loop's provider classes (standard library only, no proxy for loopback,
https required for a remote endpoint). The API key is a header; it is never logged, returned or written.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from copperlint.placer_agent.providers import (
    ANTHROPIC_VERSION,
    ProviderConfig,
    ProviderError,
    _HttpProvider,  # pyright: ignore[reportPrivateUsage]
    estimate_tokens,
)

JsonDict = dict[str, Any]
CHAT_PROVIDERS = ("ollama", "openai", "anthropic", "decisions")
DEFAULT_NUM_CTX = 16384
THINK_HEADROOM = 8192
"""Tokens added to Ollama's ``num_predict`` when the model may think: thinking tokens count against it, and a
long think must not leave no room for the reply."""
PRESETS: tuple[JsonDict, ...] = (
    {
        "id": "ollama",
        "label": "Ollama (this machine)",
        "provider": "ollama",
        "endpoint": "http://127.0.0.1:11434",
    },
    {
        "id": "lmstudio",
        "label": "LM Studio (this machine)",
        "provider": "openai",
        "endpoint": "http://127.0.0.1:1234/v1",
    },
    {
        "id": "claude",
        "label": "Claude API (Anthropic)",
        "provider": "anthropic",
        "endpoint": "https://api.anthropic.com",
        "key_env": "ANTHROPIC_API_KEY",
        "model": "claude-sonnet-5-5",
    },
    {
        "id": "openai",
        "label": "OpenAI",
        "provider": "openai",
        "endpoint": "https://api.openai.com/v1",
        "key_env": "OPENAI_API_KEY",
    },
    {
        "id": "gemini",
        "label": "Google Gemini (OpenAI-compatible)",
        "provider": "openai",
        "endpoint": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key_env": "GEMINI_API_KEY",
    },
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "provider": "openai",
        "endpoint": "https://openrouter.ai/api/v1",
        "key_env": "OPENROUTER_API_KEY",
    },
    {
        "id": "nvidia",
        "label": "NVIDIA API (build.nvidia.com)",
        "provider": "openai",
        "endpoint": "https://integrate.api.nvidia.com/v1",
        "key_env": "NVIDIA_API_KEY",
    },
    {
        "id": "openrouter-decisions",
        "label": "OpenRouter decision model (assembler only)",
        "provider": "decisions",
        "endpoint": "https://openrouter.ai/api/alpha",
        "key_env": "OPENROUTER_API_KEY",
        "model": "perplexity/pplx-decider-v1.2",
        "roles": ["assembler"],
    },
    {
        "id": "nvidia-decisions",
        "label": "NVIDIA API decision model (assembler only)",
        "provider": "decisions",
        "endpoint": "https://integrate.api.nvidia.com/v1",
        "key_env": "NVIDIA_API_KEY",
        "model": "perplexity-ai/pplx-decider-v1.3",
        "roles": ["assembler"],
    },
    {
        "id": "ollama-remote",
        "label": "Ollama on another machine (Tailscale, LAN)",
        "provider": "ollama",
        "endpoint": "",
    },
    {
        "id": "custom",
        "label": "Other OpenAI-compatible server",
        "provider": "openai",
        "endpoint": "",
        "key_env": "",
    },
    {
        "id": "decisions-custom",
        "label": "Other decision model server (assembler only)",
        "provider": "decisions",
        "endpoint": "",
        "key_env": "",
        "roles": ["assembler"],
    },
)
"""Services the chat panel offers (served to the page: its static files carry no URL). A preset with
``key_env`` asks for a key; one with ``roles`` serves only those chat roles."""
_THINK = re.compile(r"<think>(.*?)</think>", re.DOTALL)
MAX_TOKENS_HOSTS = ("integrate.api.nvidia.com",)
"""OpenAI-compatible hosts whose default reply limit is small (NVIDIA's API reference: 1024 tokens), so the
chat sends ``max_tokens`` there; every other server keeps its own limit."""


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    args: JsonDict
    bad_args: str = ""
    """Set when the model sent arguments that are not a JSON object; the loop reports it back."""


@dataclass(slots=True)
class ChatReply:
    text: str
    thinking: str
    calls: list[ToolCall]
    input_tokens: int
    output_tokens: int
    request: JsonDict = field(default_factory=lambda: {})
    """What was sent: the URL, the header names (never their values) and the JSON body."""


class ChatProvider(Protocol):
    name: str
    model: str
    endpoint: str
    transport: str
    """``local``, ``tailnet``, ``https`` or ``http`` (plain, allowed by the person)."""

    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply: ...

    def list_models(self) -> list[str]: ...


def split_thinking(text: str) -> tuple[str, str]:
    """``<think>...</think>`` blocks some local models put in the content, moved out of the answer."""
    found = _THINK.findall(text)
    if not found:
        return text, ""
    return _THINK.sub("", text).strip(), "\n".join(s.strip() for s in found)


def _args(raw: Any) -> tuple[JsonDict, str]:
    if isinstance(raw, dict):
        return raw, ""  # pyright: ignore[reportUnknownVariableType]
    if raw is None or raw == "":
        return {}, ""
    if isinstance(raw, str):
        try:
            doc = json.loads(raw)
        except ValueError:
            return {}, raw[:300]
        if isinstance(doc, dict):
            return doc, ""  # pyright: ignore[reportUnknownVariableType]
    return {}, str(raw)[:300]


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _sent(url: str, headers: dict[str, str], body: JsonDict) -> JsonDict:
    return {
        "url": url,
        "headers": sorted(["Content-Type", "Accept", *headers]),
        "body": body,
        "bytes": len(json.dumps(body).encode("utf-8")),
    }


def _wire_tools_openai(tools: Sequence[JsonDict]) -> list[JsonDict]:
    return [
        {
            "type": "function",
            "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]},
        }
        for t in tools
    ]


def _refuses_think(message: str) -> bool:
    """An HTTP 400 whose body (not the URL or the model name) names ``think``."""
    head, sep, detail = message.partition("HTTP 400")
    return bool(sep) and "think" in detail.lower()


class _Recording(_HttpProvider):
    """Remembers every request it sends, also one the server refused and one that ended in an error, so the
    chat's egress ledger and "what was sent" count them all. The chat drains ``attempts`` after each call."""

    def __init__(self, cfg: ProviderConfig, *, require_model: bool = True) -> None:
        super().__init__(cfg, require_model=require_model)
        self.attempts: list[JsonDict] = []

    def _post(self, url: str, headers: dict[str, str], body: JsonDict) -> JsonDict:
        self.attempts.append(_sent(url, headers, copy.deepcopy(body)))
        return super()._post(url, headers, body)

    def drain_attempts(self) -> list[JsonDict]:
        out, self.attempts = self.attempts, []
        return out


class OllamaChat(_Recording):
    """``POST {endpoint}/api/chat`` with ``stream: false``."""

    name = "ollama"

    def __init__(self, cfg: ProviderConfig, *, num_ctx: int = DEFAULT_NUM_CTX, require_model: bool = True):
        super().__init__(cfg, require_model=require_model)
        if self.endpoint.endswith("/v1"):
            self.endpoint = self.endpoint[: -len("/v1")]
        self.num_ctx = num_ctx
        self.think: bool | None = None
        """``None``: the model's own default. ``False``: ask Ollama for no thinking (``think: false``); one
        retry without it when the server answers HTTP 400 naming ``think``, and it stays off from then on."""

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"} if self._key else {}

    @staticmethod
    def wire_messages(system: str, messages: Sequence[JsonDict]) -> list[JsonDict]:
        out: list[JsonDict] = [{"role": "system", "content": system}]
        for m in messages:
            role = m.get("role")
            if role == "user":
                out.append({"role": "user", "content": m["text"]})
            elif role == "assistant":
                msg: JsonDict = {"role": "assistant", "content": m.get("text", "")}
                if m.get("calls"):
                    msg["tool_calls"] = [
                        {"function": {"name": c["name"], "arguments": c["args"]}} for c in m["calls"]
                    ]
                out.append(msg)
            elif role == "tool":
                out.append({"role": "tool", "content": m["text"], "tool_name": m["name"]})
        return out

    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply:
        url = self.endpoint + "/api/chat"
        body: JsonDict = {
            "model": self.model,
            "messages": self.wire_messages(system, messages),
            "stream": False,
            "options": {
                "num_ctx": self.num_ctx,
                "num_predict": max_tokens + (0 if self.think is False else THINK_HEADROOM),
            },
        }
        if self.think is not None:
            body["think"] = self.think
        if tools:
            body["tools"] = _wire_tools_openai(tools)
        headers = self._headers()
        try:
            doc = self._post(url, headers, body)
        except ProviderError as exc:
            if "think" not in body or not _refuses_think(str(exc)):
                raise
            self.think = None
            del body["think"]
            body["options"]["num_predict"] = max_tokens + THINK_HEADROOM
            doc = self._post(url, headers, body)
        msg = doc.get("message")
        if not isinstance(msg, dict):
            raise ProviderError(f"{url}: the reply has no message")
        text, thinking = split_thinking(str(msg.get("content") or ""))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        thinking = str(msg.get("thinking") or "") or thinking  # pyright: ignore[reportUnknownMemberType]
        calls: list[ToolCall] = []
        for n, c in enumerate(msg.get("tool_calls") or []):  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType, reportUnknownVariableType]
            fn = c.get("function") if isinstance(c, dict) else None  # pyright: ignore[reportUnknownMemberType]
            if not isinstance(fn, dict):
                continue
            args, bad = _args(fn.get("arguments"))  # pyright: ignore[reportUnknownMemberType]
            cid = str(c.get("id") or f"call_{len(messages)}_{n}")  # pyright: ignore[reportUnknownMemberType]
            calls.append(ToolCall(cid, str(fn.get("name", "")), args, bad))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        if doc.get("done_reason") == "length" and not text.strip() and not calls:
            raise ProviderError(
                f"{url}: the model used its whole token limit thinking and wrote no reply; "
                "turn thinking off for this chat or use a model that thinks less"
            )
        return ChatReply(
            text,
            thinking,
            calls,
            _int(doc.get("prompt_eval_count")) or estimate_tokens(json.dumps(body["messages"])),
            _int(doc.get("eval_count")) or estimate_tokens(text),
            _sent(url, headers, body),
        )

    def list_models(self) -> list[str]:
        doc = self._get(self.endpoint + "/api/tags", self._headers())
        rows = doc.get("models")
        names = [
            str(r.get("name") or r.get("model"))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            for r in (rows if isinstance(rows, list) else [])  # pyright: ignore[reportUnknownVariableType]
            if isinstance(r, dict) and (r.get("name") or r.get("model"))  # pyright: ignore[reportUnknownMemberType]
        ]
        return sorted(set(names))


class OpenAIChat(_Recording):
    """``POST {endpoint}/chat/completions`` with function tools."""

    name = "openai"

    def __init__(self, cfg: ProviderConfig, *, require_model: bool = True) -> None:
        super().__init__(cfg, require_model=require_model)
        self.max_tokens_headroom: int | None = (
            THINK_HEADROOM if urlsplit(self.endpoint).hostname in MAX_TOKENS_HOSTS else None
        )
        """``None``: no ``max_tokens`` is sent. Else ``max_tokens`` is the reply budget plus this room for a
        model that thinks; a server that refuses the number (HTTP 400 naming ``max_tokens``) gets the request
        once more with the bare budget, and the room stays 0 from then on."""

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"} if self._key else {}

    @staticmethod
    def wire_messages(system: str, messages: Sequence[JsonDict]) -> list[JsonDict]:
        out: list[JsonDict] = [{"role": "system", "content": system}]
        for m in messages:
            role = m.get("role")
            if role == "user":
                out.append({"role": "user", "content": m["text"]})
            elif role == "assistant":
                msg: JsonDict = {"role": "assistant", "content": m.get("text") or None}
                if m.get("calls"):
                    msg["tool_calls"] = [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {"name": c["name"], "arguments": json.dumps(c["args"])},
                        }
                        for c in m["calls"]
                    ]
                elif msg["content"] is None:
                    msg["content"] = ""
                out.append(msg)
            elif role == "tool":
                out.append({"role": "tool", "tool_call_id": m["id"], "content": m["text"]})
        return out

    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply:
        url = (
            self.endpoint
            if self.endpoint.endswith("/chat/completions")
            else self.endpoint + "/chat/completions"
        )
        # No max_tokens by default: newer OpenAI models refuse it (they want max_completion_tokens) and the
        # other servers fall back to the model's own limit. A host with a small default gets it
        # (MAX_TOKENS_HOSTS).
        body: JsonDict = {
            "model": self.model,
            "messages": self.wire_messages(system, messages),
            "stream": False,
        }
        if self.max_tokens_headroom is not None:
            body["max_tokens"] = max_tokens + self.max_tokens_headroom
        if tools:
            body["tools"] = _wire_tools_openai(tools)
        headers = self._headers()
        try:
            doc = self._post(url, headers, body)
        except ProviderError as exc:
            _head, sep, detail = str(exc).partition("HTTP 400")
            if not (sep and self.max_tokens_headroom and "max_tokens" in detail):
                raise
            self.max_tokens_headroom = 0
            body["max_tokens"] = max_tokens
            doc = self._post(url, headers, body)
        try:
            msg = doc["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError(f"{url}: the reply has no choices[0].message") from None
        if not isinstance(msg, dict):
            raise ProviderError(f"{url}: the reply has no choices[0].message")
        text, thinking = split_thinking(str(msg.get("content") or ""))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        thinking = str(msg.get("reasoning_content") or msg.get("reasoning") or "") or thinking  # pyright: ignore[reportUnknownMemberType]
        calls: list[ToolCall] = []
        for n, c in enumerate(msg.get("tool_calls") or []):  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType, reportUnknownVariableType]
            fn = c.get("function") if isinstance(c, dict) else None  # pyright: ignore[reportUnknownMemberType]
            if not isinstance(fn, dict):
                continue
            args, bad = _args(fn.get("arguments"))  # pyright: ignore[reportUnknownMemberType]
            cid = str(c.get("id") or f"call_{len(messages)}_{n}")  # pyright: ignore[reportUnknownMemberType]
            calls.append(ToolCall(cid, str(fn.get("name", "")), args, bad))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        usage: JsonDict = doc["usage"] if isinstance(doc.get("usage"), dict) else {}
        return ChatReply(
            text,
            thinking,
            calls,
            _int(usage.get("prompt_tokens")) or estimate_tokens(json.dumps(body["messages"])),
            _int(usage.get("completion_tokens")) or estimate_tokens(text),
            _sent(url, headers, body),
        )

    def list_models(self) -> list[str]:
        base = self.endpoint
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")]
        doc = self._get(base + "/models", self._headers())
        rows = doc.get("data")
        names = [
            str(r["id"])  # pyright: ignore[reportUnknownArgumentType]
            for r in (rows if isinstance(rows, list) else [])  # pyright: ignore[reportUnknownVariableType]
            if isinstance(r, dict) and r.get("id")  # pyright: ignore[reportUnknownMemberType]
        ]
        return sorted(set(names))


class AnthropicChat(_Recording):
    """``POST {endpoint}/v1/messages`` with tools (Claude)."""

    name = "anthropic"

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._key, "anthropic-version": ANTHROPIC_VERSION}

    @staticmethod
    def wire_messages(messages: Sequence[JsonDict]) -> list[JsonDict]:
        """Tool results travel in a user turn; consecutive turns of one role are merged, as the API
        wants the roles to alternate."""
        out: list[JsonDict] = []

        def push(role: str, blocks: list[JsonDict]) -> None:
            if out and out[-1]["role"] == role:
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": blocks})

        for m in messages:
            role = m.get("role")
            if role == "user":
                push("user", [{"type": "text", "text": m["text"]}])
            elif role == "assistant":
                blocks: list[JsonDict] = []
                if m.get("text"):
                    blocks.append({"type": "text", "text": m["text"]})
                for c in m.get("calls") or []:
                    blocks.append({"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]})
                push("assistant", blocks or [{"type": "text", "text": "(no reply)"}])
            elif role == "tool":
                block: JsonDict = {"type": "tool_result", "tool_use_id": m["id"], "content": m["text"]}
                if m.get("error"):
                    block["is_error"] = True
                push("user", [block])
        return out

    def chat(
        self, system: str, messages: Sequence[JsonDict], tools: Sequence[JsonDict], max_tokens: int
    ) -> ChatReply:
        url = self.endpoint if self.endpoint.endswith("/messages") else self.endpoint + "/v1/messages"
        body: JsonDict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": self.wire_messages(messages),
        }
        if tools:
            body["tools"] = [
                {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                for t in tools
            ]
        headers = self._headers()
        doc = self._post(url, headers, body)
        blocks = doc.get("content")
        if not isinstance(blocks, list):
            raise ProviderError(f"{url}: the reply has no content blocks")
        texts: list[str] = []
        thinking: list[str] = []
        calls: list[ToolCall] = []
        for b in blocks:  # pyright: ignore[reportUnknownVariableType]
            if not isinstance(b, dict):
                continue
            kind = b.get("type")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if kind == "text":
                texts.append(str(b.get("text", "")))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            elif kind == "thinking":
                thinking.append(str(b.get("thinking", "")))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            elif kind == "tool_use":
                args, bad = _args(b.get("input"))  # pyright: ignore[reportUnknownMemberType]
                calls.append(ToolCall(str(b.get("id", "")), str(b.get("name", "")), args, bad))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        usage: JsonDict = doc["usage"] if isinstance(doc.get("usage"), dict) else {}
        text = "".join(texts)
        return ChatReply(
            text,
            "\n".join(thinking),
            calls,
            _int(usage.get("input_tokens")) or estimate_tokens(json.dumps(body["messages"])),
            _int(usage.get("output_tokens")) or estimate_tokens(text),
            _sent(url, headers, body),
        )

    def list_models(self) -> list[str]:
        doc = self._get(self.endpoint + "/v1/models?limit=100", self._headers())
        rows = doc.get("data")
        names = [
            str(r["id"])  # pyright: ignore[reportUnknownArgumentType]
            for r in (rows if isinstance(rows, list) else [])  # pyright: ignore[reportUnknownVariableType]
            if isinstance(r, dict) and r.get("id")  # pyright: ignore[reportUnknownMemberType]
        ]
        return sorted(set(names))


def build_chat_provider(
    cfg: ProviderConfig, *, num_ctx: int = DEFAULT_NUM_CTX, require_model: bool = True
) -> ChatProvider:
    if cfg.provider == "ollama":
        return OllamaChat(cfg, num_ctx=num_ctx, require_model=require_model)
    if cfg.provider == "openai":
        return OpenAIChat(cfg, require_model=require_model)
    if cfg.provider == "anthropic":
        return AnthropicChat(cfg, require_model=require_model)
    if cfg.provider == "decisions":
        from copperlint.chat.decisions import DecisionsChat  # it imports this module

        return DecisionsChat(cfg, require_model=require_model)
    raise ProviderError(f"unknown provider {cfg.provider!r}; choose one of {', '.join(CHAT_PROVIDERS)}")
