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

Model per flow stage (the window setting ``chat.stage_models``): a chat may use another model for each flow
stage. Flow and ask chats follow the board's current stage; planner, placer and assembler chats use the
current stage when it is one of their role's stages, else their role's home stage. Every switch is
announced with the endpoint it sends to.

A decision model (provider ``decisions``) answers only the assembler's steps: other roles refuse it, it may be
the model of the ``assemble`` stage only, and a flow or ask chat at that stage keeps its own model.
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

from copperlint.chat.assembler import AssemblerRun, Host
from copperlint.chat.decisions import NOT_A_CHAT, Decision, DecisionsChat
from copperlint.chat.jobs import (
    CANCELLABLE,
    JOB_KIND,
    JobRecord,
    JobWaiter,
    cancel,
    cancelled_effect,
    cut_view,
    final_text,
    is_final,
    launched_job,
    progress_text,
)
from copperlint.chat.providers import (
    CHAT_PROVIDERS,
    DEFAULT_NUM_CTX,
    ChatProvider,
    ChatReply,
    OllamaChat,
    build_chat_provider,
)
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import Daemon
from copperlint.flow.model import STAGES
from copperlint.mcp import prompts, schemas
from copperlint.mcp.protocol import INSTRUCTIONS
from copperlint.mcp.tools import McpSession, ToolEnv, call_tool
from copperlint.placer_agent.providers import ProviderConfig, ProviderError, estimate_tokens

JsonDict = dict[str, Any]
ProviderFactory = Callable[[ProviderConfig, int, bool], ChatProvider]
ToolCaller = Callable[[ToolEnv, McpSession, str, JsonDict], tuple[JsonDict, bool]]

MAX_CHATS = 16
MAX_TEXT = 8000
MAX_INSTRUCTIONS = 4000
SENT_KEEP = 30
JOB_CAP_RANGE = (10, 600)
DEFAULT_JOB_CAP_S = 120
REPLY_TOKENS = 4096
ASM_REPLY_TOKENS = 512
LIST_TIMEOUT_S = 15.0
ROLES = ("placer", "planner", "flow", "ask", "assembler")
ASM_MIN_NUM_CTX = 4096
ASM_WARN_NUM_CTX = 8192
PLANNER_WARN_NUM_CTX = 32_768
"""Setup warnings (heuristic): below these an assembler step, or an assembly plan, may not fit."""
ASM_TIMEOUT_S = 120.0
ANSWER_MODES = ("choice", "tools")
PLANNER_REVIEW_NOTE = (
    "Never set the assembly review to skipped unless the person says to go on without a review; only a "
    "person marks it reviewed."
)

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
        "get_assembly",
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
    "planner": (
        *READ_TOOLS,
        "get_planner_context",
        "get_pins",
        "get_board_digest",
        "get_project_docs",
        "get_netgraph",
        "propose_intent",
        "get_assembly",
        "propose_assembly",
    ),
    "assembler": (
        "get_assembly",
        "assembly_step",
        "get_job",
        "cancel_job",
        "select_in_kicad",
        "get_board_summary",
    ),
    "flow": tuple(n for n in schemas.OP_NAMES if n not in ("list_sessions", "open_session")),
}
"""What each role may run, by operation (``schemas.operation``: the tool names from before tools were merged,
so a role allowed to preview is not allowed to apply although both are ``apply_actions``)."""
ROLE_PROFILE: dict[str, str | None] = {
    "placer": "placer",
    "planner": "planner",
    "assembler": "assembly",
    "ask": None,
    "flow": None,
}
"""The stage tool set of a role (setting ``chat.stage_tools``): ``None`` for ask (no stage: its read-only
permissions are the limit) and for flow, which takes the tool sets of the board's current flow stage."""
FLOW_STAGE_NOTE = (
    "\n\nYour tools are those of the board's current flow stage (get_flow current). When a stage is done, "
    "the next request offers the tools of the next stage."
)
ROLE_STAGES: dict[str, tuple[str, ...]] = {
    "planner": ("parts", "outline", "fab", "datasheets", "plan", "approve"),
    "assembler": ("assemble",),
    "placer": ("place", "refine", "edges", "check", "signoff"),
}
"""The flow stages whose model a role chat takes while the board is at that stage. A planner chat during
``assemble`` keeps its home stage's model: the assembly plan is not written by the assemble stage's model."""
ROLE_HOME: dict[str, str] = {"planner": "plan", "assembler": "assemble", "placer": "place"}
"""The stage whose model a role chat uses when the board is at a stage of another role."""
STAGE_MODEL_FIELDS = ("provider", "endpoint", "model", "num_ctx", "think", "allow_http", "api_key_env")
"""What one stage entry of ``chat.stage_models`` may hold: no key text is saved, only a variable name."""
HIDDEN_ARGS = ("session", "allow_hard_increase", "source")
"""Never offered to the chat model: the session is fixed, a chat never asks to raise HARD, and only the
harness says who answered a step (``source``)."""


