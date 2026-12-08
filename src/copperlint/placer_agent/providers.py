"""Chat providers for the placement loop: OpenAI-compatible chat completions, Anthropic Messages, and a
deterministic mock. HTTP uses the standard library only.

The API key is read from the environment variable whose *name* the user gives; it is sent as a header and is
never written to a log or a file.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

JsonDict = dict[str, Any]

DEFAULT_ENDPOINTS = {
    "openai": "http://127.0.0.1:11434/v1",
    "anthropic": "https://api.anthropic.com",
    "ollama": "http://127.0.0.1:11434",
}
DEFAULT_KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY"}
ANTHROPIC_VERSION = "2023-06-01"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")
PROVIDER_NAMES = ("none", "mock", "openai", "anthropic")


class ProviderError(Exception):
    """The endpoint could not be reached or answered with something unusable."""


@dataclass(slots=True)
class Reply:
    text: str
    input_tokens: int
    output_tokens: int
    request: JsonDict = field(default_factory=lambda: {})
    """What was sent: the endpoint, the JSON body and the header names (never the key)."""


class Provider(Protocol):
    name: str
    model: str
    endpoint: str

    def complete(self, system: str, user: str, max_tokens: int) -> Reply: ...


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4


@dataclass(slots=True)
class ProviderConfig:
    provider: str = "none"
    endpoint: str | None = None
    model: str | None = None
    api_key_env: str | None = None
    timeout_s: float = 120.0
    allow_http: bool = False
    """Allow plain http to a host that is neither this machine nor a Tailscale address (the person
    trusts the network, e.g. a LAN). Off by default."""
    api_key: str = field(default="", repr=False)
    """A key held in memory only (the chat panel); wins over ``api_key_env``. Never logged or written."""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **flags: Any) -> ProviderConfig:
        """Flags (``None`` = not given) win over ``COPPERLINT_AGENT_*`` variables."""
        e = os.environ if env is None else env

        def pick(flag: str, var: str) -> Any:
            v = flags.get(flag)
            return v if v is not None else (e.get(var) or None)

        timeout = flags.get("timeout_s")
        return cls(
            provider=str(pick("provider", "COPPERLINT_AGENT_PROVIDER") or "none"),
            endpoint=pick("endpoint", "COPPERLINT_AGENT_ENDPOINT"),
            model=pick("model", "COPPERLINT_AGENT_MODEL"),
            api_key_env=pick("api_key_env", "COPPERLINT_AGENT_API_KEY_ENV"),
            timeout_s=float(timeout) if timeout is not None else 120.0,
            allow_http=bool(flags.get("allow_http")),
        )


def is_local(endpoint: str) -> bool:
    host = urllib.parse.urlsplit(endpoint).hostname or ""
    return host in ("127.0.0.1", "localhost", "::1")


TAILNET_NETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
"""Tailscale's address ranges: traffic to them runs inside WireGuard, so plain http is encrypted."""


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None


