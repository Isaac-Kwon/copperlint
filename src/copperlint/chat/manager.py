"""Chat sessions for the copperlint window: a model the person picked (Ollama, an OpenAI-compatible server,
the Claude API) talks with them and works on one board session through the copperlint MCP tools.

The model calls the same tool handlers an MCP client does (``copperlint.mcp.tools.call_tool``) under its
own MCP session ``chat-cN`` (actor ``agent:chat-cN``), so every agent rule holds: the pause button and
escalation stop its writes, step budgets apply, an apply that would raise HARD is refused, locked and held
parts never move, every step is one KiCad undo entry, and closing a chat commits its open transaction
through the HARD gate. The chat is bound to its board session: the ``session`` argument is filled in and
cannot be changed by the model.

Board data goes only to the endpoint the person configured. The last requests are kept in memory and
can be read back (``sent``); the API key is never part of them.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from copperlint.chat.providers import (
    CHAT_PROVIDERS,
    DEFAULT_NUM_CTX,
    ChatProvider,
    ChatReply,
    build_chat_provider,
)
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import Daemon
from copperlint.mcp import prompts, schemas
from copperlint.mcp.protocol import INSTRUCTIONS
from copperlint.mcp.tools import McpSession, ToolEnv, call_tool
from copperlint.placer_agent.providers import ProviderConfig, ProviderError, estimate_tokens

JsonDict = dict[str, Any]
ProviderFactory = Callable[[ProviderConfig, int, bool], ChatProvider]

MAX_CHATS = 16
MAX_TEXT = 8000
MAX_INSTRUCTIONS = 4000
SENT_KEEP = 30
REPLY_TOKENS = 4096
LIST_TIMEOUT_S = 15.0
ROLES = ("placer", "planner", "flow", "ask")

READ_TOOLS = (
    "get_board_summary",
    "get_lint_report",
    "get_violation",
    "get_components",
    "get_facts",
    "get_flow",
    "get_job",
    "preview_actions",
    "select_in_kicad",
)
ROLE_TOOLS: dict[str, tuple[str, ...]] = {
    "ask": READ_TOOLS,
    "placer": (
        *READ_TOOLS,
        "apply_actions",
        "apply_fix",
        "begin",
        "commit",
        "rollback",
        "revert_to",
        "run_placer",
        "cancel_job",
        "run_drc",
        "render_overlays",
        "clear_overlays",
    ),
    "planner": (*READ_TOOLS, "get_planner_context", "propose_intent"),
    "flow": tuple(n for n in schemas.TOOL_NAMES if n not in ("list_sessions", "open_session")),
}
HIDDEN_ARGS = ("session", "allow_hard_increase")
"""Never offered to the chat model: the session is fixed, and a chat never asks to raise HARD."""


@dataclass(frozen=True)
class Budgets:
    rounds: int = 30
    """Model requests per message of the person."""
    tool_calls: int = 60
    wall_s: float = 1200.0
    context_tokens: int = 0
    """Estimated tokens the conversation may take; 0 = from the provider (Ollama: num_ctx)."""


@dataclass
class ChatSettings:
    provider: str
    model: str
    endpoint: str | None = None
    api_key: str = field(default="", repr=False)
    api_key_env: str | None = None
    role: str = "placer"
    instructions: str = ""
    num_ctx: int = DEFAULT_NUM_CTX
    timeout_s: float = 300.0
    allow_http: bool = False

    def provider_config(self) -> ProviderConfig:
        return ProviderConfig(
            provider=self.provider,
            endpoint=self.endpoint or None,
            model=self.model or None,
            api_key_env=self.api_key_env or None,
            timeout_s=self.timeout_s,
            allow_http=self.allow_http,
            api_key=self.api_key,
        )

    @staticmethod
    def parse(doc: Mapping[str, Any], *, need_model: bool = True) -> ChatSettings:
        def text(key: str, limit: int, default: str = "") -> str:
            v = doc.get(key, default)
            if v is None:
                return default
            if not isinstance(v, str) or len(v) > limit or "\x00" in v:
                raise ServiceError(
                    "invalid_arguments", f"{key} must be a string of at most {limit} characters"
                )
            return v.strip()

        provider = text("provider", 32)
        if provider not in CHAT_PROVIDERS:
            raise ServiceError("invalid_arguments", f"provider must be one of {', '.join(CHAT_PROVIDERS)}")
        model = text("model", 200)
        if need_model and not model:
            raise ServiceError("invalid_arguments", "model is required")
        role = text("role", 16, "placer") or "placer"
        if role not in ROLES:
            raise ServiceError("invalid_arguments", f"role must be one of {', '.join(ROLES)}")
        num_ctx = doc.get("num_ctx", DEFAULT_NUM_CTX)
        if num_ctx is None:
            num_ctx = DEFAULT_NUM_CTX
        if not isinstance(num_ctx, int) or isinstance(num_ctx, bool) or not 2048 <= num_ctx <= 1_048_576:
            raise ServiceError("invalid_arguments", "num_ctx must be an integer from 2048 to 1048576")
        allow_http = doc.get("allow_http", False)
        if not isinstance(allow_http, bool):
            raise ServiceError("invalid_arguments", "allow_http must be true or false")
        key_env = text("api_key_env", 128)
        if key_env and not key_env.replace("_", "").isalnum():
            raise ServiceError("invalid_arguments", "api_key_env must be an environment variable name")
        return ChatSettings(
            provider=provider,
            model=model,
            endpoint=text("endpoint", 512) or None,
            api_key=text("api_key", 512),
            api_key_env=key_env or None,
            role=role,
            instructions=text("instructions", MAX_INSTRUCTIONS),
            num_ctx=num_ctx,
            allow_http=allow_http,
        )


# ---- tools offered to the model --------------------------------------------------------------------


def _inline(node: Any, defs: Mapping[str, Any], depth: int = 0) -> Any:
    """The schema with every ``$ref`` replaced by its definition: small local servers do not follow refs."""
    if depth > 12:
        return {}
    if isinstance(node, dict):
        r = node.get("$ref")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(r, str) and r.startswith("#/$defs/"):
            base = copy.deepcopy(defs[r[len("#/$defs/") :]])
            rest = {k: v for k, v in node.items() if k != "$ref"}  # pyright: ignore[reportUnknownVariableType]
            return _inline({**base, **rest}, defs, depth + 1)
        return {k: _inline(v, defs, depth + 1) for k, v in node.items() if k != "$defs"}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(node, list):
        return [_inline(v, defs, depth + 1) for v in node]  # pyright: ignore[reportUnknownVariableType]
    return node


def tool_specs(role: str) -> list[JsonDict]:
    """``{name, description, parameters}`` for the role's tools, in catalogue order."""
    out: list[JsonDict] = []
    wanted = set(ROLE_TOOLS[role])
    for t in schemas.TOOLS:
        if t.name not in wanted:
            continue
        raw = schemas.input_schema(t.name)
        params: JsonDict = _inline(raw, raw.get("$defs", {}))
        props: JsonDict = params.get("properties", {})
        for k in HIDDEN_ARGS:
            props.pop(k, None)
        if "required" in params:
            params["required"] = [r for r in params["required"] if r not in HIDDEN_ARGS]
            if not params["required"]:
                del params["required"]
        desc = t.description.replace(" without allow_hard_increase", "")
        out.append({"name": t.name, "description": desc, "parameters": params})
    return out