@dataclass(frozen=True)
class Budgets:
    rounds: int = 30
    """Model requests per message of the person."""
    tool_calls: int = 60
    wall_s: float = 1200.0
    context_tokens: int = 0
    """Estimated tokens the conversation may take; 0 = from the provider (Ollama: num_ctx)."""
    job_wall_s: float = 1800.0
    """Seconds one message may spend waiting for jobs (heuristic). Waiting does not count in ``wall_s``."""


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
    job_cap_s: int = DEFAULT_JOB_CAP_S
    """Time cap of a placer run started from this chat (10..600 s)."""
    think: bool | None = None
    """Ollama only. ``False`` asks for no thinking (a thinking model then spends its tokens on the reply);
    ``None`` leaves it to the model."""
    show_default: bool = True
    """Assembler: the step menu marks the default policy's option."""
    answer_mode: str = "choice"
    """Assembler: ``choice`` (a numbered menu, no tool list) or ``tools``."""
    max_steps: int | None = None
    """Assembler: steps per run (1..1000); ``None`` runs to the end."""
    min_confidence: float = 0.0
    """Assembler with a decision model: an answer below this confidence (0..1) is left to the default
    policy."""
    stage_models: bool = True
    """Use the model of the flow stage (setting ``chat.stage_models``) where one is set; off: always this
    chat's own model."""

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
        if provider == "decisions" and role != "assembler":
            raise ServiceError("invalid_arguments", NOT_A_CHAT)
        min_conf = doc.get("min_confidence", 0.0)
        if min_conf is None:
            min_conf = 0.0
        if isinstance(min_conf, bool) or not isinstance(min_conf, int | float) or not 0.0 <= min_conf <= 1.0:
            raise ServiceError("invalid_arguments", "min_confidence must be a number from 0 to 1")
        num_ctx = doc.get("num_ctx", DEFAULT_NUM_CTX)
        if num_ctx is None:
            num_ctx = DEFAULT_NUM_CTX
        if not isinstance(num_ctx, int) or isinstance(num_ctx, bool) or not 2048 <= num_ctx <= 1_048_576:
            raise ServiceError("invalid_arguments", "num_ctx must be an integer from 2048 to 1048576")
        allow_http = doc.get("allow_http", False)
        if not isinstance(allow_http, bool):
            raise ServiceError("invalid_arguments", "allow_http must be true or false")
        job_cap = doc.get("job_cap_s", DEFAULT_JOB_CAP_S)
        if job_cap is None:
            job_cap = DEFAULT_JOB_CAP_S
        if (
            not isinstance(job_cap, int)
            or isinstance(job_cap, bool)
            or not JOB_CAP_RANGE[0] <= job_cap <= JOB_CAP_RANGE[1]
        ):
            raise ServiceError(
                "invalid_arguments",
                f"job_cap_s must be an integer from {JOB_CAP_RANGE[0]} to {JOB_CAP_RANGE[1]}",
            )
        think = doc.get("think")
        if think is not None and not isinstance(think, bool):
            raise ServiceError("invalid_arguments", "think must be true, false or null")
        show_default = doc.get("show_default", True)
        if show_default is None:
            show_default = True
        if not isinstance(show_default, bool):
            raise ServiceError("invalid_arguments", "show_default must be true or false")
        answer_mode = text("answer_mode", 16, "choice") or "choice"
        if answer_mode not in ANSWER_MODES:
            raise ServiceError("invalid_arguments", f"answer_mode must be one of {', '.join(ANSWER_MODES)}")
        if answer_mode == "tools":
            raise ServiceError(
                "invalid_arguments", "answer_mode tools is not available yet; use choice (a numbered menu)"
            )
        max_steps = doc.get("max_steps")
        if max_steps is not None and (
            not isinstance(max_steps, int) or isinstance(max_steps, bool) or not 1 <= max_steps <= 1000
        ):
            raise ServiceError("invalid_arguments", "max_steps must be an integer from 1 to 1000")
        if role == "assembler" and num_ctx < ASM_MIN_NUM_CTX:
            raise ServiceError(
                "invalid_arguments", f"num_ctx must be at least {ASM_MIN_NUM_CTX} for the assembler role"
            )
        key_env = text("api_key_env", 128)
        if key_env and not key_env.replace("_", "").isalnum():
            raise ServiceError("invalid_arguments", "api_key_env must be an environment variable name")
        stage_models = doc.get("stage_models", True)
        if stage_models is None:
            stage_models = True
        if not isinstance(stage_models, bool):
            raise ServiceError("invalid_arguments", "stage_models must be true or false")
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
            job_cap_s=job_cap,
            think=think,
            show_default=show_default,
            answer_mode=answer_mode,
            max_steps=max_steps,
            min_confidence=float(min_conf),
            stage_models=stage_models,
        )


# ---- model per flow stage ----------------------------------------------------------------------------


def parse_stage_models(value: Any) -> dict[str, JsonDict]:
    """Check the setting ``chat.stage_models`` (flow stage -> provider, endpoint, model, ...) and return it
    normalised: only the fields given, stages in flow order. An empty or ``null`` entry is dropped."""
    if not isinstance(value, dict):
        raise ServiceError("invalid_arguments", "chat.stage_models must be an object of flow stage: model")
    table: dict[str, Any] = dict(value)  # pyright: ignore[reportUnknownArgumentType]
    out: dict[str, JsonDict] = {}
    for stage in table:
        if stage not in STAGES:
            raise ServiceError(
                "invalid_arguments",
                f"chat.stage_models: unknown flow stage {stage!r}; stages: {', '.join(STAGES)}",
            )
    for stage in STAGES:
        raw = table.get(stage)
        if raw is None or raw == {}:
            continue
        if not isinstance(raw, dict):
            raise ServiceError("invalid_arguments", f"chat.stage_models.{stage} must be an object")
        entry: dict[str, Any] = dict(raw)  # pyright: ignore[reportUnknownArgumentType]
        if "api_key" in entry:
            raise ServiceError(
                "invalid_arguments",
                f"chat.stage_models.{stage}: an API key is never saved; name an environment variable "
                "(api_key_env), or use the chat's own service, whose key the stage then shares",
            )
        extra = sorted(k for k in entry if k not in STAGE_MODEL_FIELDS)
        if extra:
            raise ServiceError(
                "invalid_arguments",
                f"chat.stage_models.{stage}: unknown fields {', '.join(extra)}; allowed: "
                f"{', '.join(STAGE_MODEL_FIELDS)}",
            )
        if entry.get("provider") == "decisions" and stage != "assemble":
            raise ServiceError(
                "invalid_arguments",
                f"chat.stage_models.{stage}: a decision model can only be the model of the assemble stage",
            )
        try:
            s = ChatSettings.parse(
                {**entry, "role": "assembler"} if entry.get("provider") == "decisions" else entry
            )
        except ServiceError as exc:
            raise ServiceError(exc.code, f"chat.stage_models.{stage}: {exc.message}") from None
        if stage == "assemble" and s.provider == "ollama" and s.num_ctx < ASM_MIN_NUM_CTX:
            raise ServiceError(
                "invalid_arguments",
                f"chat.stage_models.assemble: num_ctx must be at least {ASM_MIN_NUM_CTX} for assembly steps",
            )
        norm: JsonDict = {"provider": s.provider, "model": s.model}
        if s.endpoint:
            norm["endpoint"] = s.endpoint
        if "num_ctx" in entry and entry["num_ctx"] is not None:
            norm["num_ctx"] = s.num_ctx
        if s.think is not None:
            norm["think"] = s.think
        if s.allow_http:
            norm["allow_http"] = True
        if s.api_key_env:
            norm["api_key_env"] = s.api_key_env
        out[stage] = norm
    return out


