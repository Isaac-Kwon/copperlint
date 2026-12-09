"""MCP over Streamable HTTP, JSON replies only, on the daemon's ``/mcp`` route.

The daemon server has already checked Host, Origin and the bearer token (cookies are ignored for this
route). This module does JSON-RPC framing, MCP sessions (``Mcp-Session-Id``), protocol version
negotiation, per-session serialisation and rate limits, and dispatches ``tools/call`` to ``tools.py``.

Stage tool sets (the user setting ``mcp.stage_profiles``, fixed per connection when it initializes): ``off``
lists every tool; ``connect`` lists the profile a client asks for (``/mcp?profile=planner`` or the
``Copperlint-Profile`` header; default ``all``); ``dynamic`` also lets a client that asks for none follow its
board's flow stage. A call outside the listed set is refused with a plain error. When the stage changes, the
next answer to a client that accepts event streams is a short stream: ``notifications/tools/list_changed``,
then the answer (no stream stays open; a client that accepts only JSON sees the new list at its next
tools/list).
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import Daemon
from copperlint.daemon.wire import Request, Response, dumps
from copperlint.mcp import prompts, schemas
from copperlint.mcp.paging import dumps as text_dumps
from copperlint.mcp.tools import McpSession, ToolEnv, call_tool

JsonDict = dict[str, Any]

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18")
SESSION_HEADER = "Mcp-Session-Id"
VERSION_HEADER = "MCP-Protocol-Version"
PROFILE_HEADER = "Copperlint-Profile"
PROFILE_PARAM = "profile"
STAGE_TTL_S = 3.0
"""A connection that follows the flow stage reads the stage again after this long (a refusal always does)."""
INSTRUCTIONS_MAX = 2000
"""Longest server instructions sent (some clients cut longer ones)."""
LIST_CHANGED: Final = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
SESSION_IDLE_S = 2 * 3600.0
MAX_MCP_SESSIONS = 8
MAX_QUEUED = 4
QUEUE_WAIT_S = 30.0

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
CANCELLED = -32800
TOO_MANY_SESSIONS = -32000

INSTRUCTIONS = (
    "copperlint lints PCB placement in KiCad; you fix it in small undoable steps.\n"
    "Start: list_sessions, else open_session {mode:offline, board_path, intent_path?} (never writes the "
    "board; export_copy saves a copy).\n"
    "Loop: get_lint_report (fixable first; rules in inactive_rules or unjudged did NOT judge), "
    "apply_actions dry_run:true (preview), apply_actions with expected_state_hash, repeat. Outside a "
    "transaction each apply commits alone; transaction begin/commit groups steps.\n"
    'Example: apply_actions {"expected_state_hash":"sha256:..","actions":[{"tool":"place_adjacent","args":'
    '{"ref":"C3","target_ref":"U1","target_pin":"20"}}]}. Fix entries without executable:false can be '
    "passed unchanged, or use apply_fix. A crystal moves with its load caps in one call; "
    "get_facts decap_serves names the pin a decap serves.\n"
    "Done: HARD is 0 (or not above the start when the rest needs routing) and no fixable SOFT finding "
    "remains above 1.0 cost, or two previews in a row show improves:false.\n"
    "mm and degrees, KiCad board coordinates (vias too). Ambiguous refs fail (use id). Locked and held "
    "parts never move. A refused apply (would_raise_hard, bad action) changed nothing. No flips or "
    "routing. Limits: 240 calls/min, 50 steps/transaction, 1000/session.\n"
    "Jobs: get_job {job, wait_s:60} waits for a change, never poll in a loop; cancel_job stops a placer; "
    "run_placer without mode picks scratch or improve. Big board: get_lint_report view:summary first.\n"
    "Planner (datasheet limits): get_planner_context kind=parts (fetching is off: "
    "a person runs `copperlint documents add FILE --mpn PART`), suggestions (proposer drafts), "
    "unknowns, kinds, document (pages or find), verify. propose_intent writes only status:proposed "
    "entries; limits and constraints must cite {doc, page, quote}: quote verbatim from that page, "
    "with the number. Approved entries never change; a person approves.\n"
    "Prompts: zero_to_placing, plan_board, assemble_board, place_board."
)


def rpc_result(req_id: Any, result: Any) -> JsonDict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def rpc_error(req_id: Any, code: int, message: str) -> JsonDict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _header(req: Request, name: str) -> str | None:
    v = req.headers.get(name)
    if v is not None:
        return v
    low = name.lower()
    for k, val in req.headers.items():
        if k.lower() == low:
            return val
    return None


def _accepts_sse(accept: str | None) -> bool:
    return any(p.split(";")[0].strip().lower() == "text/event-stream" for p in (accept or "").split(","))


def _accepts_json(accept: str | None) -> bool:
    if not accept or not accept.strip():
        return True
    for part in accept.split(","):
        media = part.split(";")[0].strip().lower()
        if media in ("application/json", "*/*", "application/*"):
            return True
    return False


@dataclass
class _Ticket:
    request_id: Any
    cancelled: bool = False


@dataclass
class _Gate:
    """FIFO serialisation of the calls of one MCP session: one running, up to ``max_queued`` waiting."""

    max_queued: int
    wait_s: float
    cond: threading.Condition = field(default_factory=threading.Condition)
    queue: list[_Ticket] = field(default_factory=lambda: [])

    def enter(self, ticket: _Ticket) -> None:
        with self.cond:
            if len(self.queue) >= self.max_queued + 1:
                raise ServiceError(
                    "rate_limited",
                    "too many calls queued in this MCP session",
                    details={"retry_after_s": 1},
                    hint="wait for earlier calls to finish",
                )
            self.queue.append(ticket)
            deadline = time.monotonic() + self.wait_s
            while self.queue[0] is not ticket and not ticket.cancelled:
                left = deadline - time.monotonic()
                if left <= 0:
                    self.queue.remove(ticket)
                    self.cond.notify_all()
                    raise ServiceError(
                        "rate_limited", "the call waited too long behind others", details={"retry_after_s": 5}
                    )
                self.cond.wait(left)
            if ticket.cancelled:
                self.queue.remove(ticket)
                self.cond.notify_all()
                raise _Cancelled

    def leave(self, ticket: _Ticket) -> None:
        with self.cond:
            if ticket in self.queue:
                self.queue.remove(ticket)
            self.cond.notify_all()

    def cancel(self, request_id: Any) -> None:
        with self.cond:
            # a queued call is dropped; the running call (first) is not interrupted, but a long wait
            # inside it (get_job wait_s) sees the flag and returns
            for t in self.queue:
                if t.request_id == request_id:
                    t.cancelled = True
            self.cond.notify_all()

    def should_yield(self, ticket: _Ticket) -> bool:
        """True when the running call should stop waiting: it was cancelled, or another call is queued."""
        with self.cond:
            return ticket.cancelled or len(self.queue) > 1


ACTOR_PREFIX_MAX: Final = 24
"""Longest readable part of an agent actor taken from the client's name."""
_ACTOR_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
_RESERVED_PREFIXES: Final = ("chat",)
"""``agent:chat-*`` is the daemon's own chat sessions (they may answer with the default policy)."""