def system_prompt(role: str, sid: str, info: Mapping[str, Any], instructions: str) -> str:
    board = info.get("board") or {}
    name = str(board.get("name") or board.get("path") or "the board")
    mode = str(info.get("mode") or "")
    head = (
        "You are the AI assistant in the copperlint window, talking with the person who designs this PCB. "
        f"Board session {sid} ({mode}): {name}. Every tool already works on this session; never pass a "
        "session argument.\n"
        "Reply in the language the person writes in. Keep replies short: what you looked at, what you "
        "changed, the score (HARD count, HARD mm, SOFT cost) before and after, and what needs the person.\n"
        "You change the board only through the tools. Every change is linted; a change that would raise "
        "HARD is refused, locked and held parts never move, and the person can undo every step in KiCad. "
        "Never invent coordinates, limits or datasheet values you have not read from a tool. When the "
        "person only asks a question, answer it; do not start changing the board unasked.\n"
    )
    if role == "ask":
        body = (
            "You answer questions about the board, its lint report and its parts. You may read, preview "
            "and select parts in KiCad, but you have no tools that change the board."
        )
    else:
        name_of = {"placer": "place_board", "planner": "plan_board", "flow": "zero_to_placing"}[role]
        msgs = prompts.get_prompt(name_of, {"session_id": sid})["messages"]
        body = str(msgs[0]["content"]["text"])
    tail = f"\n\nTool notes (from the copperlint MCP server):\n{INSTRUCTIONS}"
    extra = f"\n\nThe person's standing instructions:\n{instructions}" if instructions else ""
    return head + "\n" + body + tail + extra