def stage_of(role: str, current: str | None) -> str | None:
    """The flow stage whose model a chat of ``role`` uses while the board is at ``current`` (``None``: the
    chat's own model)."""
    if role in ROLE_STAGES:
        return current if current in ROLE_STAGES[role] else ROLE_HOME[role]
    return current if current in STAGES else None


def stage_settings(base: ChatSettings, entry: Mapping[str, Any]) -> ChatSettings:
    """The chat's settings with a stage entry's service and model. The key typed for the chat goes along only
    to the same service at the same endpoint; elsewhere the entry's variable, or the service's usual one, is
    read."""
    provider = str(entry["provider"])
    endpoint = entry.get("endpoint") or None
    key_env = entry.get("api_key_env") or None
    same = provider == base.provider and endpoint == (base.endpoint or None)
    return dataclasses.replace(
        base,
        provider=provider,
        model=str(entry["model"]),
        endpoint=endpoint,
        num_ctx=int(entry.get("num_ctx") or DEFAULT_NUM_CTX),
        think=entry.get("think"),
        allow_http=bool(entry.get("allow_http", False)),
        api_key=base.api_key if same else "",
        api_key_env=key_env or (base.api_key_env if same else None),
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


def role_ops(role: str, stage_tools: bool = False, stage: str | None = None) -> frozenset[str]:
    """The operations a role's model may run. With ``stage_tools`` (the setting ``chat.stage_tools``) the
    role's permissions are cut to its stage tool set plus the common tools; the flow role takes the tool
    sets of ``stage``, the board's current flow stage. Without it, every operation the role may run."""
    ops = frozenset(ROLE_TOOLS[role])
    if not stage_tools:
        return ops
    profile = ROLE_PROFILE[role]
    if profile is not None:
        return ops & schemas.profile_ops(profile)
    if role == "flow":
        return ops & schemas.profile_ops(*schemas.stage_profiles(stage))
    return ops


def role_tools(role: str, ops: frozenset[str] | None = None) -> list[str]:
    """The tool names a role's model is offered, in catalogue order: a merged tool when the role may run
    every operation of it, else the old name of each operation it may run (``preview_actions`` for ask).
    ``ops`` narrows the role's operations (``role_ops``)."""
    may = set(ROLE_TOOLS[role]) if ops is None else set(ops)
    out: list[str] = []
    for t in schemas.TOOLS:
        mine = schemas.OPS_OF.get(t.name, (t.name,))
        allowed = [o for o in mine if o in may]
        out += [t.name] if len(allowed) == len(mine) else allowed
    return out


def _description(name: str) -> str:
    if name in schemas.BY_NAME:
        return schemas.BY_NAME[name].description
    alias = schemas.ALIASES[name]
    return alias.description or schemas.BY_NAME[alias.tool].description


def tool_specs(role: str, ops: frozenset[str] | None = None) -> list[JsonDict]:
    """``{name, description, parameters}`` for the role's tools, in catalogue order."""
    out: list[JsonDict] = []
    for name in role_tools(role, ops):
        raw = schemas.input_schema(name)
        params: JsonDict = _inline(raw, raw.get("$defs", {}))
        props: JsonDict = params.get("properties", {})
        for k in HIDDEN_ARGS:
            props.pop(k, None)
        if "required" in params:
            params["required"] = [r for r in params["required"] if r not in HIDDEN_ARGS]
            if not params["required"]:
                del params["required"]
        desc = _description(name).replace(" without allow_hard_increase", "")
        out.append({"name": name, "description": desc, "parameters": params})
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
    elif role == "assembler":
        body = "You answer the steps of the staged assembly plan one at a time; each step is its own message."
    else:
        name_of = {"placer": "place_board", "planner": "plan_board", "flow": "zero_to_placing"}[role]
        msgs = prompts.get_prompt(name_of, {"session_id": sid})["messages"]
        body = str(msgs[0]["content"]["text"])
        if role == "planner":
            body += "\n\n" + PLANNER_REVIEW_NOTE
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
    bytes_out: int = 0
    jobs: dict[str, JobRecord] = field(default_factory=lambda: {})
    """Jobs this chat started, by id."""
    job_wait_s: float = 0.0
    """Seconds the running message has spent waiting for jobs."""
    run: AssemblerRun | None = None
    """The assembler role's run state (``None`` in the other roles)."""
    plan_hash: str | None = None
    """Planner role: the last assembly plan hash this chat read."""
    ops: frozenset[str] = frozenset()
    """The operations the model is offered now (``role_ops``: the role, the setting, the flow stage)."""
    stage: str | None = None
    """Flow role with stage tools: the flow stage the offered tools are for."""
    stage_tools: bool = False
    """The setting ``chat.stage_tools`` was on when the offer was made."""
    stop: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    thread: threading.Thread | None = None
    own: ChatProvider | None = None
    """The provider of the chat's own settings (``provider`` is the one in use now)."""
    eff: ChatSettings | None = None
    """The settings in use now: the chat's own, or those of the stage entry (``model_stage``)."""
    model_stage: str | None = None
    """The flow stage whose model is in use; ``None``: the chat's own model."""
    model_key: str = ""
    """The stage entry in use, as JSON (empty: the chat's own model)."""
    providers: dict[str, ChatProvider] = field(default_factory=lambda: {})
    """Providers of stage entries this chat has used, by entry JSON."""

    def __post_init__(self) -> None:
        if self.own is None:
            self.own = self.provider
        if self.eff is None:
            self.eff = self.settings

    def now(self) -> ChatSettings:
        """The settings of the model in use now."""
        return self.eff or self.settings

    def add(self, msg: JsonDict) -> int:
        with self.lock:
            msg["n"] = len(self.messages)
            self.messages.append(msg)
            return msg["n"]

    def egress(self) -> JsonDict:
        """What this chat has sent to its endpoint so far (every request, not only the last ``SENT_KEEP``)."""
        return {
            "requests": self.requests,
            "bytes": self.bytes_out,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "endpoint": self.provider.endpoint,
            "transport": self.provider.transport,
        }

    def title(self) -> str:
        for m in self.messages:
            if m["role"] == "user":
                return str(m["text"]).splitlines()[0][:60]
        return "New chat"

    def summary(self) -> JsonDict:
        s = self.settings
        e = self.now()
        return {
            "chat": self.id,
            "session": self.session,
            "title": self.title(),
            "provider": e.provider,
            "model": self.provider.model,
            "endpoint": self.provider.endpoint,
            "local": self.provider.transport == "local",
            "transport": self.provider.transport,
            "role": s.role,
            "num_ctx": e.num_ctx if e.provider == "ollama" else None,
            "model_stage": self.model_stage,
            "stage_models": s.stage_models,
            "status": self.status,
            "messages": len(self.messages),
            "usage": {"in": self.tokens_in, "out": self.tokens_out, "requests": self.requests},
            "egress": self.egress(),
            "job_cap_s": s.job_cap_s,
            "think": e.think if e.provider == "ollama" else None,
            "jobs": [
                {"job": r.job, "kind": r.kind, "status": r.view.get("status", "running")}
                for r in list(self.jobs.values())
            ],
            "run": self.run.summary() if self.run is not None else None,
            "settings": {
                "job_cap_s": s.job_cap_s,
                "show_default": s.show_default,
                "answer_mode": s.answer_mode,
                "max_steps": s.max_steps,
                "min_confidence": s.min_confidence,
            },
            "tools": role_tools(s.role, self.ops or None),
            "stage_tools": self.stage_tools,
            "stage": self.stage,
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


def _transport_text(transport: str) -> str | None:
    """How board data travels to an endpoint, for a notice (``None``: it stays on this machine)."""
    return {
        "tailnet": " over your Tailscale network (encrypted by Tailscale)",
        "https": " over https",
        "http": " over plain http: unencrypted, readable on the network between",
    }.get(transport)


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
        tool_caller: ToolCaller = call_tool,
    ) -> None:
        self.daemon = daemon
        self.env = ToolEnv(daemon)
        self._tool_caller = tool_caller
        self.budgets = budgets or Budgets()
        self.clock = clock
        self._factory: ProviderFactory = provider_factory or (
            lambda cfg, num_ctx, need: build_chat_provider(cfg, num_ctx=num_ctx, require_model=need)
        )
        self._lock = threading.Lock()
        self._chats: dict[str, Chat] = {}
        self._next = 1
        self._confirmed_sessions: set[str] = set()
        self._confirmed_endpoints: set[str] = set()
        """Board sessions and endpoints the person has let a chat send to, since the daemon started
        (setting ``chat.confirm_send``)."""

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

    def sent(self, cid: str, step: str | None = None) -> JsonDict:
        chat = self.get(cid)
        with chat.lock:
            rows = [r for r in chat.sent if step is None or r.get("step_id") == step]
            return {"chat": cid, "requests": rows, "egress": chat.egress()}

    # ---- provider helpers
    def _provider(self, settings: ChatSettings, need_model: bool) -> ChatProvider:
        try:
            p = self._factory(settings.provider_config(), settings.num_ctx, need_model)
        except ProviderError as exc:
            raise ServiceError("provider_error", str(exc)) from None
        if isinstance(p, OllamaChat):
            if settings.think is not None:
                p.think = settings.think
            elif settings.role == "assembler":
                p.think = False  # a step answer is short; thinking tokens would eat the reply budget
        return p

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
        if settings.provider == "decisions" and settings.role != "assembler":
            raise ServiceError("invalid_arguments", NOT_A_CHAT)
        if settings.role == "assembler":
            settings.timeout_s = min(settings.timeout_s, ASM_TIMEOUT_S)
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
            self._offer(chat)
            self._use_model(chat, announce=False)  # a bad stage entry refuses the chat before it exists
            if settings.role == "assembler":
                chat.run = self._new_run(chat)
            self._chats[cid] = chat
        self.daemon.mcp_sessions.update(ms.id, ms.accounting(now))
        p = chat.provider
        how = _transport_text(p.transport)
        staged = f"; the model of the stage {chat.model_stage}" if chat.model_stage else ""
        if how is not None:
            text = f"Board data in this chat is sent to {p.endpoint}{how} ({p.model}{staged})."
            chat.add({"role": "notice", "text": text})
        elif chat.model_stage:
            chat.add({"role": "notice", "text": self._model_text(chat)})
        e = chat.now()
        low = e.provider == "ollama"
        if settings.role == "assembler" and low and e.num_ctx < ASM_WARN_NUM_CTX:
            chat.add(
                {
                    "role": "notice",
                    "kind": "warning",
                    "text": f"num_ctx {e.num_ctx} is small; use {ASM_WARN_NUM_CTX} or more.",
                }
            )
        if settings.role == "planner" and low and e.num_ctx < PLANNER_WARN_NUM_CTX:
            chat.add(
                {
                    "role": "notice",
                    "kind": "warning",
                    "text": "An assembly plan for a big board needs a long context. Claude Code, or the "
                    "Claude API here, is the usual planner.",
                }
            )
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

    def cancel_job(self, cid: str, job: str) -> JsonDict:
        """The person cancels a job this chat started (a placer job applies nothing; assembly steps stay)."""
        chat = self.get(cid)
        rec = chat.jobs.get(job)
        if rec is None:
            raise ServiceError("unknown_job", f"{job} is not a job of chat {cid}", http_status=404)
        was_final = rec.final
        view = cancel(self._caller(chat), rec)
        self._show_job(chat, rec)
        if not was_final:
            if view.get("status") == "cancelled":
                chat.add(
                    {"role": "notice", "text": f"You cancelled {job}; {cancelled_effect(rec.kind, view)}."}
                )
            else:
                chat.add(
                    {"role": "notice", "text": f"{job} could not be cancelled: it is {view.get('status')}."}
                )
            self._emit(chat)
        return {"chat": cid, "job": job, "view": view}

    def _needs_confirm(self, chat: Chat) -> bool:
        return (
            chat.session not in self._confirmed_sessions
            or chat.provider.endpoint not in self._confirmed_endpoints
        )

    def _preview(self, chat: Chat, text: str) -> JsonDict:
        """What the send of ``text`` would give the model, built without sending anything."""
        p = chat.provider
        body: JsonDict = {"model": p.model}
        if chat.run is not None:
            body["message"] = text
            body["steps"] = "then one card of the assembly plan per request (board data of that step)"
        else:
            info = self.daemon.get_session(chat.session).info()
            body["system"] = system_prompt(chat.settings.role, chat.session, info, chat.settings.instructions)
            history = [*chat.messages, {"role": "user", "text": text}]
            body["messages"] = fit_context(history, self._budget_tokens(chat))
            body["tools"] = tool_specs(chat.settings.role, self._offer(chat))
        return {"endpoint": p.endpoint, "transport": p.transport, "body": body}

    def send(self, cid: str, text: str, *, confirm: bool = False) -> JsonDict:
        chat = self.get(cid)
        text = text.strip()
        if not text:
            raise ServiceError("invalid_arguments", "text must not be empty")
        if len(text) > MAX_TEXT:
            raise ServiceError("invalid_arguments", f"text must be at most {MAX_TEXT} characters")
        if self.daemon.config.chat_confirm_send and chat.status == "idle":
            if chat.run is None:
                self._use_model(chat)  # ask about the endpoint this message would go to
            if not confirm and self._needs_confirm(chat):
                return {"confirm_required": True, **self._preview(chat, text)}
            self._confirmed_sessions.add(chat.session)
            self._confirmed_endpoints.add(chat.provider.endpoint)
        with chat.lock:
            if chat.status != "idle":
                raise ServiceError("chat_busy", "the model is still working; wait or stop it")
            chat.status = "running"
            chat.stop.clear()
            chat.job_wait_s = 0.0
        chat.add({"role": "user", "text": text})
        self._emit(chat)
        if chat.run is not None:
            self._spawn(chat, lambda: chat.run.start(text) if chat.run else None)
        else:
            chat.thread = threading.Thread(
                target=self._turn, args=(chat,), name=f"copperlint-chat-{cid}", daemon=True
            )
            chat.thread.start()
        return chat.summary()

    # ---- the assembler run
    def _new_run(self, chat: Chat) -> AssemblerRun:
        """The run keeps the model it starts with (the assemble stage's, when one is set)."""
        s = chat.now()

        def ask(system: str, messages: list[JsonDict], step_id: str) -> ChatReply:
            try:
                reply = chat.provider.chat(system, messages, [], ASM_REPLY_TOKENS)
            except ProviderError as exc:
                self._record_sent(chat, None, step_id)
                raise ProviderError(str(exc)) from None
            self._record_sent(chat, reply, step_id)
            return reply

        p = chat.provider
        decide: Callable[[str, str, dict[str, str], str], Decision] | None = None
        if isinstance(p, DecisionsChat):
            dp = p

            def decide_step(instructions: str, state: str, options: dict[str, str], step_id: str) -> Decision:
                try:
                    dec = dp.choose(instructions, state, options)
                except ProviderError as exc:
                    self._record_sent(chat, None, step_id)
                    raise ProviderError(str(exc)) from None
                self._record_sent(chat, dec.reply, step_id)
                return dec

            decide = decide_step

        def wait_job(job: str, own: bool) -> JsonDict:
            rec = chat.jobs.get(job)
            if rec is None:
                rec = JobRecord(job, "assembly", "assembly_step", {"job": job, "status": "running"})
                if own:  # a job somebody else started is waited for, but it is not this chat's to cancel
                    chat.jobs[job] = rec
            self._show_job(chat, rec)
            return self._waiter(chat).wait(rec, own)

        host = Host(
            call=self._caller(chat),
            ask=ask,
            add=chat.add,
            emit=lambda: self._emit(chat),
            wait_job=wait_job,
            stopped=chat.stop.is_set,
            clock=self.clock,
            sleep=self._sleep,
            explain=lambda m: explain(chat.provider, m),
            decide=decide,
        )
        return AssemblerRun(
            host,
            s.num_ctx,
            s.provider == "ollama",
            instructions=s.instructions,
            show_default=s.show_default,
            answer_mode=s.answer_mode,
            max_steps_setting=s.max_steps,
            endpoint=chat.provider.endpoint,
            transport=chat.provider.transport,
            provider_name=s.provider,
            model_name=s.model,
            max_steps=s.max_steps,
            min_confidence=s.min_confidence,
        )

    def _spawn(self, chat: Chat, work: Callable[[], None]) -> None:
        run = chat.run
        assert run is not None

        def body() -> None:
            try:
                work()
            except ServiceError as exc:
                chat.add({"role": "notice", "error": True, "text": exc.message})
                run.state = "stopped"
            except Exception:  # noqa: BLE001 - a chat must never take the daemon down
                self.env.logger.error("chat %s failed", chat.id, exc_info=True)
                chat.add({"role": "notice", "error": True, "text": "internal error; see the daemon log"})
                run.state = "stopped"
            finally:
                with chat.lock:
                    chat.status = "idle"
                self._emit(chat)

        chat.thread = threading.Thread(target=body, name=f"copperlint-chat-{chat.id}", daemon=True)
        chat.thread.start()

    def run_action(self, cid: str, action: str) -> JsonDict:
        """The person's button on an assembler run: ``resume`` (Continue), ``decide`` (let copperlint decide
        this step), ``decide_rest`` (the default policy answers the rest), ``policy`` / ``model`` (hand
        the run to the policy, or give it back to the model), ``refresh`` (the window's answer to the
        waiting card was refused as out of date: show the current card, take no step)."""
        chat = self.get(cid)
        run = chat.run
        if run is None:
            raise ServiceError("invalid_arguments", "this chat has no assembler run")
        if action not in ("resume", "decide", "decide_rest", "policy", "model", "refresh"):
            raise ServiceError(
                "invalid_arguments", "action must be resume, decide, decide_rest, policy, model or refresh"
            )
        if action == "policy":
            run.take_over()
        elif action == "model":
            run.hand_back()
        else:
            with chat.lock:
                if chat.status != "idle":
                    raise ServiceError("chat_busy", "the run is still working; wait or stop it")
                chat.status = "running"
                chat.stop.clear()
                chat.job_wait_s = 0.0
            at_person = run.state == "waiting_person"
            if action == "decide_rest":
                run.take_over()
            self._emit(chat)
            # at a step that waits for a person, "the rest" decides that step too (policy mode is on)
            # instead of reading it again and escalating once more
            decide = action == "decide" or (action == "decide_rest" and at_person)
            self._spawn(
                chat, run.refresh if action == "refresh" else run.decide_step if decide else run.resume
            )
        self._emit(chat)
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

    def _offer(self, chat: Chat) -> frozenset[str]:
        """Set and return the operations the chat's model is offered now (``chat.stage_tools``; for the flow
        role, by the board's current flow stage)."""
        on = self.daemon.config.chat_stage_tools
        stage: str | None = None
        if on and chat.settings.role == "flow":
            try:
                current = self.daemon.get_session(chat.session).flow().get("current")
                stage = current if isinstance(current, str) else None
            except Exception:  # noqa: BLE001 - no stage (a report): the role's own permissions hold
                on = False
        chat.ops = role_ops(chat.settings.role, on, stage)
        chat.stage = stage if on and chat.settings.role == "flow" else None
        chat.stage_tools = on
        return chat.ops

    def _current_stage(self, chat: Chat) -> str | None:
        try:
            current = self.daemon.get_session(chat.session).flow().get("current")
        except Exception:  # noqa: BLE001 - no flow (a report): no stage
            return None
        return current if isinstance(current, str) else None

    def _use_model(self, chat: Chat, *, announce: bool = True) -> None:
        """Point the chat at the model for its stage now (setting ``chat.stage_models``); a switch is
        announced with where board data now goes. A stage entry that cannot be used raises."""
        table: Mapping[str, JsonDict] = (
            self.daemon.config.chat_stage_models if chat.settings.stage_models else {}
        )
        stage = stage_of(chat.settings.role, self._current_stage(chat)) if table else None
        entry = table.get(stage) if stage is not None else None
        if entry is not None and entry.get("provider") == "decisions" and chat.settings.role != "assembler":
            entry = None  # a decision model cannot chat: a flow or ask chat keeps its own model
        key = json.dumps(entry, sort_keys=True) if entry else ""
        if key == chat.model_key:
            return
        if entry is None or stage is None:
            provider, eff, stage = chat.own or chat.provider, chat.settings, None
        else:
            eff = stage_settings(chat.settings, entry)
            provider = chat.providers.get(key)
            if provider is None:
                try:
                    provider = self._provider(eff, True)
                except ServiceError as exc:
                    raise ServiceError(exc.code, f"the model of the stage {stage}: {exc.message}") from None
                chat.providers[key] = provider
        chat.provider, chat.eff, chat.model_key, chat.model_stage = provider, eff, key, stage
        if announce:
            chat.add({"role": "notice", "text": self._model_text(chat)})

    def _model_text(self, chat: Chat) -> str:
        p = chat.provider
        how = _transport_text(p.transport) or " on this machine"
        if chat.model_stage is None:
            return f"This chat now uses its own model {p.model} at {p.endpoint}{how}."
        return f"The stage {chat.model_stage}: this chat now uses {p.model} at {p.endpoint}{how}."

    def _budget_tokens(self, chat: Chat) -> int:
        if self.budgets.context_tokens:
            return self.budgets.context_tokens
        e = chat.now()
        if e.provider == "ollama":
            return max(1024, int(e.num_ctx * 0.7))
        return 100_000

    def _turn(self, chat: Chat) -> None:
        b = self.budgets
        t0 = self.clock()
        calls_used = 0
        try:
            info = self.daemon.get_session(chat.session).info()
            system = system_prompt(chat.settings.role, chat.session, info, chat.settings.instructions)
            for _ in range(b.rounds):
                before = chat.ops
                tools = tool_specs(chat.settings.role, self._offer(chat))
                if chat.settings.role == "flow" and chat.stage_tools and FLOW_STAGE_NOTE not in system:
                    system += FLOW_STAGE_NOTE
                if before and chat.ops != before and chat.settings.role == "flow" and chat.stage_tools:
                    chat.add({"role": "notice", "text": self._offer_text(chat)})
                self._use_model(chat)
                if chat.stop.is_set():
                    self._stopped(chat)
                    return
                if self.clock() - t0 - chat.job_wait_s > b.wall_s:
                    chat.add({"role": "notice", "text": f"Stopped after {b.wall_s:.0f} s (time budget)."})
                    return
                if (
                    self.daemon.config.chat_confirm_send
                    and chat.provider.endpoint not in self._confirmed_endpoints
                ):
                    chat.add(
                        {
                            "role": "notice",
                            "text": f"Stopped before sending to {chat.provider.endpoint}, not used before. "
                            "Send a message to see what would be sent and confirm.",
                        }
                    )
                    return
                msgs = fit_context(chat.messages, self._budget_tokens(chat))
                try:
                    reply: ChatReply = chat.provider.chat(system, msgs, tools, REPLY_TOKENS)
                except ProviderError as exc:
                    self._record_sent(chat, None)
                    chat.add(
                        {"role": "notice", "error": True, "text": explain(chat.provider, str(exc))[:1200]}
                    )
                    return
                self._record_sent(chat, reply)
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

    def _sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def _record_sent(self, chat: Chat, reply: ChatReply | None, step_id: str | None = None) -> None:
        """Every request the provider made for one call goes into the ledger and "what was sent": the
        refused first try of a retry and a request that ended in a provider error count too."""
        drain: Callable[[], list[JsonDict]] | None = getattr(chat.provider, "drain_attempts", None)
        attempts: list[JsonDict] = drain() if callable(drain) else []
        if not attempts and reply is not None:
            attempts = [reply.request]
        with chat.lock:
            for n, req in enumerate(attempts):
                last = n == len(attempts) - 1
                chat.requests += 1
                if reply is not None and last:
                    chat.tokens_in += reply.input_tokens
                    chat.tokens_out += reply.output_tokens
                size = int(req.get("bytes") or 0) or len(json.dumps(req.get("body", {})).encode("utf-8"))
                chat.bytes_out += size
                row: JsonDict = {
                    "request": chat.requests,
                    **req,
                    "bytes": size,
                    "model": chat.provider.model,
                    "endpoint": chat.provider.endpoint,
                    "stage": chat.model_stage,
                }
                if step_id is not None:
                    row["step_id"] = step_id
                chat.sent.append(row)

    def _stopped(self, chat: Chat) -> None:
        """The turn ends because the person pressed Stop: jobs still running are cancelled."""
        call = self._caller(chat)
        notes: list[str] = []
        for rec in list(chat.jobs.values()):
            if not rec.final:
                rec.stopped = True
                cancel(call, rec)
                self._show_job(chat, rec)
            if rec.stopped:
                if rec.view.get("status") == "cancelled":
                    notes.append(f"{rec.job} was cancelled; {cancelled_effect(rec.kind, rec.view)}.")
                elif not rec.final and rec.kind in CANCELLABLE:
                    notes.append(f"{rec.job} still runs and applies its result as one undoable step.")
                elif not rec.final:
                    notes.append(
                        f"{rec.job} still runs; a {rec.kind} job cannot be cancelled and changes nothing."
                    )
                rec.stopped = False
        chat.add({"role": "notice", "text": " ".join(["Stopped.", *notes])})

    def _caller(self, chat: Chat) -> Callable[[str, JsonDict], tuple[JsonDict, bool]]:
        """Tool calls on the chat's own MCP session, as ``_call`` makes them (accounted the same way)."""

        def call(name: str, args: JsonDict) -> tuple[JsonDict, bool]:
            args = dict(args)
            known = name in schemas.BY_NAME or name in schemas.ALIASES
            if known and "session" in schemas.input_schema(name).get("properties", {}):
                args["session"] = chat.session
            ms = chat.ms
            ms.last_used = self.clock()
            out, is_error = self._tool_caller(self.env, ms, name, args)
            op = schemas.operation(name, args)  # counted by operation, as the MCP endpoint does
            with ms.lock:
                ms.tool_calls[op] = ms.tool_calls.get(op, 0) + 1
                ms.chars_in[op] = ms.chars_in.get(op, 0) + len(_short(args))
                ms.chars_out[op] = ms.chars_out.get(op, 0) + len(_short(out))
            self.daemon.mcp_sessions.update(ms.id, ms.accounting(self.clock()))
            return out, is_error

        return call

    def _waiter(self, chat: Chat) -> JobWaiter:
        def left() -> float:
            return self.budgets.job_wall_s - chat.job_wait_s

        def spent(dt: float) -> None:
            chat.job_wait_s += dt

        return JobWaiter(
            self._caller(chat),
            self.clock,
            stopped=chat.stop.is_set,
            progress=lambda rec: self._show_job(chat, rec),
            budget_left=left,
            spent=spent,
        )

    def _show_job(self, chat: Chat, rec: JobRecord) -> None:
        """The person's progress line of a job: one chat item, updated in place after every slice."""
        text = progress_text(rec.job, rec.kind, rec.view)
        with chat.lock:
            if rec.item is not None and rec.item < len(chat.messages):
                chat.messages[rec.item].update(text=text, status=rec.view.get("status"), view=rec.view)
                done = True
            else:
                done = False
        if not done:
            rec.item = chat.add(
                {
                    "role": "notice",
                    "kind": "job",
                    "job": rec.job,
                    "job_kind": rec.kind,
                    "text": text,
                    "status": rec.view.get("status"),
                    "view": rec.view,
                }
            )
        if rec.final and not rec.announced:
            rec.announced = True
            chat.add(
                {
                    "role": "notice",
                    "kind": "job_end",
                    "job": rec.job,
                    "job_kind": rec.kind,
                    "text": final_text(rec.job, rec.kind, rec.view),
                    "status": rec.view.get("status"),
                }
            )
        self._emit(chat)

    def _launch_cap(self, chat: Chat, args: JsonDict) -> tuple[JsonDict, str]:
        """``run_placer`` from a chat: ``time_cap_s`` absent is the chat's cap; above it is lowered to it."""
        cap = chat.settings.job_cap_s
        given = args.get("time_cap_s")
        if given is None:
            return {**args, "time_cap_s": cap}, ""
        if isinstance(given, int) and not isinstance(given, bool) and given > cap:
            return {**args, "time_cap_s": cap}, f"time_cap_s lowered to {cap} by the chat setting"
        return args, ""

    def _offer_text(self, chat: Chat) -> str:
        return (
            f"The flow moved to the stage {chat.stage or 'done'}; the model is now offered "
            f"{len(role_tools(chat.settings.role, chat.ops))} tools for it."
        )

    def _call(self, chat: Chat, name: str, args: JsonDict) -> tuple[str, bool]:
        known = name in schemas.BY_NAME or name in schemas.ALIASES
        op = schemas.operation(name, args)  # the role allows operations: apply_actions dry_run is a preview
        ops = chat.ops or frozenset(ROLE_TOOLS[chat.settings.role])
        if not known or op not in ops:
            allowed = ", ".join(role_tools(chat.settings.role, ops))
            why = ""
            if known and op in ROLE_TOOLS[chat.settings.role]:
                where = " and ".join(schemas.profiles_of(name)) or "another"
                why = (
                    f" ({op} belongs to the {where} stage tools; this chat offers the "
                    f"{ROLE_PROFILE[chat.settings.role] or chat.stage or 'current'} stage's tools, setting "
                    "chat.stage_tools)"
                )
            err = ServiceError("invalid_arguments", f"no tool {op!r} here{why}; tools: {allowed}")
            return _short(err.to_dict()), True
        args = {k: v for k, v in args.items() if k not in HIDDEN_ARGS}
        call = self._caller(chat)
        if name == "get_job" and isinstance(args.get("job"), str) and args["job"] in chat.jobs:
            return self._model_get_job(chat, chat.jobs[args["job"]]), False
        note = ""
        if name == "run_placer":
            args, note = self._launch_cap(chat, args)
        paging = name == "propose_assembly" and "cursor" in args  # reads an earlier call's report only
        if (
            name == "propose_assembly"
            and not paging
            and not args.get("expected_plan_hash")
            and chat.plan_hash
        ):
            args = {**args, "expected_plan_hash": chat.plan_hash}
        out, is_error = call(name, args)
        if not is_error and not paging and name in ("get_assembly", "propose_assembly"):
            if name == "get_assembly":
                h = out.get("plan_hash")
            else:  # a dry run wrote nothing: the plan did not change
                h = out.get("plan_hash_after") if out.get("written") is True else None
            if isinstance(h, str) and h:
                chat.plan_hash = h
        job = None if is_error else launched_job(name, out)
        if job is not None:
            out = self._wait_launched(chat, name, job, args, out)
        if note:
            out["note"] = note
        return _short(out), is_error

    def _wait_launched(self, chat: Chat, tool: str, job: str, args: JsonDict, out: JsonDict) -> JsonDict:
        cap = args.get("time_cap_s")
        rec = JobRecord(
            job,
            JOB_KIND[tool],
            tool,
            {"job": job, "status": "running"},
            cap_s=float(cap) if isinstance(cap, (int, float)) and not isinstance(cap, bool) else None,
        )
        chat.jobs[job] = rec
        self._show_job(chat, rec)
        view = self._waiter(chat).wait(rec)
        if is_final(view):
            return {**out, "job_final": cut_view(view)}
        return {**out, "job_running": cut_view(view)}

    def _model_get_job(self, chat: Chat, rec: JobRecord) -> str:
        """The model asks about a job of this chat: final at once, or the harness waits (no polling)."""
        if rec.final:
            out = {**cut_view(rec.view), "note": "final; the chat already waited for it"}
        else:
            out = cut_view(self._waiter(chat).wait(rec))
        return _short(out)