def _in_tailnet(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(addr.version == n.version and addr in n for n in TAILNET_NETS)


def is_tailnet(endpoint: str, resolve: Callable[[str], list[str]] | None = None) -> bool:
    """A Tailscale peer: an address in the tailnet ranges, a MagicDNS name (``*.ts.net``), or a short
    MagicDNS name (one label, e.g. ``gpu-box``) that resolves only to tailnet addresses. Dotted names
    other than ``*.ts.net`` are not looked up."""
    host = (urllib.parse.urlsplit(endpoint).hostname or "").rstrip(".").lower()
    if not host:
        return False
    if host.endswith(".ts.net"):
        return True
    addr = _ip(host)
    if addr is not None:
        return _in_tailnet(addr)
    if "." in host:
        return False

    def lookup(name: str) -> list[str]:
        try:
            return [str(i[4][0]) for i in socket.getaddrinfo(name, None)]
        except OSError:
            return []

    addrs = [a for a in (_ip(x) for x in (resolve or lookup)(host)) if a is not None]
    return bool(addrs) and all(_in_tailnet(a) for a in addrs)


def is_private(endpoint: str) -> bool:
    """A literal private address (LAN, link-local, unique local)."""
    addr = _ip(urllib.parse.urlsplit(endpoint).hostname or "")
    return addr is not None and (addr.is_private or addr.is_link_local) and not addr.is_loopback


def transport(endpoint: str, allow_http: bool = False) -> str:
    """How board data travels: ``local``, ``tailnet``, ``https`` or ``http`` (plain, allowed by the person).
    Raises ``ProviderError`` for an endpoint that may not be used."""
    parts = urllib.parse.urlsplit(endpoint)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ProviderError(f"endpoint must be an http(s) URL, got {endpoint!r}")
    if parts.username or parts.password:
        raise ProviderError("put no credentials in the endpoint URL; name an environment variable instead")
    if is_local(endpoint):
        return "local"
    if is_tailnet(endpoint):
        return "tailnet"
    if parts.scheme == "https":
        return "https"
    if allow_http:
        return "http"
    raise ProviderError(
        f"{parts.hostname} is another machine and the endpoint uses plain http, so board data would travel "
        "unencrypted. Use https, a Tailscale address (100.x.y.z or a *.ts.net name; Tailscale encrypts "
        "it), or allow plain http for this server (the chat's 'Allow plain http' box, agent-place "
        "--allow-http)."
    )


def check_endpoint(endpoint: str, allow_http: bool = False) -> None:
    transport(endpoint, allow_http)


class MockProvider:
    """No network. ``choices`` are replayed in order; without them every turn picks option 0
    (the baseline arm). Once the replies run out it says stop."""

    name = "none"
    model = "none"
    endpoint = ""

    def __init__(self, replies: Sequence[str] | None = None, *, choose: Callable[[str], str] | None = None):
        self.replies = list(replies) if replies is not None else None
        self.choose = choose
        self.calls = 0

    def complete(self, system: str, user: str, max_tokens: int) -> Reply:
        self.calls += 1
        if self.replies is not None:
            text = self.replies.pop(0) if self.replies else '{"choose": "stop"}'
        elif self.choose is not None:
            text = self.choose(user)
        else:
            text = '{"choose": [0]}'
        request = {"provider": "none", "system": system, "user": user, "max_tokens": max_tokens}
        return Reply(text, 0, 0, request)


class _HttpProvider:
    name = ""

    def __init__(self, cfg: ProviderConfig, *, require_model: bool = True) -> None:
        if not cfg.model and require_model:
            raise ProviderError(f"--model is required for provider {self.name}")
        self.model = cfg.model or ""
        self.endpoint = (cfg.endpoint or DEFAULT_ENDPOINTS[self.name]).rstrip("/")
        self.transport = transport(self.endpoint, cfg.allow_http)
        self.timeout_s = cfg.timeout_s
        key_env = cfg.api_key_env or DEFAULT_KEY_ENV.get(self.name)
        self._key = cfg.api_key
        if key_env and not self._key:
            self._key = os.environ.get(key_env, "")
            if not self._key and cfg.api_key_env:
                raise ProviderError(f"environment variable {key_env} (named by --api-key-env) is not set")
        if self.name == "anthropic" and not self._key:
            raise ProviderError(
                "the anthropic provider needs an API key: set ANTHROPIC_API_KEY or --api-key-env"
            )
        handlers: list[urllib.request.BaseHandler] = []
        if self.transport in ("local", "tailnet") or is_private(self.endpoint):
            # loopback, a tailnet peer or a LAN address: a system proxy cannot reach them
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    def _post(self, url: str, headers: dict[str, str], body: JsonDict) -> JsonDict:
        return self._send(url, headers, json.dumps(body).encode("utf-8"))

    def _get(self, url: str, headers: dict[str, str]) -> JsonDict:
        return self._send(url, headers, None)

    def _send(self, url: str, headers: dict[str, str], data: bytes | None) -> JsonDict:
        req = urllib.request.Request(url, data=data, method="GET" if data is None else "POST")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        for k, v in headers.items():
            req.add_header(k, v)
        try:
            with self._opener.open(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read(400).decode("utf-8", "replace")
            raise ProviderError(f"{url}: HTTP {exc.code}: {detail}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ProviderError(f"{url}: {exc}") from None
        try:
            doc = json.loads(raw)
        except ValueError:
            raise ProviderError(f"{url}: the reply is not JSON") from None
        if not isinstance(doc, dict):
            raise ProviderError(f"{url}: unexpected reply")
        return doc  # pyright: ignore[reportUnknownVariableType]


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


class OpenAICompatProvider(_HttpProvider):
    """``POST {endpoint}/chat/completions``: OpenAI, Ollama, LM Studio, vLLM and other compatible servers."""

    name = "openai"

    def complete(self, system: str, user: str, max_tokens: int) -> Reply:
        url = (
            self.endpoint
            if self.endpoint.endswith("/chat/completions")
            else self.endpoint + "/chat/completions"
        )
        body: JsonDict = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        doc = self._post(url, headers, body)
        try:
            text = doc["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError(f"{url}: the reply has no choices[0].message.content") from None
        usage: JsonDict = doc["usage"] if isinstance(doc.get("usage"), dict) else {}
        req = {"url": url, "headers": sorted(["Content-Type", "Accept", *headers]), "body": body}
        return Reply(
            str(text or ""),
            _int(usage.get("prompt_tokens")) or estimate_tokens(system + user),
            _int(usage.get("completion_tokens")) or estimate_tokens(str(text or "")),
            req,
        )


class AnthropicProvider(_HttpProvider):
    """``POST {endpoint}/v1/messages`` (Anthropic Messages API)."""

    name = "anthropic"

    def complete(self, system: str, user: str, max_tokens: int) -> Reply:
        url = self.endpoint if self.endpoint.endswith("/messages") else self.endpoint + "/v1/messages"
        body: JsonDict = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        headers = {"x-api-key": self._key, "anthropic-version": ANTHROPIC_VERSION}
        doc = self._post(url, headers, body)
        blocks = doc.get("content")
        if not isinstance(blocks, list):
            raise ProviderError(f"{url}: the reply has no content blocks")
        text = "".join(
            str(b.get("text", ""))
            for b in blocks  # pyright: ignore[reportUnknownVariableType]
            if isinstance(b, dict) and b.get("type") == "text"
        )
        usage: JsonDict = doc["usage"] if isinstance(doc.get("usage"), dict) else {}
        req = {"url": url, "headers": sorted(["Content-Type", "Accept", *headers]), "body": body}
        return Reply(
            text,
            _int(usage.get("input_tokens")) or estimate_tokens(system + user),
            _int(usage.get("output_tokens")) or estimate_tokens(text),
            req,
        )


def build_provider(cfg: ProviderConfig) -> Provider:
    if cfg.provider in ("none", "mock"):
        return MockProvider()
    if cfg.provider == "openai":
        return OpenAICompatProvider(cfg)
    if cfg.provider == "anthropic":
        return AnthropicProvider(cfg)
    raise ProviderError(f"unknown provider {cfg.provider!r}; choose one of {', '.join(PROVIDER_NAMES)}")