# ---- one chat ----------------------------------------------------------------------------------------


@dataclass
class Chat:
    id: str
    session: str
    settings: ChatSettings
    provider: ChatProvider
    ms: McpSession
    created: float
    messages: list[JsonDict] = field(default_factory=lambda: [])
    status: str = "idle"
    """``idle``, ``running`` or ``stopping``."""
    sent: deque[JsonDict] = field(default_factory=lambda: deque(maxlen=SENT_KEEP))
    tokens_in: int = 0
    tokens_out: int = 0
    requests: int = 0
    stop: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    thread: threading.Thread | None = None

    def add(self, msg: JsonDict) -> int:
        with self.lock:
            msg["n"] = len(self.messages)
            self.messages.append(msg)
            return msg["n"]

    def title(self) -> str:
        for m in self.messages:
            if m["role"] == "user":
                return str(m["text"]).splitlines()[0][:60]
        return "New chat"

    def summary(self) -> JsonDict:
        s = self.settings
        return {
            "chat": self.id,
            "session": self.session,
            "title": self.title(),
            "provider": s.provider,
            "model": self.provider.model,
            "endpoint": self.provider.endpoint,
            "local": self.provider.transport == "local",
            "transport": self.provider.transport,
            "role": s.role,
            "num_ctx": s.num_ctx if s.provider == "ollama" else None,
            "status": self.status,
            "messages": len(self.messages),
            "usage": {"in": self.tokens_in, "out": self.tokens_out, "requests": self.requests},
            "tools": list(ROLE_TOOLS[s.role]),
        }