def agent_actor(client_name: Any, suffix: str | None = None) -> str:
    """The actor of one MCP connection: ``agent:<name>-<random>`` with ``<name>`` from the client's
    ``clientInfo.name`` (lower case, only ``[a-z0-9-]``, at most ``ACTOR_PREFIX_MAX`` characters), or
    ``agent:<random>`` when the name gives nothing usable. The random part keeps two connections of one
    client apart, and the session id (a credential) stays out of plan files and logs. It never starts with
    ``agent:chat-`` (reserved) and never with ``human:``."""
    rand = suffix if suffix is not None else secrets.token_hex(4)
    prefix = ""
    if isinstance(client_name, str):
        text = "".join(c if c in _ACTOR_CHARS else "-" for c in client_name[:200].lower())
        prefix = re.sub(r"-+", "-", text).strip("-")[:ACTOR_PREFIX_MAX].strip("-")
    if any(prefix == p or prefix.startswith(f"{p}-") for p in _RESERVED_PREFIXES):
        prefix = ""
    return f"agent:{prefix}-{rand}" if prefix else f"agent:{rand}"


class _Cancelled(Exception):
    pass


class McpEndpoint:
    """Callable ``Request -> Response`` for the daemon server's ``mcp_handler``."""

    def __init__(
        self,
        daemon: Daemon,
        *,
        clock: Callable[[], float] | None = None,
        queue_wait_s: float = QUEUE_WAIT_S,
        max_queued: int = MAX_QUEUED,
        session_idle_s: float = SESSION_IDLE_S,
        max_sessions: int = MAX_MCP_SESSIONS,
    ) -> None:
        self.daemon = daemon
        self.clock = clock or daemon.clock
        self.env = ToolEnv(daemon)
        self.queue_wait_s = queue_wait_s
        self.max_queued = max_queued
        self.session_idle_s = session_idle_s
        self.max_sessions = max_sessions
        self._lock = threading.RLock()
        self._sessions: dict[str, McpSession] = {}
        self._gates: dict[str, _Gate] = {}
        self.actor_suffix: Callable[[], str] = lambda: secrets.token_hex(4)
        """The random part of a connection's actor (tests replace it)."""
        self._ignored_profile_logged = False

    # ---- HTTP entry
    def __call__(self, req: Request) -> Response:
        try:
            self._reap()
            if req.method == "GET":
                raise ServiceError(
                    "method_not_allowed",
                    "no server-initiated stream; use POST",
                    headers=[("Allow", "POST, DELETE")],
                )
            if req.method == "DELETE":
                return self._delete(req)
            return self._post(req)
        except _RpcFault as fault:
            return Response(fault.http_status, dumps(fault.rpc))
        except ServiceError as exc:
            return Response.error(exc)

    def session_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._sessions)

    # ---- POST
    def _post(self, req: Request) -> Response:
        if not _accepts_json(_header(req, "Accept")):
            raise ServiceError("not_acceptable", "Accept must allow application/json")
        try:
            msg = json.loads(req.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._rpc(400, rpc_error(None, PARSE_ERROR, "parse error: body is not valid JSON"))
        if isinstance(msg, list):
            return self._rpc(400, rpc_error(None, INVALID_REQUEST, "batching not supported"))
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":  # pyright: ignore[reportUnknownMemberType]
            return self._rpc(400, rpc_error(None, INVALID_REQUEST, "not a JSON-RPC 2.0 message"))
        m: JsonDict = msg  # pyright: ignore[reportUnknownVariableType]
        method = m.get("method")
        if method is None:
            if "id" in m and ("result" in m or "error" in m):  # a response from the client
                return Response(202, b"")
            return self._rpc(400, rpc_error(m.get("id"), INVALID_REQUEST, "missing method"))
        if not isinstance(method, str):
            return self._rpc(400, rpc_error(m.get("id"), INVALID_REQUEST, "method must be a string"))
        is_request = "id" in m
        req_id = m.get("id")
        if is_request and (isinstance(req_id, bool) or not isinstance(req_id, (int, str))):
            return self._rpc(400, rpc_error(None, INVALID_REQUEST, "id must be a string or an integer"))
        params = m.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._rpc(
                400 if not is_request else 200, rpc_error(req_id, INVALID_PARAMS, "params must be an object")
            )

        if method == "initialize":
            if not is_request:
                return self._rpc(400, rpc_error(None, INVALID_REQUEST, "initialize must be a request"))
            profile = _query_or_header(req, PROFILE_PARAM, PROFILE_HEADER)
            if profile is not None and profile not in schemas.PROFILE_NAMES:
                return self._rpc(
                    400,
                    rpc_error(
                        req_id,
                        INVALID_PARAMS,
                        f"unknown profile {profile[:40]!r}; profiles: {', '.join(schemas.PROFILE_NAMES)}",
                    ),
                )
            return self._initialize(req_id, params, profile)  # pyright: ignore[reportUnknownArgumentType]

        ms = self._require_session(req, req_id if is_request else None)
        if not is_request:
            return self._notification(ms, method, params)  # pyright: ignore[reportUnknownArgumentType]
        if method == "tools/list":
            names, _ = self.tools_for(ms)
            ms.announced = names
            tools = schemas.tool_list(self.daemon.config.mcp_structured_content, names)
            return self._rpc(200, rpc_result(req_id, {"tools": tools}))
        if method == "ping":
            resp = self._rpc(200, rpc_result(req_id, {}))
        elif method == "tools/call":
            resp = self._tools_call(ms, req_id, params)  # pyright: ignore[reportUnknownArgumentType]
        elif method == "prompts/list":
            resp = self._rpc(200, rpc_result(req_id, {"prompts": prompts.prompt_list()}))
        elif method == "prompts/get":
            resp = self._prompts_get(req_id, params)  # pyright: ignore[reportUnknownArgumentType]
        else:
            resp = self._rpc(200, rpc_error(req_id, METHOD_NOT_FOUND, f"method not found: {method}"))
        return self._with_list_changed(req, ms, resp)

    @staticmethod
    def _rpc(status: int, doc: JsonDict, headers: list[tuple[str, str]] | None = None) -> Response:
        return Response(status, dumps(doc), headers=headers or [])

    # ---- sessions
    def _initialize(self, req_id: Any, params: JsonDict, profile: str | None = None) -> Response:
        wanted = params.get("protocolVersion")
        if not isinstance(wanted, str):
            return self._rpc(200, rpc_error(req_id, INVALID_PARAMS, "protocolVersion is required"))
        version = wanted if wanted in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        now = self.clock()
        with self._lock:
            if len(self._sessions) >= self.max_sessions:
                victim = self._eviction_candidate()
                if victim is None:
                    return self._rpc(503, rpc_error(req_id, TOO_MANY_SESSIONS, "too many MCP sessions"))
                self._end(victim)
            sid = secrets.token_urlsafe(24)
            client = params.get("clientInfo")
            name = client.get("name") if isinstance(client, dict) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            live = {m.actor_name for m in self._sessions.values()}
            actor = agent_actor(name, self.actor_suffix())
            for _ in range(8):  # two live connections never share an actor
                if actor not in live:
                    break
                actor = agent_actor(name, self.actor_suffix())
            else:
                actor = agent_actor(name, secrets.token_hex(8))  # (never the session id: a credential)
            ms = McpSession(sid, version, created=now, last_used=now, actor_name=actor)
            ms.profile_mode = self.daemon.config.mcp_stage_profiles
            ms.profile = profile
            self._sessions[sid] = ms
            self._gates[sid] = _Gate(self.max_queued, self.queue_wait_s)
        if profile is not None and ms.profile_mode == "off" and not self._ignored_profile_logged:
            self._ignored_profile_logged = True
            self.env.logger.info(
                "mcp: a client asked for the %s tool set, but stage tool sets are off (setting "
                "mcp.stage_profiles); every client gets every tool",
                profile,
            )
        ms.announced = self.tools_for(ms)[0]
        self._publish(ms)
        result = {
            "protocolVersion": version,
            "capabilities": {
                "tools": {"listChanged": follows_stage(ms)},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {"name": "copperlint", "version": self.daemon.version},
            "instructions": INSTRUCTIONS + profile_note(ms),
        }
        return self._rpc(200, rpc_result(req_id, result), [(SESSION_HEADER, sid)])

    def _eviction_candidate(self) -> McpSession | None:
        idle = [m for m in self._sessions.values() if not m.explicit_txn]
        if not idle:
            return None
        return min(idle, key=lambda m: (m.last_used, m.id))

    def _require_session(self, req: Request, req_id: Any) -> McpSession:
        sid = _header(req, SESSION_HEADER)
        if not sid:
            raise _RpcFault(400, req_id, INVALID_REQUEST, f"missing {SESSION_HEADER} header")
        with self._lock:
            ms = self._sessions.get(sid)
        if ms is None:
            raise _RpcFault(404, req_id, INVALID_REQUEST, "unknown or expired MCP session; initialize again")
        ver = _header(req, VERSION_HEADER)
        if ver is not None and ver != ms.protocol_version:
            raise _RpcFault(400, req_id, INVALID_REQUEST, f"{VERSION_HEADER} must be {ms.protocol_version}")
        ms.last_used = self.clock()
        return ms

    def _delete(self, req: Request) -> Response:
        sid = _header(req, SESSION_HEADER)
        if not sid:
            return self._rpc(400, rpc_error(None, INVALID_REQUEST, f"missing {SESSION_HEADER} header"))
        with self._lock:
            ms = self._sessions.get(sid)
        if ms is None:
            return self._rpc(404, rpc_error(None, INVALID_REQUEST, "unknown or expired MCP session"))
        self._end(ms)
        return Response(204, b"")

    def _end(self, ms: McpSession) -> None:
        """Forget the session; an open transaction it owns is committed through the HARD gate."""
        with self._lock:
            self._sessions.pop(ms.id, None)
            self._gates.pop(ms.id, None)
        self._commit_open(ms)
        self.daemon.mcp_sessions.remove(ms.id)

    def _commit_open(self, ms: McpSession) -> None:
        for sid in sorted(ms.touched):
            try:
                s = self.daemon.get_session(sid)
                txn = s.info().get("txn")
                if txn and txn.get("owner") == ms.actor:
                    s.commit(ms.actor)
            except Exception:  # noqa: BLE001 - ending a session must not fail
                self.env.logger.warning("mcp session end: could not commit the open transaction of %s", sid)
        ms.explicit_txn = False

    def _reap(self) -> None:
        now = self.clock()
        with self._lock:
            sessions = list(self._sessions.values())
        # Idle open transactions are committed by the board session itself (one owner of that rule);
        # this layer only ends MCP sessions, committing what they still own.
        for ms in sessions:
            if now - ms.last_used > self.session_idle_s:
                self._end(ms)

    def _publish(self, ms: McpSession) -> None:
        self.daemon.mcp_sessions.update(ms.id, ms.accounting(self.clock()))

    # ---- notifications
    def _notification(self, ms: McpSession, method: str, params: JsonDict) -> Response:
        if method == "notifications/initialized":
            ms.initialized = True
        elif method == "notifications/cancelled":
            gate = self._gates.get(ms.id)
            if gate is not None and "requestId" in params:
                gate.cancel(params["requestId"])
        return Response(202, b"")

    # ---- prompts/get
    def _prompts_get(self, req_id: Any, params: JsonDict) -> Response:
        name = params.get("name")
        args = params.get("arguments")
        if not isinstance(name, str):
            return self._rpc(200, rpc_error(req_id, INVALID_PARAMS, "name is required"))
        if args is not None and not isinstance(args, dict):
            return self._rpc(200, rpc_error(req_id, INVALID_PARAMS, "arguments must be an object"))
        try:
            result = prompts.get_prompt(name, args)  # pyright: ignore[reportUnknownArgumentType]
        except prompts.PromptError as exc:
            return self._rpc(200, rpc_error(req_id, INVALID_PARAMS, str(exc)))
        return self._rpc(200, rpc_result(req_id, result))

    # ---- stage tool sets
    def tools_for(self, ms: McpSession, *, fresh: bool = False) -> tuple[tuple[str, ...], str | None]:
        """``(listed tool names, flow stage)`` of a connection; the stage only when the list follows it."""
        if ms.profile_mode == "off":
            return schemas.TOOL_NAMES, None
        if not follows_stage(ms):
            return schemas.profile_tools(ms.profile or "all"), None
        known, stage = self._stage(ms, fresh)
        if not known:
            return schemas.TOOL_NAMES, None  # no board yet: nothing to narrow by
        return schemas.profile_tools(*schemas.stage_profiles(stage)), stage

    def _stage(self, ms: McpSession, fresh: bool) -> tuple[bool, str | None]:
        """``(known, current flow stage)`` of the connection's board: its last one, else the only one."""
        sid = ms.last_board
        if sid is None:
            ids = self.daemon.session_ids()
            sid = ids[0] if len(ids) == 1 else None
        if sid is None:
            return False, None
        now = self.clock()
        seen = ms.stage_seen
        if not fresh and seen is not None and seen[0] == sid and now - seen[1] < STAGE_TTL_S:
            return True, seen[2]
        try:
            current = self.daemon.get_session(sid).flow().get("current")
        except Exception:  # noqa: BLE001 - a report session or a closed board has no stage
            return False, None
        stage = current if isinstance(current, str) else None
        ms.stage_seen = (sid, now, stage)
        return True, stage

    def _refusal(self, ms: McpSession, name: str) -> JsonDict | None:
        """The error result of a call outside the connection's tool set, or ``None`` when it may run."""
        names, stage = self.tools_for(ms)
        if schemas.in_tools(name, names):
            return None
        names, stage = self.tools_for(ms, fresh=True)  # the stage may have moved on since the last look
        if schemas.in_tools(name, names):
            return None
        homes = schemas.profiles_of(name)
        first = homes[0] if homes else "all"
        where = (
            f"the {' and '.join(homes)} tool set{'s' if len(homes) > 1 else ''}" if homes else "no tool set"
        )
        if follows_stage(ms):
            here = (
                f"the tools of the board's flow stage {stage or 'done'} "
                f"({' + '.join(schemas.stage_profiles(stage))}; setting mcp.stage_profiles = dynamic)"
            )
            stages = [s for s, ps in schemas.STAGE_OF_FLOW.items() if set(ps) & set(homes)]
            later = (
                f" It is listed at the stages {', '.join(stages)}; get_flow says where the board stands."
                if stages
                else ""
            )
        else:
            here = f"the {ms.profile or 'all'} tool set (setting mcp.stage_profiles = {ms.profile_mode})"
            later = ""
        message = (
            f"{name} is not in this connection's tools: it has {here}. {name} is in {where}.{later} "
            f"To use it, connect again with profile={first}, or profile=all for every tool."
        )
        hint = (
            f"HTTP: /mcp?profile={first} (or the header {PROFILE_HEADER}: {first}); stdio: "
            f"copperlint mcp-stdio --profile {first}. A person can turn stage tool sets off in the "
            "copperlint window's Settings."
        )
        details: JsonDict = {
            "tool": name,
            "profile": ms.profile,
            "mode": ms.profile_mode,
            "in_profiles": list(homes),
        }
        if stage is not None:
            details["stage"] = stage
        return ServiceError("not_in_profile", message, hint=hint, details=details).to_dict()

    def _with_list_changed(self, req: Request, ms: McpSession, resp: Response) -> Response:
        """The answer, preceded by ``notifications/tools/list_changed`` as a short event stream when the
        connection follows the flow stage, its tool list changed since it was last given, and the client
        accepts event streams. Anything else is answered as it is."""
        if not follows_stage(ms) or resp.status != 200 or not _accepts_sse(_header(req, "Accept")):
            return resp
        names, _ = self.tools_for(ms)
        if names == ms.announced:
            return resp
        ms.announced = names
        body = (
            b"event: message\ndata: "
            + dumps(LIST_CHANGED)
            + b"\n\nevent: message\ndata: "
            + resp.body
            + b"\n\n"
        )
        return Response(
            200,
            body,
            "text/event-stream; charset=utf-8",
            headers=[*resp.headers, ("Cache-Control", "no-store")],
        )

    # ---- tools/call
    def _tools_call(self, ms: McpSession, req_id: Any, params: JsonDict) -> Response:
        name = params.get("name")
        if not isinstance(name, str) or (name not in schemas.BY_NAME and name not in schemas.ALIASES):
            return self._rpc(200, rpc_error(req_id, INVALID_PARAMS, f"unknown tool: {name!r}"))
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return self._rpc(200, rpc_error(req_id, INVALID_PARAMS, "arguments must be an object"))
        args: JsonDict = arguments  # pyright: ignore[reportUnknownVariableType]
        refused = self._refusal(ms, name)
        if refused is not None:
            refusal: JsonDict = {"content": [{"type": "text", "text": text_dumps(refused)}], "isError": True}
            if self.daemon.config.mcp_structured_content:
                refusal["structuredContent"] = refused
            return self._rpc(200, rpc_result(req_id, refusal))
        out, is_error, cancelled = self._run_serialised(ms, req_id, name, args)
        if cancelled:
            return self._rpc(200, rpc_error(req_id, CANCELLED, "request cancelled"))
        text = text_dumps(out)
        result: JsonDict = {"content": [{"type": "text", "text": text}], "isError": is_error}
        if self.daemon.config.mcp_structured_content:
            result["structuredContent"] = out
        op = schemas.operation(name, args)  # counted by operation, as before tools were merged
        with ms.lock:
            ms.tool_calls[op] = ms.tool_calls.get(op, 0) + 1
            ms.chars_in[op] = ms.chars_in.get(op, 0) + len(text_dumps(args))
            ms.chars_out[op] = ms.chars_out.get(op, 0) + len(text)
        self._publish(ms)
        return self._rpc(200, rpc_result(req_id, result))

    def _run_serialised(
        self, ms: McpSession, req_id: Any, name: str, args: JsonDict
    ) -> tuple[JsonDict, bool, bool]:
        now = self.clock()
        limit = self.daemon.config.mcp_calls_per_minute
        with ms.lock:
            while ms.calls and now - ms.calls[0] >= 60.0:
                ms.calls.popleft()
            if len(ms.calls) >= limit:
                wait = max(1, int(60.0 - (now - ms.calls[0])) + 1)
                err = ServiceError(
                    "rate_limited",
                    f"more than {limit} calls per minute",
                    details={"retry_after_s": wait},
                )
                return err.to_dict(), True, False
            ms.calls.append(now)
        gate = self._gates.get(ms.id)
        if gate is None:  # session ended meanwhile
            return ServiceError("unknown_session", "the MCP session ended").to_dict(), True, False
        ticket = _Ticket(req_id)
        try:
            gate.enter(ticket)
        except _Cancelled:
            return {}, False, True
        except ServiceError as exc:
            return exc.to_dict(), True, False
        ms.should_yield = lambda: gate.should_yield(ticket)
        try:
            out, is_error = call_tool(self.env, ms, name, args)
        finally:
            ms.should_yield = None
            gate.leave(ticket)
        return out, is_error, False


def follows_stage(ms: McpSession) -> bool:
    """The connection's tool list follows its board's flow stage (``dynamic``, no profile asked for)."""
    return ms.profile_mode == "dynamic" and ms.profile is None


def profile_note(ms: McpSession) -> str:
    """The line the server instructions get for a connection's tool set ("" for every tool, as asked).
    Short: with it the instructions stay within ``INSTRUCTIONS_MAX`` (clients cut longer ones)."""
    if ms.profile_mode == "off":
        if ms.profile is None:
            return ""
        return f"\nTool set: all (stage tool sets are off; profile={ms.profile} ignored)."
    if follows_stage(ms):
        return "\nTool set: the board's flow stage; it changes with the stage (list_changed)."
    if ms.profile in (None, "all"):
        return ""
    return f"\nTool set: {ms.profile} only; other tools are refused (profile=all: every tool)."


def _query_or_header(req: Request, param: str, header: str) -> str | None:
    vals = req.query.get(param)
    v = vals[0] if vals else _header(req, header)
    return v.strip().lower() if isinstance(v, str) and v.strip() else None


class _RpcFault(ServiceError):
    """A transport-level MCP fault answered with a JSON-RPC error body and an HTTP status."""

    def __init__(self, status: int, req_id: Any, code: int, message: str) -> None:
        super().__init__("bad_request", message, http_status=status)
        self.rpc = rpc_error(req_id, code, message)


__all__ = [
    "INSTRUCTIONS",
    "SUPPORTED_VERSIONS",
    "McpEndpoint",
    "follows_stage",
    "profile_note",
    "rpc_error",
    "rpc_result",
]