def _short(out: JsonDict) -> str:
    return json.dumps(out, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def fit_context(messages: Sequence[JsonDict], budget_tokens: int, keep_last: int = 6) -> list[JsonDict]:
    """The conversation for the next request: when it is estimated above the budget, the oldest tool
    results are replaced by a short marker (newest ``keep_last`` messages untouched)."""
    out = [m for m in messages if m["role"] in ("user", "assistant", "tool")]

    def total() -> int:
        return sum(estimate_tokens(m.get("text", "")) + 8 for m in out) + sum(
            estimate_tokens(json.dumps(c["args"])) for m in out for c in m.get("calls", [])
        )

    if total() <= budget_tokens:
        return out
    out = [dict(m) for m in out]
    for m in out[: max(0, len(out) - keep_last)]:
        if m["role"] == "tool" and len(m["text"]) > 120:
            m["text"] = '{"dropped":"older tool result removed to fit the context; call the tool again"}'
            if total() <= budget_tokens:
                break
    return out


def explain(provider: ChatProvider, message: str) -> str:
    """A provider error, with the usual cause when Ollama on another machine cannot be reached."""
    low = message.lower()
    unreachable = any(s in low for s in ("refused", "timed out", "unreachable", "10061", "10060"))
    if provider.name == "ollama" and provider.transport != "local" and unreachable:
        return (
            f"{message}. Is Ollama listening for other machines? On that machine set OLLAMA_HOST=0.0.0.0, "
            "restart Ollama, and let port 11434 through its firewall."
        )
    return message


class ChatManager:
    """Every chat of one daemon. Thread safe; turns run on one worker thread per chat."""

    def __init__(
        self,
        daemon: Daemon,
        *,
        provider_factory: ProviderFactory | None = None,
        budgets: Budgets | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.daemon = daemon
        self.env = ToolEnv(daemon)
        self.budgets = budgets or Budgets()
        self.clock = clock
        self._factory: ProviderFactory = provider_factory or (
            lambda cfg, num_ctx, need: build_chat_provider(cfg, num_ctx=num_ctx, require_model=need)
        )
        self._lock = threading.Lock()
        self._chats: dict[str, Chat] = {}
        self._next = 1

    # ---- lookup
    def get(self, cid: str) -> Chat:
        with self._lock:
            chat = self._chats.get(cid)
        if chat is None:
            raise ServiceError("unknown_chat", f"no chat {cid!r}")
        return chat

    def list(self, session: str | None = None) -> list[JsonDict]:
        with self._lock:
            chats = list(self._chats.values())
        return [c.summary() for c in chats if session is None or c.session == session]

    def view(self, cid: str, after: int = 0) -> JsonDict:
        chat = self.get(cid)
        with chat.lock:
            msgs = [dict(m) for m in chat.messages[after:]]
        return {**chat.summary(), "after": after, "items": msgs}

    def sent(self, cid: str) -> JsonDict:
        chat = self.get(cid)
        with chat.lock:
            return {"chat": cid, "requests": list(chat.sent)}

    # ---- provider helpers
    def _provider(self, settings: ChatSettings, need_model: bool) -> ChatProvider:
        try:
            return self._factory(settings.provider_config(), settings.num_ctx, need_model)
        except ProviderError as exc:
            raise ServiceError("provider_error", str(exc)) from None

    def models(self, settings: ChatSettings) -> JsonDict:
        # a listing is quick when the server is there; do not hang the button on a machine that is off
        p = self._provider(
            dataclasses.replace(settings, timeout_s=min(settings.timeout_s, LIST_TIMEOUT_S)), False
        )
        try:
            names = p.list_models()
        except ProviderError as exc:
            raise ServiceError("provider_error", explain(p, str(exc))) from None
        return {"provider": settings.provider, "endpoint": p.endpoint, "models": names}

    # ---- lifecycle
    def create(self, sid: str, settings: ChatSettings) -> JsonDict:
        info = self.daemon.get_session(sid).info()
        if info.get("mode") == "report" and settings.role != "ask":
            settings.role = "ask"  # a saved report cannot change; only questions make sense
        provider = self._provider(settings, True)
        now = self.clock()
        with self._lock:
            if len(self._chats) >= MAX_CHATS:
                idle = sorted(c.id for c in self._chats.values() if c.status == "idle")
                if not idle:
                    raise ServiceError("unavailable", f"{MAX_CHATS} chats are busy; stop one first")
                self._drop(self._chats[idle[0]])
            cid = f"c{self._next}"
            self._next += 1
            ms = McpSession(f"chat-{cid}", "chat", created=now, last_used=now, initialized=True)
            ms.touched.add(sid)
            chat = Chat(cid, sid, settings, provider, ms, now)
            self._chats[cid] = chat
        self.daemon.mcp_sessions.update(ms.id, ms.accounting(now))
        how = {
            "tailnet": " over your Tailscale network (encrypted by Tailscale)",
            "https": " over https",
            "http": " over plain http: unencrypted, readable on the network between",
        }.get(provider.transport)
        if how is not None:
            text = f"Board data in this chat is sent to {provider.endpoint}{how} ({provider.model})."
            chat.add({"role": "notice", "text": text})
        self._emit(chat)
        return self.view(cid)

    def close(self, cid: str) -> JsonDict:
        chat = self.get(cid)
        chat.stop.set()
        if chat.thread is not None:
            chat.thread.join(5.0)
        with self._lock:
            self._drop(chat)
        return {"ok": True, "chat": cid}

    def _drop(self, chat: Chat) -> None:
        """Forget a chat (caller holds ``_lock``); its open transaction is committed through the HARD gate."""
        self._chats.pop(chat.id, None)
        try:
            s = self.daemon.get_session(chat.session)
            txn = s.info().get("txn")
            if txn and txn.get("owner") == chat.ms.actor:
                s.commit(chat.ms.actor)
        except Exception:  # noqa: BLE001 - closing a chat must not fail
            self.env.logger.warning("chat %s: could not commit its open transaction", chat.id)
        self.daemon.mcp_sessions.remove(chat.ms.id)

    def stop(self, cid: str) -> JsonDict:
        chat = self.get(cid)
        if chat.status == "running":
            chat.stop.set()
            chat.status = "stopping"
            self._emit(chat)
        return chat.summary()

    def send(self, cid: str, text: str) -> JsonDict:
        chat = self.get(cid)
        text = text.strip()
        if not text:
            raise ServiceError("invalid_arguments", "text must not be empty")
        if len(text) > MAX_TEXT:
            raise ServiceError("invalid_arguments", f"text must be at most {MAX_TEXT} characters")
        with chat.lock:
            if chat.status != "idle":
                raise ServiceError("chat_busy", "the model is still working; wait or stop it")
            chat.status = "running"
            chat.stop.clear()
        chat.add({"role": "user", "text": text})
        self._emit(chat)
        chat.thread = threading.Thread(
            target=self._turn, args=(chat,), name=f"copperlint-chat-{cid}", daemon=True
        )
        chat.thread.start()
        return chat.summary()

    def wait(self, cid: str, timeout: float = 10.0) -> None:
        """Tests: block until the running turn ends."""
        t = self.get(cid).thread
        if t is not None:
            t.join(timeout)

    # ---- the turn
    def _emit(self, chat: Chat) -> None:
        self.daemon.bus.publish(
            "chat",
            {"chat": chat.id, "status": chat.status, "messages": len(chat.messages)},
            session=chat.session,
        )

    def _budget_tokens(self, chat: Chat) -> int:
        if self.budgets.context_tokens:
            return self.budgets.context_tokens
        if chat.settings.provider == "ollama":
            return max(1024, int(chat.settings.num_ctx * 0.7))
        return 100_000

    def _turn(self, chat: Chat) -> None:
        b = self.budgets
        t0 = self.clock()
        calls_used = 0
        try:
            info = self.daemon.get_session(chat.session).info()
            system = system_prompt(chat.settings.role, chat.session, info, chat.settings.instructions)
            tools = tool_specs(chat.settings.role)
            for _ in range(b.rounds):
                if chat.stop.is_set():
                    chat.add({"role": "notice", "text": "Stopped."})
                    return
                if self.clock() - t0 > b.wall_s:
                    chat.add({"role": "notice", "text": f"Stopped after {b.wall_s:.0f} s (time budget)."})
                    return
                msgs = fit_context(chat.messages, self._budget_tokens(chat))
                try:
                    reply: ChatReply = chat.provider.chat(system, msgs, tools, REPLY_TOKENS)
                except ProviderError as exc:
                    chat.add(
                        {"role": "notice", "error": True, "text": explain(chat.provider, str(exc))[:1200]}
                    )
                    return
                with chat.lock:
                    chat.requests += 1
                    chat.tokens_in += reply.input_tokens
                    chat.tokens_out += reply.output_tokens
                    chat.sent.append({"request": chat.requests, **reply.request})
                calls = [{"id": c.id, "name": c.name, "args": c.args} for c in reply.calls]
                chat.add(
                    {"role": "assistant", "text": reply.text, "thinking": reply.thinking, "calls": calls}
                )
                self._emit(chat)
                if not reply.calls:
                    return
                for c in reply.calls:
                    if chat.stop.is_set():
                        text = _short(ServiceError("stopped", "the person stopped the chat").to_dict())
                        err = True
                    elif calls_used >= b.tool_calls:
                        text = _short(
                            ServiceError(
                                "budget_exhausted",
                                f"{b.tool_calls} tool calls in one reply; answer the person now",
                            ).to_dict()
                        )
                        err = True
                    elif c.bad_args:
                        text = _short(
                            ServiceError(
                                "invalid_arguments", f"arguments must be a JSON object, got {c.bad_args!r}"
                            ).to_dict()
                        )
                        err = True
                    else:
                        calls_used += 1
                        text, err = self._call(chat, c.name, c.args)
                    chat.add({"role": "tool", "id": c.id, "name": c.name, "text": text, "error": err})
                    self._emit(chat)
            chat.add({"role": "notice", "text": f"Stopped after {b.rounds} model requests (budget)."})
        except ServiceError as exc:
            chat.add({"role": "notice", "error": True, "text": exc.message})
        except Exception:  # noqa: BLE001 - a chat must never take the daemon down
            self.env.logger.error("chat %s failed", chat.id, exc_info=True)
            chat.add({"role": "notice", "error": True, "text": "internal error; see the daemon log"})
        finally:
            with chat.lock:
                chat.status = "idle"
            self._emit(chat)

    def _call(self, chat: Chat, name: str, args: JsonDict) -> tuple[str, bool]:
        if name not in ROLE_TOOLS[chat.settings.role]:
            allowed = ", ".join(ROLE_TOOLS[chat.settings.role])
            err = ServiceError("invalid_arguments", f"no tool {name!r} here; tools: {allowed}")
            return _short(err.to_dict()), True
        args = {k: v for k, v in args.items() if k not in HIDDEN_ARGS}
        if "session" in schemas.input_schema(name).get("properties", {}):
            args["session"] = chat.session
        ms = chat.ms
        ms.last_used = self.clock()
        out, is_error = call_tool(self.env, ms, name, args)
        text = _short(out)
        with ms.lock:
            ms.tool_calls[name] = ms.tool_calls.get(name, 0) + 1
            ms.chars_in[name] = ms.chars_in.get(name, 0) + len(_short(args))
            ms.chars_out[name] = ms.chars_out.get(name, 0) + len(text)
        self.daemon.mcp_sessions.update(ms.id, ms.accounting(self.clock()))
        return text, is_error
