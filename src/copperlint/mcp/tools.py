"""The MCP tools: argument validation, calls into the board session service, result shaping.

Every handler takes ``(env, ms, args)`` and returns the output object of its schema, or raises
``ServiceError``. Nothing here touches KiCad, the network or files except path validation; all board work
goes through ``BoardSessionService``. Results are deterministic: no clock values, no random ids.
"""

from __future__ import annotations

import difflib
import functools
import hashlib
import json
import logging
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from copperlint.daemon import docsearch, planner
from copperlint.daemon import projectdocs as pdocs
from copperlint.daemon import readviews as rv
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.security import validate_client_path, validate_export_dest
from copperlint.daemon.service import BoardSessionService, Daemon, SessionSpec
from copperlint.daemon.session_locks import answer_lock
from copperlint.intent.assembly import report as asm_report
from copperlint.intent.entries import LIST_KINDS
from copperlint.intent.found import IGNORE_NOTE, found_placement
from copperlint.mcp import schemas
from copperlint.mcp.paging import (
    BUDGET,
    LruMap,
    decode_cursor,
    encode_cursor,
    filter_hash,
    fit_rows,
    size,
    state_prefix,
)
from copperlint.placing import DEFAULT_TIME_CAP_S

JsonDict = dict[str, Any]
Handler = Callable[["ToolEnv", "McpSession", JsonDict], JsonDict]

HINT_LIMIT = 200
MAX_ACTIONS = 20


# ---- MCP session state and shared environment -------------------------------------------------------

_LOG = logging.getLogger(__name__)


@dataclass
class McpSession:
    """One MCP client session: negotiation result, rate window, step budgets and accounting."""

    id: str
    protocol_version: str
    created: float
    last_used: float
    initialized: bool = False
    calls: deque[float] = field(default_factory=lambda: deque())
    session_steps: int = 0
    txn_steps: int = 0
    explicit_txn: bool = False
    touched: set[str] = field(default_factory=lambda: set())
    tool_calls: dict[str, int] = field(default_factory=lambda: {})
    chars_in: dict[str, int] = field(default_factory=lambda: {})
    chars_out: dict[str, int] = field(default_factory=lambda: {})
    commits: int = 0
    rollbacks: int = 0
    busy_s: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)
    should_yield: Callable[[], bool] | None = None
    """Set while a call runs: true when a long wait should end (a call is queued, or it is cancelled)."""
    actor_name: str | None = None
    """The actor of this connection (``protocol.agent_actor``: ``agent:<client>-<random>``); ``None`` for
    the chat harness's own sessions, whose actor is ``agent:<id>`` (``agent:chat-cN``)."""
    profile_mode: str = "off"
    """``mcp.stage_profiles`` when this connection was made (``off``, ``connect``, ``dynamic``); the chat's
    sessions keep ``off`` (the chat filters by role itself)."""
    profile: str | None = None
    """The stage tool set the client asked for at connection (``schemas.PROFILE_NAMES``), if any."""
    last_board: str | None = None
    """The board session this connection used last (its flow stage picks the tools in ``dynamic``)."""
    announced: tuple[str, ...] | None = None
    """The tool names this client was last given (tools/list or a list_changed notification)."""
    stage_seen: tuple[str, float, str | None] | None = None
    """``(board session, when, flow stage)`` of the last stage lookup (``dynamic``)."""

    @property
    def actor(self) -> str:
        return self.actor_name or f"agent:{self.id}"

    def accounting(self, now: float) -> JsonDict:
        with self.lock:
            return {
                "board_sessions": sorted(self.touched),
                "calls": sum(self.tool_calls.values()),
                "calls_by_tool": dict(sorted(self.tool_calls.items())),
                "chars_in": dict(sorted(self.chars_in.items())),
                "chars_out": dict(sorted(self.chars_out.items())),
                "steps": self.session_steps,
                "commits": self.commits,
                "rollbacks": self.rollbacks,
                "wall_time_s": round(now - self.created, 3),
                "busy_s": round(self.busy_s, 3),
                "protocol_version": self.protocol_version,
            }


class ToolEnv:
    """What the tools share across MCP sessions: the daemon, cursor filter store, seen state hashes."""

    def __init__(self, daemon: Daemon) -> None:
        self.daemon = daemon
        self.config = daemon.config
        self.filters: LruMap[JsonDict] = LruMap(64)
        self.graphs: LruMap[Any] = LruMap(8)
        """Netlist graphs and plan checks by session, board state and query (``get_netgraph`` pages)."""
        self._states: dict[str, LruMap[str]] = {}
        self._lock = threading.Lock()
        self.logger = logging.getLogger(f"copperlint.daemon.{daemon.instance_id}")

    def note_state(self, sid: str, state_hash: str | None) -> None:
        if not state_hash:
            return
        with self._lock:
            lru = self._states.setdefault(sid, LruMap(32))
        lru.put(state_prefix(state_hash), state_hash)

    def full_state(self, sid: str, prefix: str) -> str | None:
        with self._lock:
            lru = self._states.get(sid)
        return lru.get(prefix) if lru else None


# ---- argument validation ---------------------------------------------------------------------------


@functools.cache
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(schemas.input_schema(name))


def _fmt_path(parts: Sequence[Any]) -> str:
    out = ""
    for p in parts:
        if isinstance(p, int):
            out += f"[{p}]"
        else:
            out += f".{p}" if out else str(p)
    return out


def _error_text(err: ValidationError) -> str:
    path = list(err.absolute_path)
    inst: Any = err.instance
    rule: Any = err.validator_value
    schema: Any = err.schema
    if err.validator == "required" and isinstance(inst, dict):
        missing = [k for k in rule if k not in inst]
        return f"{_fmt_path([*path, missing[0]])}: is a required property"
    if err.validator == "additionalProperties" and isinstance(inst, dict):
        known = schema.get("properties", {})
        extra = sorted(k for k in inst if k not in known)
        if extra:
            close = difflib.get_close_matches(extra[0], sorted(known), n=1)
            maybe = f" (did you mean {close[0]!r}?)" if close else ""
            return f"{_fmt_path([*path, extra[0]])}: unknown argument{maybe}"
    where = _fmt_path(path) or "arguments"
    if err.validator == "type" and rule == "array" and not isinstance(inst, list):
        return f"{where}: {err.message}; pass a list, e.g. [{json.dumps(inst)}]"
    if err.validator in ("oneOf", "anyOf") and not path:
        return f"{where}: {_one_of_text(err)}"
    if err.validator in ("maxItems", "minItems") and isinstance(inst, list):  # never echo a long list
        most = "most" if err.validator == "maxItems" else "least"
        return f"{where}: at {most} {rule} items, got {len(inst)}"  # pyright: ignore[reportUnknownArgumentType]
    return f"{where}: {err.message}"


def _one_of_text(err: ValidationError) -> str:
    names: list[str] = []
    branches: Any = err.validator_value
    for sub in branches:
        names.extend(sub.get("required", []))
    return f"exactly one of {', '.join(names)} is required" if names else err.message


def _first_error(errors: Sequence[ValidationError]) -> ValidationError:
    return min(errors, key=lambda e: (_fmt_path(list(e.absolute_path)), e.message))


def _bad_args(message: str) -> ServiceError:
    return ServiceError("invalid_arguments", message)


def _refuse_routing(actions: Any) -> None:
    """A report fix that changes copper is not an action: say so instead of a schema error."""
    if not isinstance(actions, list):
        return
    for i, a in enumerate(actions):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        tool = a.get("tool") if isinstance(a, dict) else None  # pyright: ignore[reportUnknownMemberType]
        if tool in NEEDS_ROUTING:
            raise ServiceError(
                "needs_routing",
                f"actions[{i}].tool {tool!r} changes copper, which placement actions cannot do",
                details={"index": i, "tool": tool},
                hint="route it in KiCad or ask the human; skip fix entries marked executable:false",
            )


def validate_args(name: str, arguments: JsonDict) -> JsonDict:
    if name == "apply_actions":
        _refuse_routing(arguments.get("actions"))
    errors = list(_validator(name).iter_errors(arguments))
    if errors:
        raise _bad_args(_error_text(_first_error(errors)))
    if name == "apply_actions":
        check_actions(arguments["actions"])
    _check_op_args(name, arguments)
    return arguments


def _check_op_args(tool: str, args: JsonDict) -> None:
    """The arguments an operation of a merged tool takes (``schemas.OP_ARGS``): one schema for every
    operation would accept, say, a label on commit."""
    spec = schemas.OP_ARGS.get(schemas.operation(tool, args))
    if spec is None:
        return
    allowed, required = spec
    sel = schemas.SELECTOR[tool]
    what = "violation (one finding)" if sel == "violation" else f"{sel} {args[sel]}"
    for k in sorted(args):
        if k not in ("session", sel, *allowed):
            raise _bad_args(f"{k}: not an argument of {what}")
    for k in required:
        if k not in args:
            raise _bad_args(f"{k}: is a required property of {what}")


def resolve_call(name: str, arguments: JsonDict) -> tuple[str, JsonDict]:
    """``(tool, arguments)`` of a valid call of a tool or of an old name (an alias, see ``schemas.ALIASES``);
    an alias is checked against its own old schema first, so its errors read as before the merge."""
    tool, args = schemas.alias_args(name, arguments)
    if tool != name:
        if tool == "apply_actions":
            _refuse_routing(arguments.get("actions"))
        errors = list(_validator(name).iter_errors(arguments))
        if errors:
            raise _bad_args(_error_text(_first_error(errors)))
    _forbid_reviewed(tool, args)
    validate_args(tool, args)
    return tool, args


@functools.cache
def _action_validator(tool: str) -> Draft202012Validator:
    schema = dict(schemas.ACTION_ARGS[tool])
    schema["$defs"] = schemas.DEFS
    return Draft202012Validator(schema)


def check_actions(actions: Sequence[Mapping[str, Any]]) -> None:
    """Per-tool argument checks of every action; the first problem is reported with its JSON path."""
    for i, action in enumerate(actions):
        tool = action["tool"]
        args = action["args"]
        base = f"actions[{i}].args"
        if tool not in schemas.ACTION_ARGS:
            continue  # not_implemented tools take any object
        errors = list(_action_validator(tool).iter_errors(args))
        if errors:
            err = _first_error(errors)
            text = _error_text(err)
            if text.startswith("arguments"):
                text = base + text[len("arguments") :]
            else:
                text = f"{base}.{text}"
            raise _bad_args(text)
        if tool in ("pack_and_lock_group", "apply_pattern"):
            continue  # who / members or the pattern entry name the parts
        if sum(k in args for k in ("ref", "id")) != 1:
            raise _bad_args(f"{base}: exactly one of ref or id is required")
        pair = schemas.XOR_TARGET.get(tool)
        if pair and sum(k in args for k in pair) != 1:
            raise _bad_args(f"{base}: exactly one of {' or '.join(pair)} is required")


def refuse_unsupported(actions: Sequence[Mapping[str, Any]]) -> None:
    """``flip`` and the placer actions are refused before anything reaches the session."""
    per: list[JsonDict] = []
    for i, a in enumerate(actions):
        t = a["tool"]
        if t in schemas.NOT_IMPLEMENTED_ACTIONS:
            per.append({"index": i, "tool": t, "code": "not_implemented"})
        elif t in schemas.UNSUPPORTED_ACTIONS:
            per.append({"index": i, "tool": t, "code": "flip_unsupported"})
    if per:
        code = str(per[0]["code"])
        msg = (
            "side changes are not available"
            if code == "flip_unsupported"
            else "this action is not available yet"
            if per[0]["tool"] != "run_placer"
            else "run_placer is a tool of its own, not an action"
        )
        raise ServiceError(
            code, f"{msg}: actions[{per[0]['index']}] {per[0]['tool']}", details={"per_action": per}
        )


# ---- shaping helpers -------------------------------------------------------------------------------


def _txn(t: Mapping[str, Any]) -> JsonDict:
    out: JsonDict = {
        "id": int(t.get("id", 0)),
        "state": t.get("state", "open"),
        "steps": int(t.get("steps", 0)),
        "auto": bool(t.get("auto", False)),
    }
    for k in ("hard_before", "hard_after"):
        if t.get(k) is not None:
            out[k] = int(t[k])
    return out


NEEDS_ROUTING: Final = frozenset({"move_via", "widen_track", "reroute_hint", "route_net"})
"""Report fix tools that change copper; no placement action does that."""


def is_fixable(v: Mapping[str, Any]) -> bool:
    """True when at least one fix entry of the violation is a placement action this server runs."""
    return any(f["tool"] in schemas.EXECUTABLE_ACTIONS for f in v.get("fix", []))


def fix_note(tool: str) -> JsonDict:
    """The marks of a fix entry that cannot be passed to preview_actions."""
    if tool in NEEDS_ROUTING:
        return {"executable": False, "needs": "routing"}
    return {"executable": False, "needs": "unavailable"}


def group_of(fix: Mapping[str, Any], groups: Mapping[str, Sequence[str]]) -> list[str] | None:
    """The refs that must move together for ``fix`` (a crystal and its load capacitors), or None."""
    if fix["tool"] != "place_adjacent":
        return None
    ref = fix["args"].get("ref")
    members = groups.get(str(ref)) if ref is not None else None
    return [str(ref), *members] if members else None


def group_actions(fix: Mapping[str, Any], members: Sequence[str]) -> list[JsonDict]:
    """The fix plus one ``place_adjacent`` per load capacitor next to the moved part."""
    ref = str(fix["args"]["ref"])
    out: list[JsonDict] = [{"tool": fix["tool"], "args": dict(fix["args"])}]
    out += [
        {"tool": "place_adjacent", "args": {"ref": cap, "target_ref": ref}}
        for cap in members[1:]
        if cap != fix["args"].get("target_ref")
    ]
    return out


GROUPABLE_RULES: Final = frozenset({"HARD-OUTLINE"})
"""Rules whose findings repeat one fix shape per part, so one preview can repair all of them."""
GROUP_ACTIONS: Final = 20
"""preview_actions takes at most this many actions."""


def group_fixes(rows: Sequence[Mapping[str, Any]]) -> list[JsonDict]:
    """One suggested action set per groupable rule with at least two parts to fix: each part's first
    executable fix entry, in report order, at most ``GROUP_ACTIONS`` (``more`` counts the rest)."""
    by_rule: dict[str, dict[str, JsonDict]] = {}
    for v in rows:
        rule = str(v["rule"])
        if rule not in GROUPABLE_RULES:
            continue
        for f in v.get("fix", []):
            if f["tool"] not in schemas.EXECUTABLE_ACTIONS:
                continue
            ref = str(f["args"].get("ref", ""))
            if ref:
                by_rule.setdefault(rule, {}).setdefault(ref, {"tool": f["tool"], "args": dict(f["args"])})
            break
    out: list[JsonDict] = []
    for rule in sorted(by_rule):
        acts = list(by_rule[rule].values())
        if len(acts) >= 2:
            out.append(
                {
                    "rule": rule,
                    "refs": [a["args"]["ref"] for a in acts[:GROUP_ACTIONS]],
                    "actions": acts[:GROUP_ACTIONS],
                    "more": max(0, len(acts) - GROUP_ACTIONS),
                }
            )
    return out


def compact_violation(
    v: Mapping[str, Any],
    *,
    include_ids: bool = False,
    full: bool = False,
    hint_limit: int = HINT_LIMIT,
    fix_limit: int | None = None,
    groups: Mapping[str, Sequence[str]] | None = None,
) -> JsonDict:
    """Report violation to ``cviolation``; ``full`` adds ``ids`` and ``nets``."""
    out: JsonDict = {
        "id": v["id"],
        "rule": v["rule"],
        "tier": v["tier"],
        "refs": list(v.get("refs", [])),
        "measured": v.get("measured", 0),
        "limit": v.get("limit"),
        "unit": v.get("unit", ""),
    }
    prio = v.get("prio", v.get("priority"))
    if prio:
        out["prio"] = prio
    for k in ("at_mm", "magnitude_mm", "cost", "side", "pins"):
        if v.get(k) is not None:
            out[k] = v[k]
    if v.get("stale_routing"):
        out["stale_routing"] = True
    src = v.get("limit_source")
    if isinstance(src, Mapping):
        out["limit_layer"] = src["layer"]
        if src.get("entry"):
            out["limit_entry"] = src["entry"]
        if full:
            out["limit_source"] = dict(src)
    if include_ids or full:
        out["ids"] = list(v.get("ids", []))
    if full:
        out["nets"] = list(v.get("nets", []))
    truncated = bool(v.get("truncated", False))
    hint = str(v.get("hint", ""))
    if len(hint) > hint_limit:
        hint = hint[: hint_limit - 1] + "…"
        truncated = True
    out["hint"] = hint
    fixes: list[JsonDict] = []
    for f in v.get("fix", []):
        entry: JsonDict = {"tool": f["tool"], "args": f["args"]}
        if f["tool"] not in schemas.EXECUTABLE_ACTIONS:
            entry.update(fix_note(f["tool"]))
        elif groups:
            members = group_of(f, groups)
            if members:
                entry["group"] = members
                out["group"] = members
        fixes.append(entry)
    if fix_limit is not None and len(fixes) > fix_limit:
        fixes = fixes[:fix_limit]
        truncated = True
    out["fix"] = fixes
    out["fixable"] = is_fixable(v)
    if truncated:
        out["truncated"] = True
    return out


def _shape(tool: str, sid: str, raw: Mapping[str, Any], **override: Any) -> JsonDict:
    """Keep only the keys the output schema of the operation ``tool`` declares; set ``session``."""
    props = schemas.output_props(tool)
    out = {k: raw[k] for k in props if k in raw}
    out["session"] = sid
    out.update(override)
    return out


def _natural(s: str) -> list[tuple[int, Any]]:
    return [(0, int(p)) if p.isdigit() else (1, p) for p in re.split(r"(\d+)", s) if p]


def _body(report: Mapping[str, Any]) -> Mapping[str, Any]:
    return report["body"]


def _viol_value(v: Mapping[str, Any]) -> float:
    for k in ("cost", "magnitude_mm", "measured"):
        if v.get(k) is not None:
            return float(v[k])
    return 0.0


# ---- session access and write gates ----------------------------------------------------------------


def _session(env: ToolEnv, ms: McpSession, args: JsonDict) -> BoardSessionService:
    if env.daemon.shutting_down:
        raise ServiceError("shutting_down", "the copperlint daemon is shutting down")
    s = env.daemon.resolve_session(args.get("session"))
    ms.touched.add(s.sid)
    ms.last_board = s.sid
    return s


def _steps_in_txn(ms: McpSession, info: Mapping[str, Any]) -> int:
    txn = info.get("txn")
    n = int(txn.get("steps", 0)) if isinstance(txn, dict) else 0  # pyright: ignore[reportUnknownMemberType]
    return max(n, ms.txn_steps if ms.explicit_txn else 0)


def _not_report(info: Mapping[str, Any]) -> None:
    if info.get("mode") == "report":
        raise ServiceError("read_only", "report sessions are read only")


def _noted(args: Mapping[str, Any]) -> dict[str, str]:
    """``note=`` for the session call, only when the agent gave one (an omitted note changes nothing)."""
    return {"note": str(args["note"])} if args.get("note") else {}


def _write_gate(
    env: ToolEnv,
    ms: McpSession,
    info: Mapping[str, Any],
    *,
    step: bool = False,
    board: BoardSessionService | None = None,
) -> None:
    _not_report(info)
    chars = env.config.agents_limits_max_chars
    if chars > 0 and board is not None:
        with ms.lock:
            used = sum(ms.chars_in.values()) + sum(ms.chars_out.values())
        if used >= chars:
            board.limit_hit(ms.actor, "max_chars", chars)
            raise ServiceError(
                "limit_reached",
                f"this agent used its {chars} tool characters",
                details={"which": "max_chars", "value": chars},
                hint="ask the human to raise the limit",
            )
    agents = info.get("agents") or {}
    if agents.get("escalated"):
        raise ServiceError(
            "escalated",
            "agent writes are stopped after repeated bad steps",
            hint="ask the human to resume the agent",
        )
    if agents.get("paused"):
        raise ServiceError(
            "paused", "the human paused agent writes", hint="ask the human to resume the agent"
        )
    if step:
        cfg = env.config
        if ms.session_steps >= cfg.mcp_max_steps_per_session:
            raise ServiceError(
                "budget_exhausted",
                f"this MCP session used its {cfg.mcp_max_steps_per_session} steps",
                details={"limit": cfg.mcp_max_steps_per_session},
                hint="ask the human to raise the limit",
            )
        n = _steps_in_txn(ms, info)
        if info.get("txn") and n >= cfg.mcp_max_steps_per_txn:
            raise ServiceError(
                "budget_exhausted",
                f"the transaction used its {cfg.mcp_max_steps_per_txn} steps",
                details={"limit": cfg.mcp_max_steps_per_txn, "steps": n},
                hint="commit, then begin again",
            )


def _note_info(env: ToolEnv, sid: str, info: Mapping[str, Any]) -> None:
    env.note_state(sid, info.get("state_hash"))


def _reset_txn(ms: McpSession) -> None:
    ms.explicit_txn = False
    ms.txn_steps = 0


# ---- tools: sessions and summary -------------------------------------------------------------------


def _checkpoints(cps: Sequence[Mapping[str, Any]], txn: Mapping[str, Any] | None) -> list[JsonDict]:
    """The last five checkpoints an agent can ``revert_to``: commits, rollbacks and reverts. The step and
    begin entries of automatic transactions are bookkeeping and left out (the open explicit transaction's
    own begin stays)."""
    explicit_open = bool(txn) and not txn.get("auto", False)  # pyright: ignore[reportOptionalMemberAccess]

    def shown(label: str) -> bool:
        if label.startswith("txn "):
            return False
        return not label.startswith("begin") or explicit_open

    keep = [c for c in cps if shown(str(c.get("label", "")))]
    return [{"id": int(c["id"]), "label": str(c.get("label", "")), "hard": c.get("hard")} for c in keep[-5:]]


LOW_MOVABLE_PERCENT = 10  # run_placer warns below this share of movable parts (heuristic)


def _summary(env: ToolEnv, ms: McpSession, s: BoardSessionService, info: Mapping[str, Any]) -> JsonDict:
    b = info.get("board", {})
    ov = info.get("overlays", {})
    agents = info.get("agents", {})
    cfg = env.config
    txn = info.get("txn")
    left_txn = max(0, cfg.mcp_max_steps_per_txn - _steps_in_txn(ms, info))
    _note_info(env, s.sid, info)
    return {
        "session": s.sid,
        "mode": info["mode"],
        "connection": info.get("connection", ""),
        "board": {
            "name": b.get("name", ""),
            "footprints": int(b.get("footprints", 0)),
            "nets": int(b.get("nets", 0)),
            "locked": int(b.get("locked", 0)),
            "held": int(b.get("held", 0)),
            "movable": int(b.get("movable", 0)),
            "outline_bbox_mm": b.get("outline_bbox_mm"),
            "overlay_layer": ov.get("layer"),
        },
        "pending_bulk_change": _pending_bulk(info),
        "state_hash": info.get("state_hash"),
        "placement_hash": info.get("placement_hash"),
        "score": info.get("score"),
        "txn": _txn(txn) if txn else None,
        "checkpoints": _checkpoints(info.get("checkpoints", []), txn),
        "agent": {
            "paused": bool(agents.get("paused", False)),
            "escalated": bool(agents.get("escalated", False)),
            "steps_left_txn": left_txn,
            "steps_left_session": max(0, cfg.mcp_max_steps_per_session - ms.session_steps),
        },
        "overlays": {"count": int(ov.get("count", 0)), "stale": bool(ov.get("stale", False))},
        "drc": {"state": (info.get("drc") or {}).get("state", "none")},
    }


def t_list_sessions(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    rows: list[JsonDict] = []
    for info in env.daemon.session_infos():
        rows.append(
            {
                "session": info["session"],
                "mode": info["mode"],
                "board_name": info.get("board", {}).get("name", ""),
                "connection": info.get("connection", ""),
                "state_hash": info.get("state_hash"),
                "score": info.get("score"),
                "txn_open": bool(info.get("txn")),
            }
        )
    return {"sessions": rows}


def t_open_session(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    if env.daemon.shutting_down:
        raise ServiceError("shutting_down", "the copperlint daemon is shutting down")
    mode = args["mode"]
    excl = args.get("project_exclusions")  # None: follow the daemon config (default on)
    if mode == "live":
        spec = SessionSpec(
            mode="live",
            kicad_socket=args.get("kicad_socket"),
            fab=args.get("fab"),
            project_exclusions=excl,
        )
    else:
        board = validate_client_path(args["board_path"], (".kicad_pcb",), "board_path")
        intent = (
            validate_client_path(args["intent_path"], (".yaml", ".yml"), "intent_path")
            if "intent_path" in args
            else None
        )
        spec = SessionSpec(
            mode="offline",
            board_path=board,
            intent_path=intent,
            fab=args.get("fab"),
            project_exclusions=excl,
        )
    fresh = bool(args.get("fresh", False))
    before = env.daemon.existing_session(spec)
    edited = False
    if before is not None:
        edited = bool(env.daemon.get_session(before).info().get("checkpoints"))
    info = env.daemon.open_session(spec, fresh=fresh)
    s = env.daemon.get_session(info["session"])
    ms.touched.add(s.sid)
    ms.last_board = s.sid
    out = _summary(env, ms, s, info)
    out["already_open"] = before is not None and not fresh
    out["unapplied_edits"] = edited and not fresh
    if before is not None and fresh:
        out["replaced"] = before
        out["note"] = f"{before} was closed and the board read again as {s.sid}" + (
            "; its steps are gone (only export_copy output survives)" if edited else ""
        )
    elif before is not None:
        out["note"] = (
            f"this board is already open as {s.sid}"
            + (" and holds steps that are not exported (export_copy writes them)" if edited else "")
            + "; pass fresh: true to close it and read the file again"
        )
    return out


WINDOW_BULK_ACTION = (
    'only the person decides, in the copperlint window card "parts changed in KiCad at once": '
    "Hold them or Leave movable. Until then these parts count as held."
)


def _pending_bulk(info: Mapping[str, Any]) -> JsonDict | None:
    pending = info.get("pending_bulk_change")
    return {**pending, "window_action": WINDOW_BULK_ACTION} if pending else None


def t_get_board_summary(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    return _summary(env, ms, s, s.info())


# ---- tools: lint report ---------------------------------------------------------------------------


UNJUDGED_REFS = 12
UNJUDGED_DETAIL = 110
REASON_CHARS = 80


def _unjudged(body: Mapping[str, Any]) -> list[JsonDict]:
    """What running rules could not judge (their unknown entries), one row per rule and kind."""
    rules = set(body.get("ruleset", {}).get("rules", {}))
    rows: dict[tuple[str, str], JsonDict] = {}
    for u in body["summary"].get("unknowns", []):
        detail = str(u.get("detail", ""))
        kind = str(u.get("kind", ""))
        head = detail.split(":", 1)[0]
        rule = head if head in rules else kind.split(":", 1)[0] if kind.split(":", 1)[0] in rules else ""
        if not rule:
            continue
        row = rows.setdefault(
            (rule, kind), {"rule": rule, "kind": kind.split(":", 1)[-1], "refs": [], "detail": ""}
        )
        for r in u.get("refs", []):
            if r not in row["refs"]:
                row["refs"].append(r)
        if not row["detail"]:
            row["detail"] = detail.removeprefix(rule + ": ")[:UNJUDGED_DETAIL]
    out = [rows[k] for k in sorted(rows)]
    for r in out:
        r["refs"] = sorted(r["refs"], key=_natural)[:UNJUDGED_REFS]
    return out


def _lint_summary(body: Mapping[str, Any], info: Mapping[str, Any]) -> JsonDict:
    """Report summary for an agent: only rules with findings in ``by_rule``; the rest are named in
    ``clean_rules`` (ran, found nothing), ``inactive_rules`` (could not run, with the reason) and
    ``unjudged`` (ran, but skipped some parts)."""
    sm = body["summary"]
    by_rule: JsonDict = {}
    clean: list[str] = []
    for rule, e in sm.get("by_rule", {}).items():
        if not int(e.get("count", 0)):
            clean.append(rule)
            continue
        row: JsonDict = {"count": int(e["count"])}
        if "cost" in e:
            row["cost"] = e["cost"]
        if "magnitude" in e:
            row["magnitude_mm"] = e["magnitude"]
        by_rule[rule] = row
    inactive = [
        {"rule": rid, "reason": str(r.get("reason", r["status"]))[:REASON_CHARS]}
        for rid, r in sorted(body.get("ruleset", {}).get("rules", {}).items())
        if r.get("status") in ("not_applicable", "skipped")
    ]
    unknowns = sm.get("unknowns", [])
    manual = sm.get("manual", {})
    cov = sm.get("coverage", {})
    nets = list(sm.get("excluded_nets", []))
    drc: JsonDict = {"state": (info.get("drc") or {}).get("state", "none")}
    if (info.get("drc") or {}).get("hard") is not None:
        drc["hard"] = int(info["drc"]["hard"])
    return {
        "hard": int(sm["hard"]),
        "hard_magnitude_mm": sm["hard_magnitude"],
        "soft_cost": sm["soft_cost"],
        "by_rule": by_rule,
        "clean_rules": sorted(clean),
        "inactive_rules": inactive,
        "unjudged": _unjudged(body),
        "unknowns": len(unknowns) if isinstance(unknowns, list) else int(unknowns),  # pyright: ignore[reportUnknownArgumentType]
        "manual": {k: int(manual.get(k, 0)) for k in ("unattested", "attested", "stale", "failed")},
        "coverage": {k: int(cov.get(k, 0)) for k in ("checked", "catalog_rows", "manual")},
        "excluded_nets": nets[:20],
        "excluded_nets_total": len(nets),
        "overrides": {
            k: int(sm.get("overrides", {}).get(k, 0))
            for k in ("applied", "shadowed", "unused", "stale", "inactive")
        },
        "drc": drc,
    }


OVERVIEW_RULES = 12
OVERVIEW_PARTS = 10
OVERVIEW_REFS = 10


def _overview(body: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> JsonDict:
    """Counts by tier and rule (the ``OVERVIEW_RULES`` biggest per tier, the rest as ``other``), the parts
    with a HARD-OUTLINE finding (crossing or past the outline; the placer's mode choice counts only parts
    wholly off the board), and the ``OVERVIEW_PARTS`` parts with most findings. Fixed order, so the
    same report gives the same bytes; small enough for a board with hundreds of findings."""
    sm = body["summary"]
    counts: dict[str, dict[str, int]] = {"HARD": {}, "SOFT": {}}
    per_part: dict[str, int] = {}
    outside: set[str] = set()
    for v in rows:
        tier = "HARD" if v["tier"] == "HARD" else "SOFT"
        counts[tier][v["rule"]] = counts[tier].get(v["rule"], 0) + 1
        for r in v.get("refs", []):
            per_part[r] = per_part.get(r, 0) + 1
        if v["rule"] == "HARD-OUTLINE":
            outside.update(v.get("refs", []))
    by_tier: JsonDict = {}
    for tier, by_rule in counts.items():
        ranked = sorted(by_rule.items(), key=lambda kv: (-kv[1], kv[0]))
        entry: JsonDict = {"total": sum(by_rule.values()), "rules": dict(sorted(ranked[:OVERVIEW_RULES]))}
        if len(ranked) > OVERVIEW_RULES:
            entry["other"] = sum(n for _, n in ranked[OVERVIEW_RULES:])
        by_tier[tier] = entry
    top = sorted(per_part.items(), key=lambda kv: (-kv[1], _natural(kv[0])))[:OVERVIEW_PARTS]
    return {
        "hard": int(sm["hard"]),
        "hard_magnitude_mm": sm["hard_magnitude"],
        "soft_cost": sm["soft_cost"],
        "findings": len(rows),
        "by_tier": by_tier,
        "hard_outline": {
            "count": len(outside),
            "refs": sorted(outside, key=_natural)[:OVERVIEW_REFS],
        },
        "top_parts": [{"ref": r, "findings": n} for r, n in top],
    }


def _matches(v: Mapping[str, Any], f: Mapping[str, Any]) -> bool:
    if f.get("rule") and v["rule"] not in f["rule"]:
        return False
    if f.get("tier") and v["tier"] != f["tier"]:
        return False
    if f.get("priority") and (v.get("priority") or v.get("prio")) != f["priority"]:
        return False
    return not (f.get("refs") and not set(f["refs"]) & set(v.get("refs", [])))


def _since(base_hash: str, cur: Mapping[str, Any], base: Mapping[str, Any] | None) -> JsonDict:
    if base is None or _body(base).get("state_hash") != base_hash:
        return {"base": base_hash, "available": False}
    old = {v["id"]: v for v in _body(base)["violations"]}
    new = {v["id"]: v for v in _body(cur)["violations"]}
    added = [i for i in new if i not in old]
    gone = [i for i in old if i not in new]
    changed = [
        {"id": i, "before": _viol_value(old[i]), "after": _viol_value(new[i])}
        for i in new
        if i in old and _viol_value(old[i]) != _viol_value(new[i])
    ]
    return {
        "base": base_hash,
        "available": True,
        "counts": {"new": len(added), "resolved": len(gone), "changed": len(changed)},
        "new": added,
        "resolved": gone,
        "changed": changed,
    }


def _open_cursor(
    env: ToolEnv, tool: str, sid: str, cursor: str, args: JsonDict
) -> tuple[JsonDict, JsonDict, list[str]]:
    d = decode_cursor(cursor, tool, sid)
    filters = env.filters.get(d["f"])
    # (an entry that names its tool and session answers only those: a cursor forged from another's is stale)
    if filters is None or filters.get("_k", tool) != tool or filters.get("sid", sid) != sid:
        raise ServiceError("cursor_expired", "cursor expired; fetch the first page again")
    ignored = sorted(k for k in args if k not in ("cursor", "session"))
    return d, filters, ignored


LINT_FILTER_KEYS = (
    "rule",
    "tier",
    "priority",
    "refs",
    "top",
    "include_ids",
    "include_drc",
    "actionable_only",
)
"""The get_lint_report arguments that select rows; ``view``, ``since_hash`` and the like never do."""


def _same_filter(key: str, value: Any, stored: Mapping[str, Any]) -> bool:
    """A client may send a cursor again with the arguments of the query it continues; anything else is a
    change the cursor cannot make."""
    if key not in stored:
        return False
    if key in ("rule", "refs"):
        return list(value) == list(stored[key])
    if key in ("include_ids", "include_drc", "actionable_only"):
        return bool(value) == bool(stored[key])
    return bool(value == stored[key])


def _fetch_report(s: BoardSessionService, state_hash: str | None, drc: bool) -> Mapping[str, Any]:
    if state_hash is None:
        return s.report(drc=drc)
    try:
        rep = s.report(drc=drc, state_hash=state_hash)
    except ServiceError as exc:
        if exc.code in ("shutting_down", "internal"):
            raise
        raise ServiceError("cursor_expired", "the state of this cursor is no longer cached") from None
    if _body(rep).get("state_hash") != state_hash:
        raise ServiceError("cursor_expired", "the state of this cursor is no longer cached")
    return rep


def _stale_routing(
    info: Mapping[str, Any], violations: Sequence[Mapping[str, Any]]
) -> tuple[frozenset[str], JsonDict | None]:
    """Ids of routing-derived soft findings on parts moved since the board was read, and a summary of them.
    Their copper was routed for the old site; no placement action removes the cost. Reporting only."""
    moved = set(info.get("moved_refs") or [])
    rules = set(info.get("routing_rules") or [])
    if not moved or not rules:
        return frozenset(), None
    hits = [v for v in violations if v["rule"] in rules and moved & set(v.get("refs", []))]
    if not hits:
        return frozenset(), None
    note: JsonDict = {
        "count": len(hits),
        "cost": round(math.fsum(float(v.get("cost") or 0.0) for v in hits), 6),
        "refs": sorted({r for v in hits for r in v.get("refs", []) if r in moved}, key=_natural),
    }
    return frozenset(v["id"] for v in hits), note


SIM_ROWS = 10
"""Needs-simulation items on the first page of ``get_lint_report``; the count says how many there are."""

SIM_PAGE_ROWS = 50
"""Most needs-simulation items on a page that ``needs_sim_next`` opens (fewer when over the page budget)."""


SIM_KEYS = ("id", "rule", "victim", "aggressor", "layers", "coupled_mm", "allow_mm", "gap_mm", "reasons")
SIM_SHORT_KEYS = ("id", "rule", "victim", "aggressor")
SIM_MORE = "more rows: call get_lint_report with cursor = needs_sim_next"


def _sim_rows(items: Sequence[Mapping[str, Any]]) -> list[JsonDict]:
    """Needs-simulation report items as tool rows: ``id`` first, ``link`` where the item has one."""
    keys = tuple(k for k in SIM_KEYS if k != "id")
    rows: list[JsonDict] = []
    for n in items:
        row: JsonDict = {"id": n["id"], **{k: n[k] for k in keys}}
        if "link" in n:
            row["link"] = n["link"]
        rows.append(row)
    return rows


def _needs_sim(body: Mapping[str, Any]) -> tuple[list[JsonDict], int]:
    """The first ``SIM_ROWS`` coupled runs the band rules pass but do not judge, and how many there are.
    Rows keep ``id`` (and ``link`` where the row has one) so that an agent can cite one."""
    items = list(body.get("needs_sim", []))
    return _sim_rows(items[:SIM_ROWS]), len(items)


def _sim_page(sid: str, state_hash: str, fs: str, body: Mapping[str, Any], offset: int) -> JsonDict:
    """The page a ``needs_sim_next`` cursor opens: the needs-simulation rows from ``offset`` on, as many as
    fit (at most ``SIM_PAGE_ROWS``), no violations. ``page`` counts these rows; ``needs_sim_next`` (and
    ``page.next_cursor``) continue them."""
    items = list(body.get("needs_sim", []))
    total = len(items)
    rows = _sim_rows(items[offset : offset + SIM_PAGE_ROWS])

    def build(chunk: Sequence[JsonDict]) -> JsonDict:
        end = offset + len(chunk)
        nxt = encode_cursor("get_lint_report", state_hash, fs, end, sid) if end < total else None
        out: JsonDict = {
            "session": sid,
            "state_hash": state_hash,
            "violations": [],
            "page": {"total": total, "returned": len(chunk), "next_cursor": nxt},
            "needs_sim_total": total,
            "needs_sim": list(chunk),
        }
        if nxt is not None:
            out["needs_sim_next"] = nxt
            out["needs_sim_more"] = SIM_MORE
        return out

    _, out, _ = fit_rows(build, rows, SIM_PAGE_ROWS)
    return out


def _short_sim_rows(rows: Sequence[Mapping[str, Any]]) -> list[JsonDict]:
    out: list[JsonDict] = []
    for r in rows:
        row: JsonDict = {k: r[k] for k in SIM_SHORT_KEYS}
        if "link" in r:
            row["link"] = r["link"]
        out.append(row)
    return out


def t_get_lint_report(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    sid = s.sid
    cursor = args.get("cursor")
    offset = 0
    if cursor:
        d, filters, _ = _open_cursor(env, "get_lint_report", sid, cursor, args)
        changed = sorted(k for k in args if k in LINT_FILTER_KEYS and not _same_filter(k, args[k], filters))
        if changed:
            raise ServiceError(
                "invalid_arguments",
                f"a cursor continues the earlier query; {', '.join(changed)} would change it: "
                "start again without the cursor to change the filters",
            )
        full = env.full_state(sid, d["s"])
        if full is None:
            raise ServiceError("cursor_expired", "cursor expired; fetch the first page again")
        offset = d["o"]
        report = _fetch_report(s, full, bool(filters.get("include_drc")))
    else:
        filters = {
            "rule": list(args.get("rule", [])),
            "tier": args.get("tier"),
            "priority": args.get("priority"),
            "refs": list(args.get("refs", [])),
            "top": args.get("top", 10),
            "include_ids": bool(args.get("include_ids", False)),
            "include_drc": bool(args.get("include_drc", False)),
            "actionable_only": bool(args.get("actionable_only", False)),
        }
        report = s.report(drc=filters["include_drc"])
    body = _body(report)
    state_hash: str = body["state_hash"]
    env.note_state(sid, state_hash)
    fh = filter_hash({"_k": "get_lint_report", **filters})
    env.filters.put(fh, filters)
    if cursor and filters.get("needs_sim"):
        return _sim_page(sid, state_hash, fh, body, offset)
    sim_filters = {**filters, "needs_sim": True}
    fs = filter_hash({"_k": "get_lint_report", **sim_filters})
    if body.get("needs_sim"):
        env.filters.put(fs, sim_filters)
    rows = [v for v in body["violations"] if _matches(v, filters)]
    if filters.get("actionable_only"):
        rows = [v for v in rows if is_fixable(v)]
    if not cursor and args.get("view") == "summary":
        brief: JsonDict = {
            "session": sid,
            "state_hash": state_hash,
            "violations": [],
            "page": {"total": len(rows), "returned": 0, "next_cursor": None},
            "overview": _overview(body, rows),
        }
        if body.get("needs_sim"):
            brief["needs_sim_total"] = len(body["needs_sim"])
            brief["needs_sim_next"] = encode_cursor("get_lint_report", state_hash, fs, 0, sid)
        return brief
    rows.sort(key=lambda v: not is_fixable(v))  # fixable by placement first; stable, so report order inside
    total = len(rows)
    rows = rows[offset:]
    first = not cursor

    summary: JsonDict | None = None
    since: JsonDict | None = None
    if first:
        summary = _lint_summary(body, s.info())
        if args.get("since_hash"):
            base: Mapping[str, Any] | None
            try:
                base = s.report(state_hash=args["since_hash"])
            except ServiceError:
                base = None
            since = _since(args["since_hash"], report, base)

    ctx: JsonDict = {"hint": HINT_LIMIT, "fixes": None, "summary": summary, "since": since}
    sim_rows, sim_total = _needs_sim(body) if first else ([], 0)
    ctx["needs_sim"] = sim_rows
    ctx["group_fixes"] = group_fixes(rows) if first else []
    groups = _crystal_groups(s)
    stale_ids, stale_note = _stale_routing(s.info(), body["violations"])

    def build(chunk: Sequence[Mapping[str, Any]]) -> JsonDict:
        end = offset + len(chunk)
        out: JsonDict = {
            "session": sid,
            "state_hash": state_hash,
            "violations": [
                compact_violation(
                    {**v, "stale_routing": True} if v["id"] in stale_ids else v,
                    include_ids=filters["include_ids"],
                    hint_limit=ctx["hint"],
                    fix_limit=ctx["fixes"],
                    groups=groups,
                )
                for v in chunk
            ],
            "page": {
                "total": total,
                "returned": len(chunk),
                "next_cursor": encode_cursor("get_lint_report", state_hash, fh, end, sid)
                if end < total
                else None,
            },
        }
        if ctx["summary"] is not None:
            out["summary"] = ctx["summary"]
        if ctx["since"] is not None:
            out["since"] = ctx["since"]
        if ctx["group_fixes"]:
            out["group_fixes"] = ctx["group_fixes"]
        if sim_total:
            out["needs_sim_total"] = sim_total
            if ctx["needs_sim"]:
                out["needs_sim"] = ctx["needs_sim"]
            if len(ctx["needs_sim"]) < sim_total:
                out["needs_sim_more"] = SIM_MORE
                out["needs_sim_next"] = encode_cursor(
                    "get_lint_report", state_hash, fs, len(ctx["needs_sim"]), sid
                )
        if first and stale_note is not None:
            out["stale_routing"] = stale_note
        return out

    def drop_since_lists() -> None:
        sn = ctx["since"]
        if sn and sn.get("available"):
            ctx["since"] = {k: sn[k] for k in ("base", "available", "counts")}

    def drop_nets() -> None:
        if ctx["summary"]:
            ctx["summary"] = {**ctx["summary"], "excluded_nets": []}

    def short_hint() -> None:
        ctx["hint"] = 80

    def one_fix() -> None:
        ctx["fixes"] = 1

    def trim_notes() -> None:
        sm = ctx["summary"]
        if sm:
            ctx["summary"] = {
                **sm,
                "inactive_rules": [
                    {"rule": r["rule"], "reason": r["reason"][:24]} for r in sm["inactive_rules"]
                ],
                "unjudged": [{**u, "detail": "", "refs": u["refs"][:3]} for u in sm["unjudged"]],
            }

    def names_only() -> None:
        """Last resort when the catalog is large: inactive rules by name, without the reason."""
        sm = ctx["summary"]
        if sm:
            ctx["summary"] = {
                **sm,
                "inactive_rules": [{"rule": r["rule"], "reason": ""} for r in sm["inactive_rules"]],
            }

    stages: list[Callable[[], None]] = [
        lambda: None,
        drop_since_lists,
        drop_nets,
        short_hint,
        one_fix,
        trim_notes,
        lambda: ctx.update(group_fixes=[]),
        names_only,
        lambda: ctx.update(needs_sim=_short_sim_rows(ctx["needs_sim"])),
        lambda: ctx.update(needs_sim=ctx["needs_sim"][:3]),
        lambda: ctx.update(needs_sim=[]),
    ]
    limit = int(filters["top"])
    out: JsonDict = {}
    for stage in stages:
        stage()
        n, out, fits = fit_rows(build, rows, limit)
        if fits:
            break
    return out


# ---- tools: violation, components, facts ----------------------------------------------------------


def _find_violation(report: Mapping[str, Any], vid: str) -> Mapping[str, Any] | None:
    return next((v for v in _body(report)["violations"] if v["id"] == vid), None)


def _crystal_groups(s: BoardSessionService) -> dict[str, list[str]]:
    """Crystal ref to its load capacitor refs, from the board facts."""
    try:
        facts = s.facts()
    except ServiceError:
        return {}
    out: dict[str, list[str]] = {}
    for c in facts.get("crystals", []) or []:
        ref = (c.get("component") or {}).get("ref")
        caps = [str(x.get("ref")) for x in c.get("load_caps", []) if x.get("ref")]
        if ref and caps:
            out[str(ref)] = sorted(caps, key=_natural)
    return out


def _fix_rows(v: Mapping[str, Any], groups: Mapping[str, Sequence[str]] | None = None) -> list[JsonDict]:
    rows: list[JsonDict] = []
    for i, f in enumerate(v.get("fix", [])):
        tool = f["tool"]
        row: JsonDict = {"index": i, "tool": tool, "args": f["args"], "executable": False}
        if tool in schemas.EXECUTABLE_ACTIONS:
            row["executable"] = True
            members = group_of(f, groups or {})
            if members:
                row["group"] = members
                row["actions"] = group_actions(f, members)
        elif tool in schemas.UNSUPPORTED_ACTIONS:
            row["reason"] = "side changes are not available"
        elif tool in NEEDS_ROUTING:
            row["needs"] = "routing"
            row["reason"] = "changes copper; route it in KiCad or ask the human"
        else:
            row["reason"] = "not available yet"
        rows.append(row)
    return rows


def t_get_violation(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    report = s.report()
    env.note_state(s.sid, _body(report).get("state_hash"))
    vid = args["violation"]
    v = _find_violation(report, vid)
    if v is None:
        existed = False
        if args.get("since_hash"):
            try:
                existed = _find_violation(s.report(state_hash=args["since_hash"]), vid) is not None
            except ServiceError:
                existed = False
        raise ServiceError(
            "unknown_violation",
            f"no violation {vid} in the current report",
            details={"existed_in_state_hash": existed, "state_hash": _body(report).get("state_hash")},
            hint="read the lint report again; the violation may be resolved",
        )
    return {
        "session": s.sid,
        "state_hash": _body(report)["state_hash"],
        "violation": compact_violation(v, full=True, hint_limit=1000),
        "fixes": _fix_rows(v, _crystal_groups(s)),
    }


def _component_row(c: Mapping[str, Any], include_ids: bool) -> JsonDict:
    keys = ("ref", "x_mm", "y_mm", "rot_deg", "side", "locked", "held", "bbox_mm", "pkg", "value")
    out = {k: c[k] for k in keys if c.get(k) is not None}
    out.setdefault("pkg", "")
    if include_ids and c.get("id") is not None:
        out["id"] = c["id"]
    return out


def _near(c: Mapping[str, Any], near: Mapping[str, Any]) -> bool:
    x0, y0, x1, y1 = c["bbox_mm"] if c.get("bbox_mm") else (c["x_mm"], c["y_mm"], c["x_mm"], c["y_mm"])
    dx = max(x0 - near["x_mm"], 0.0, near["x_mm"] - x1)
    dy = max(y0 - near["y_mm"], 0.0, near["y_mm"] - y1)
    return bool(dx * dx + dy * dy <= near["radius_mm"] ** 2)


def _paged_current(
    env: ToolEnv,
    tool: str,
    s: BoardSessionService,
    args: JsonDict,
    make_filters: Callable[[], JsonDict],
) -> tuple[JsonDict, str, int, str, list[str]]:
    """Cursor handling for paged tools whose data is only served for the current state."""
    info = s.info()
    state_hash: str = info["state_hash"]
    env.note_state(s.sid, state_hash)
    ignored: list[str] = []
    offset = 0
    if args.get("cursor"):
        d, filters, ignored = _open_cursor(env, tool, s.sid, args["cursor"], args)
        if d["s"] != state_prefix(state_hash):
            raise ServiceError("cursor_expired", "the board changed; fetch the first page again")
        offset = d["o"]
    else:
        filters = make_filters()
    fh = filter_hash({"_k": tool, **filters})
    env.filters.put(fh, filters)
    return filters, state_hash, offset, fh, ignored


def t_get_components(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)

    def mk() -> JsonDict:
        return {
            "refs": list(args.get("refs", [])),
            "near": args.get("near"),
            "include_ids": bool(args.get("include_ids", True)),
            **({"selected": _kicad_selection(s)} if args.get("selected") else {}),
        }

    filters, state_hash, offset, fh, ignored = _paged_current(env, "get_components", s, args, mk)
    comps = list(s.components())
    selected: JsonDict | None = filters.get("selected")
    if selected is not None:
        picked = set(selected["ids"])
        comps = [c for c in comps if c.get("id") in picked]
    if filters["refs"]:
        wanted = set(filters["refs"])
        comps = [c for c in comps if c["ref"] in wanted]
    if filters["near"]:
        comps = [c for c in comps if _near(c, filters["near"])]
    comps.sort(key=lambda c: (_natural(c["ref"]), str(c.get("id", ""))))
    total = len(comps)
    rows = comps[offset:]

    def build(chunk: Sequence[Mapping[str, Any]]) -> JsonDict:
        end = offset + len(chunk)
        out: JsonDict = {
            "session": s.sid,
            "state_hash": state_hash,
            "components": [_component_row(c, filters["include_ids"]) for c in chunk],
            "page": {
                "total": total,
                "returned": len(chunk),
                "next_cursor": encode_cursor("get_components", state_hash, fh, end, s.sid)
                if end < total
                else None,
            },
        }
        if selected is not None:
            out["selection"] = {
                "source": "kicad",
                "parts": len(selected["ids"]),
                "at": selected["at"],
                "schematic_open": selected["schematic_open"],
            }
        if ignored:
            out["ignored_args"] = ignored
        return out

    _, out, _ = fit_rows(build, rows, 500)
    return out


def _kicad_selection(s: BoardSessionService) -> JsonDict:
    if s.info().get("mode") != "live":
        raise ServiceError("unavailable", "selected needs a live KiCad session")
    return s.kicad_selection()


_MAP_CELLS_MCP: Final = 1_681
"""41 x 41 cells: the rows of a map take about 1.8 kB of the result budget."""
_MAP_GLYPH_PRED: Final = "012345678"
_MAP_GLYPH_EXACT: Final = "abcdefghi"


def _map_rows(body: JsonDict) -> list[str]:
    """One char per cell: 0-8 predicted colour, a-i exact colour, x / X HARD up (predicted / exact), + HARD
    down, '.' not computed, ' ' off the board."""
    nx, ny = int(body["nx"]), int(body["ny"])
    down = set(body["hard_down"])
    chars: list[str] = []
    for k in range(nx * ny):
        st = body["state"][k]
        c = body["colour"][k]
        if st == 0:
            chars.append(".")
        elif st == 1:
            chars.append(" ")
        elif c < 0:
            chars.append("X" if st == 3 else "x")
        elif k in down:
            chars.append("+")
        else:
            chars.append((_MAP_GLYPH_EXACT if st == 3 else _MAP_GLYPH_PRED)[c])
    return ["".join(chars[j * nx : (j + 1) * nx]) for j in range(ny)]


def _map_best(body: JsonDict, n: int) -> list[JsonDict]:
    """The first ``n`` cells in the engine's order (exact first, then the predicted key, then distance to the
    part, y, x), HARD-up cells left out."""
    from copperlint.core.units import nm_to_mm

    nx, p = int(body["nx"]), int(body["pitch_nm"])
    pose, origin = body["pose"], body["origin"]
    cx, cy = origin[0] + pose["x"], origin[1] + pose["y"]
    ci, cj = (2 * cx + p) // (2 * p), (2 * cy + p) // (2 * p)
    why = {int(e["cell"]): e["why"] for e in body["exact"]}
    ranked: list[tuple[Any, ...]] = []
    for k, st in enumerate(body["state"]):
        if st < 2 or body["colour"][k] < 0:
            continue
        i, j = k % nx, k // nx
        d2 = (body["i0"] + i - ci) ** 2 + (body["j0"] + j - cj) ** 2
        key = (st != 3, body["dc"][k], body["dm"][k], body["ds"][k], body["dh"][k], d2, j, i)
        ranked.append((key, k))
    ranked.sort()
    out: list[JsonDict] = []
    for _key, k in ranked[:n]:
        i, j = k % nx, k // nx
        row: JsonDict = {
            "x_mm": nm_to_mm((body["i0"] + i) * p),
            "y_mm": nm_to_mm((body["j0"] + j) * p),
            "d_hard": body["dc"][k],
            "d_hard_mm": nm_to_mm(body["dm"][k]),
            "d_soft": round(body["ds"][k] / 1_000_000, 6),
            "exact": body["state"][k] == 3,
        }
        if k in why and why[k]:
            row["why"] = [[r, round(v / 1_000_000, 6)] for r, v in why[k]]
        out.append(row)
    return out


def t_get_placement_map(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    from copperlint.core.units import mdeg_to_deg, nm_to_mm

    s = _session(env, ms, args)
    req: JsonDict = {
        "ref" if args.get("ref") is not None else "id": args["ref"]
        if args.get("ref") is not None
        else args["id"],
        "pitch_nm": round(float(args.get("pitch_mm", 0.5)) * 1_000_000),
        "radius_nm": int(args.get("radius_mm", 8)) * 1_000_000,
        "exact_cells": int(args.get("exact_cells", 8)),
        "max_cells": _MAP_CELLS_MCP,
    }
    if args.get("rot_deg") is not None:
        req["rot_mdeg"] = int(args["rot_deg"]) * 1000
    body = s.placement_map(req, ms.actor)
    p, ox, oy = int(body["pitch_nm"]), body["origin"][0], body["origin"][1]
    pose = body["pose"]
    nx = int(body["nx"])
    state = body["state"]
    hard = sum(1 for k, st in enumerate(state) if st >= 2 and body["colour"][k] < 0)
    out: JsonDict = {
        "session": s.sid,
        "state_hash": body["state_hash"],
        "ref": body["ref"],
        "pose": {
            "x_mm": nm_to_mm(pose["x"] + ox),
            "y_mm": nm_to_mm(pose["y"] + oy),
            "rot_deg": mdeg_to_deg(pose["rot"]),
            "side": "bottom" if pose["side"] else "top",
        },
        "pitch_mm": nm_to_mm(p),
        "first_mm": [nm_to_mm(body["i0"] * p), nm_to_mm(body["j0"] * p)],
        "nx": nx,
        "ny": int(body["ny"]),
        "here": None if body["here"] is None else [body["here"] % nx, body["here"] // nx],
        "rows": _map_rows(body),
        "clip_soft": round(body["clip"] / 1_000_000, 6),
        "counts": {
            "exact": state.count(3),
            "predicted": state.count(2),
            "hard": hard,
            "none": state.count(0),
            "off": state.count(1),
        },
        "not_repriced": body["not_repriced"],
    }
    if body["pitch_raised_from"] is not None:
        out["pitch_raised_from_mm"] = nm_to_mm(body["pitch_raised_from"])
    if body.get("held"):
        out["held"] = True
    out["best"] = _map_best(body, int(args.get("best", 5)))
    # over budget: drop the reasons, then the last best cells; never the rows
    trimmed: list[str] = []
    if size(out) > BUDGET:
        for b in out["best"]:
            b.pop("why", None)
        trimmed.append("why")
        out["trimmed"] = trimmed
    while size(out) > BUDGET and len(out["best"]) > 1:
        out["best"].pop()
        if "best" not in trimmed:
            trimmed.append("best")
    return out


def t_get_pins(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    ref_arg, net_arg = args.get("ref"), args.get("net")
    if (ref_arg is None) == (net_arg is None):
        raise _bad_args("give exactly one of ref and net")

    def mk() -> JsonDict:
        return {"ref": ref_arg, "net": net_arg}

    _, state_hash, offset, fh, ignored = _paged_current(env, "get_pins", s, args, mk)
    inputs = s.planner_inputs()
    static = inputs.static
    head: JsonDict
    rows: list[JsonDict]
    if ref_arg is not None:
        parts = rv.find_part(static, ref_arg)
        if not parts:
            raise ServiceError("unknown_component", f"no part {ref_arg!r}")
        if len(parts) > 1:
            raise ServiceError(
                "ambiguous_ref",
                f"{ref_arg!r} is the reference of {len(parts)} parts; use an id from get_components",
            )
        fp = parts[0]
        head = {"part": {"ref": fp.ref, "lib_id": fp.lib_id, "value": fp.field("Value") or ""}}
        rows = rv.pin_rows(fp, rv.net_kinds(inputs.facts))
    else:
        if net_arg not in {n.name for n in static.nets}:
            near = difflib.get_close_matches(str(net_arg), [n.name for n in static.nets], n=3)
            raise _bad_args(
                f"net: no net {net_arg!r}" + (f"; close names: {', '.join(near)}" if near else "")
            )
        rows = rv.net_rows(static, str(net_arg))
        head = {
            "net": {"name": net_arg, "kind": rv.net_kinds(inputs.facts).get(str(net_arg)), "pins": len(rows)}
        }
    total = len(rows)
    page_rows = rows[offset:]

    def build(chunk: Sequence[JsonDict]) -> JsonDict:
        end = offset + len(chunk)
        out: JsonDict = {
            "session": s.sid,
            "state_hash": state_hash,
            **head,
            "pins": list(chunk),
            "page": {
                "total": total,
                "returned": len(chunk),
                "next_cursor": encode_cursor("get_pins", state_hash, fh, end, s.sid) if end < total else None,
            },
        }
        if ignored:
            out["ignored_args"] = ignored
        return out

    _, out, _ = fit_rows(build, page_rows, 500)
    return out


def t_get_board_digest(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)

    def mk() -> JsonDict:
        return {
            "sheet": args.get("sheet"),
            "role": args.get("role"),
            "refs": list(args.get("refs", [])),
            "pins": bool(args.get("pins", True)),
        }

    f, state_hash, offset, fh, ignored = _paged_current(env, "get_board_digest", s, args, mk)
    inputs = s.planner_inputs()
    rows = rv.digest_rows(
        inputs.static, inputs.facts, pins=f["pins"], sheet=f["sheet"], role=f["role"], refs=f["refs"]
    )
    full_tree = rv.sheet_tree(inputs.static)
    if f["sheet"] and f["sheet"] not in {x for r in full_tree for x in (r["name"], r["id"])}:
        known = ", ".join(r["name"] for r in full_tree)[:300]
        raise _bad_args(f"sheet: no sheet {f['sheet']!r}; sheets: {known}")
    total = len(rows)
    page_rows = rows[offset:]
    tree_n = min(len(full_tree), rv.TREE_ROWS) if offset == 0 else 0

    def build(chunk: Sequence[JsonDict]) -> JsonDict:
        end = offset + len(chunk)
        out: JsonDict = {"session": s.sid, "state_hash": state_hash}
        if offset == 0:
            out["sheets"] = full_tree[:tree_n]
            if tree_n < len(full_tree):
                out["sheets_more"] = len(full_tree) - tree_n  # get_facts kinds=["sheets"] lists them all
        out["parts"] = list(chunk)
        out["page"] = {
            "total": total,
            "returned": len(chunk),
            "next_cursor": encode_cursor("get_board_digest", state_hash, fh, end, s.sid)
            if end < total
            else None,
        }
        if ignored:
            out["ignored_args"] = ignored
        return out

    n, out, fits = fit_rows(build, page_rows, 500)
    while not fits and tree_n > 0:  # the sheet tree and one row must fit together: cut the tree
        tree_n //= 2
        n, out, fits = fit_rows(build, page_rows, 500)
    return out


GRAPH_LIMITS: Final = {"text": 400, "forest": 200, "edges": 500, "clusters": 200, "check": 300, "blocks": 500}
"""Rows one ``get_netgraph`` page may hold before the size budget cuts it."""
GRAPH_VIEWS: Final = ("text", "forest", "edges")
"""Views of the graph alone (no plan, no params, no outline)."""
GRAPH_CACHE_ROWS: Final = 2000
"""A plan check with more group rows than this is not kept between pages (it is computed again)."""


def _sha(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _shrink_head(head: JsonDict) -> None:
    """A check head that does not fit one page beside a row: fewer examples per warning, fewer region rows
    (the ``over_region`` ones first) until the head leaves room for a row."""
    from copperlint.intent.assembly import plancheck as pc

    for w in head.get("warnings", ()):
        w["first"] = w["first"][:3]
    pc.cut_spec_errors(head, 3)
    for k, n in (("unassigned", 10), ("deepest", 1)):
        if isinstance(head.get(k), list):
            head[k] = head[k][:n]
    for n in (8, 4, 1, 0):
        if size(head) <= BUDGET * 2 // 3:
            break
        pc.cut_regions(head, n)


def t_get_netgraph(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    """The graph depends on the board's static part, its facts and the intent; the summary's limits, the
    clusters and the block view also on the outline and the plan's params; the check and the block view also
    on the stored plan (read on every call), the held parts and the query. Every cache key and the cursor's
    state key cover exactly that, so a move does not expire a cursor and a plan write does. No view reads
    part positions; the outline's box is the only geometry of the board used (the heads say where)."""
    from copperlint.core.model import intent_hash
    from copperlint.intent.assembly import author as au
    from copperlint.intent.assembly import graph as ng
    from copperlint.intent.assembly import model as am
    from copperlint.intent.assembly import plancheck as pc
    from copperlint.intent.assembly import regions as rg
    from copperlint.intent.assembly.params import DEFAULT, ParamError, from_doc

    s = _session(env, ms, args)
    plan_arg = args.get("plan")
    if isinstance(plan_arg, dict) and size(plan_arg) > au.SPEC_TEXT_MAX:
        raise _bad_args(f"plan: larger than {au.SPEC_TEXT_MAX} characters")
    inputs = s.planner_inputs()
    static = inputs.static
    stored = s.assembly_plan_doc() if inputs.board_path is not None else None
    try:
        params = from_doc(stored.get("params")) if stored else DEFAULT
    except ParamError:
        params = DEFAULT
    gkey = _sha("graph", s.sid, inputs.facts, intent_hash(inputs.intent_doc))
    pkey = _sha(gkey, am.doc_hash(stored) if stored else None, inputs.outline_box)

    def mk() -> JsonDict:
        return {
            "view": str(args.get("view", "text")),
            "refs": list(args.get("refs", [])),
            "sheet": args.get("sheet"),
            "plan": plan_arg,
            "fill": au.fill_mode(args.get("fill", True)),
            "rows": args.get("rows"),
        }

    query = mk()
    if args.get("cursor"):  # the query of the first page decides the state the cursor must match
        query = env.filters.get(decode_cursor(args["cursor"], "get_netgraph", s.sid)["f"]) or query
    with_plan = query["view"] in ("check", "blocks") and query["plan"]
    held = frozenset(s.assembly_held_rows()) if with_plan else frozenset()
    state = "sha256:" + (gkey if query["view"] in GRAPH_VIEWS else _sha(pkey, sorted(held)))
    f, offset, fh = _planner_page(env, "get_netgraph", s, args, state, mk)
    ignored = sorted(k for k in args if k not in ("cursor", "session")) if args.get("cursor") else []
    view = f["view"]
    g = env.graphs.get("g:" + gkey)
    if g is None:
        g = ng.build_graph(static, inputs.facts, inputs.intent_doc, DEFAULT)
        env.graphs.put("g:" + gkey, g)
    head: JsonDict | None = None
    key = "rows"
    rows: list[Any]
    box = inputs.outline_box
    origin = static.origin
    shown = f.get("rows") or ("flagged" if view == "check" else "none" if view == "blocks" else "all")
    cache_f = {k: v for k, v in f.items() if k != "rows"}

    def clusters() -> list[Any]:
        ck = "c:" + _sha(pkey, params.to_doc())
        cached = env.graphs.get(ck)
        if cached is None:
            cached = ng.candidate_clusters(g, static, params, box)
            env.graphs.put(ck, cached)
        return list(cached)

    def read(plan_arg: Any) -> Any:
        doc = None
        if plan_arg is None:
            doc = stored
            if doc is None:
                raise ServiceError("no_plan", "no stored plan: pass plan (the start=planner spec) to check")
        return pc.read_plan(
            static, inputs.facts, inputs.intent_doc, params, spec=plan_arg, doc=doc, fill=f["fill"],
            held=held, outline=rg.absolute(box, origin), graph=g,
        )  # fmt: skip

    if view == "summary":
        head, rows = ng.summary(g, static), []
        head["sheets"] = head["sheets"][:40]
        head["board"], head["limits"] = pc.board_info(box, origin=origin), pc.limits(params, box)
    elif view == "text":
        key, rows = "lines", ng.text_lines(g, static, f["refs"], f["sheet"])
    elif view == "forest":
        rows = ng.forest_rows(g, static, f["refs"], f["sheet"])
    elif view == "edges":
        rows = ng.edge_rows(g, static, f["refs"])
    elif view == "clusters":
        rows = ng.cluster_rows(g, static, clusters())
        head = {
            "method": ng.CLUSTERING,
            "note": "suggestions to name and edit; not a plan",
            "board": pc.board_info(box, origin=origin),
        }
    elif view == "blocks":
        if f["plan"] is None and stored is None:  # no plan yet: the candidate clusters, master trees alone
            home: dict[int, str] = {}
            for c in clusters():
                home.update(dict.fromkeys(c.rows, c.id))
            for r, m in g.tree.items():
                home.setdefault(r, static.footprints[m].ref)
            head = {"level": "candidate cluster, else master tree", "source": "clusters"}
            rows = ng.block_rows(g, static, home, pc.BLOCK_ROWS)
        else:
            bk = "b:" + _sha(state, cache_f)
            res = env.graphs.get(bk)
            if res is None:
                res = pc.block_view(g, static, read(f["plan"]))
                if len(res["rows"]) <= GRAPH_CACHE_ROWS:
                    env.graphs.put(bk, res)
            head = {**res["head"], "source": "plan" if f["plan"] is not None else "stored plan"}
            rows = list(res["rows"])
        head["weighting"] = ng.WEIGHTING
        if shown != "all":
            head["rows"] = f"none of {len(rows)} (rows: all lists the group pairs)"
            rows = []
    else:
        ck = "k:" + _sha(state, cache_f)
        res = env.graphs.get(ck)
        if res is None:
            plan = read(f["plan"])
            res = pc.check_plan(g, static, plan.params or params, plan, box)
            if len(res["groups"]) <= GRAPH_CACHE_ROWS:
                env.graphs.put(ck, res)
        head = {k: v for k, v in res.items() if k != "groups"}
        rows = res["groups"]
        if shown != "all":
            kept = [r for r in rows if pc.flagged(r)] if shown == "flagged" else []
            head["rows"] = f"{shown} {len(kept)} of {len(rows)} groups (rows: all lists every group)"
            rows = kept
    total = len(rows)
    page_rows = rows[offset:]
    if head is not None:
        head = json.loads(json.dumps(head))

    def build(chunk: Sequence[Any]) -> JsonDict:
        end = offset + len(chunk)
        out: JsonDict = {"session": s.sid, "graph_state": state, "view": view}
        if head is not None and offset == 0:
            out["head"] = head
        out[key] = list(chunk)
        out["page"] = {
            "total": total,
            "returned": len(chunk),
            "next_cursor": encode_cursor("get_netgraph", state, fh, end, s.sid) if end < total else None,
        }
        if ignored:
            out["ignored_args"] = ignored
        return out

    _, out, fits = fit_rows(build, page_rows, GRAPH_LIMITS.get(view, 200))
    if not fits and head is not None:
        _shrink_head(head)
        _, out, _ = fit_rows(build, page_rows, GRAPH_LIMITS.get(view, 200))
    return out


def t_get_project_docs(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    bp = s.planner_inputs().board_path
    if bp is None:
        raise ServiceError("unavailable", "this session has no project folder")
    try:
        root = pdocs.project_root(Path(bp))
    except pdocs.DocPathError as exc:
        raise ServiceError("unavailable", str(exc)) from None
    filters = {k: args[k] for k in docsearch.ARGS if args.get(k) is not None}
    if args.get("cursor"):  # a page after the first: the cursor remembers what was asked
        _, filters, _ = _open_cursor(env, "get_project_docs", s.sid, args["cursor"], args)
    try:
        v = docsearch.view(root, filters)
    except pdocs.DocPathError as exc:
        raise _bad_args(str(exc)) from None
    _, offset, fh = _planner_page(env, "get_project_docs", s, args, v.state, lambda: filters)
    total = len(v.rows)

    def build(chunk: Sequence[JsonDict]) -> JsonDict:
        end = offset + len(chunk)
        out: JsonDict = {"session": s.sid, **v.head, v.key: list(chunk)}
        out["page"] = {
            "total": total,
            "returned": len(chunk),
            "next_cursor": encode_cursor("get_project_docs", v.state, fh, end, s.sid)
            if end < total
            else None,
        }
        return out

    _, out, _ = fit_rows(build, v.rows[offset:], v.limit)
    return out


def _json_safe(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str, sort_keys=True))


def _fact_items(
    facts: Mapping[str, Any], kinds: Sequence[str] | None, compact: Callable[[str, Any], Any] | None = None
) -> list[JsonDict]:
    items: list[JsonDict] = []
    for kind in sorted(facts):
        if kinds and kind not in kinds:
            continue
        val = _json_safe(facts[kind])
        if isinstance(val, list):
            for el in val:  # pyright: ignore[reportUnknownVariableType]
                data = el if isinstance(el, dict) else {"value": el}
                items.append({"kind": kind, "data": compact(kind, data) if compact else data})
        elif isinstance(val, dict):
            for k in sorted(val):  # pyright: ignore[reportUnknownVariableType]
                items.append({"kind": kind, "data": {"key": k, "value": val[k]}})
        else:
            items.append({"kind": kind, "data": {"value": val}})
    return items


def _planner_static(s: BoardSessionService) -> Any:
    """The static board for the compact views, or ``None`` when the session has none to give."""
    try:
        return s.planner_inputs().static
    except Exception:  # noqa: BLE001 - a view without sheet names is still a view
        _LOG.warning("no static board for the compact views of session %s", s.sid, exc_info=True)
        return None


def t_get_facts(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)

    def mk() -> JsonDict:
        return {"kinds": list(args.get("kinds", [])), "full": bool(args.get("full", False))}

    filters, state_hash, offset, fh, ignored = _paged_current(env, "get_facts", s, args, mk)
    facts = dict(s.facts())
    static = _planner_static(s)
    facts["sheets"] = rv.sheet_rows(static) if static is not None else []  # the kind list stays the same
    available = sorted(facts)
    unknown = [k for k in filters["kinds"] if k not in facts]
    if unknown:
        raise _bad_args(f"kinds: unknown fact kind {unknown[0]!r}; available: {', '.join(available[:30])}")
    compact = None if filters["full"] else rv.fact_compactor(static)
    items = _fact_items(facts, filters["kinds"], compact)
    total = len(items)
    rows = items[offset:]

    def build(chunk: Sequence[JsonDict]) -> JsonDict:
        end = offset + len(chunk)
        out: JsonDict = {
            "session": s.sid,
            "state_hash": state_hash,
            "kinds_available": available,
            "items": list(chunk),
            "page": {
                "total": total,
                "returned": len(chunk),
                "next_cursor": encode_cursor("get_facts", state_hash, fh, end, s.sid)
                if end < total
                else None,
            },
        }
        if ignored:
            out["ignored_args"] = ignored
        return out

    n, out, fits = fit_rows(build, rows, 500)
    if not fits and n == 1:  # one item alone is too large: say so instead of overflowing
        it = rows[0]
        marker = {"kind": it["kind"], "data": {"truncated": True, "chars": size(it)}}
        out = build([marker])
    return out


# ---- tools: actions -------------------------------------------------------------------------------


def _preview_shape(sid: str, raw: Mapping[str, Any], tool: str) -> JsonDict:
    out = _shape(tool, sid, raw)
    v = raw.get("violations") or {}
    new = [compact_violation(x) for x in v.get("new", [])]
    resolved = list(v.get("resolved", []))
    changed = [
        {"id": c["id"], "rule": c.get("rule", ""), "before": c["before"], "after": c["after"]}
        for c in v.get("changed", [])
    ]
    counts = v.get("counts") or {"new": len(new), "resolved": len(resolved), "changed": len(changed)}
    out["violations"] = {
        "counts": {k: int(counts.get(k, 0)) for k in ("new", "resolved", "changed")},
        "new": new[:5],
        "resolved": resolved[:10],
        "changed": changed[:10],
    }
    if out.get("refused") is not None:
        out["refused"] = {
            "code": out["refused"].get("code", ""),
            "refs": list(out["refused"].get("refs", [])),
        }
    if "txn" in out and isinstance(out["txn"], dict):
        out["txn"] = _txn(out["txn"])
    return out


def _shrink_preview(out: JsonDict) -> bool:
    """One shrinking step on a preview / apply result; False when nothing is left to cut."""
    v = out["violations"]
    steps: list[Callable[[], bool]] = []

    def cut_new() -> bool:
        if v["new"]:
            v["new"] = []
            return True
        return False

    def cut_lists() -> bool:
        if len(v["resolved"]) > 3 or len(v["changed"]) > 3:
            v["resolved"], v["changed"] = v["resolved"][:3], v["changed"][:3]
            return True
        return False

    def cut_moves() -> bool:
        did = False
        for r in out.get("resolved", []):
            if len(r["moves"]) > 2:
                r["moves"] = r["moves"][:2]
                did = True
        return did

    def cut_resolved() -> bool:
        if len(out.get("resolved", [])) > 5:
            out["resolved"] = out["resolved"][:5]
            return True
        return False

    def cut_all() -> bool:
        if v["resolved"] or v["changed"]:
            v["resolved"], v["changed"] = [], []
            return True
        return False

    steps = [cut_new, cut_lists, cut_moves, cut_resolved, cut_all]
    for st in steps:
        if st():
            out["truncated"] = True
            return True
    return False


def _action_args(args: JsonDict) -> tuple[list[JsonDict], str | None, bool]:
    actions = [{"tool": a["tool"], "args": dict(a["args"])} for a in args["actions"]]
    return actions, args.get("expected_state_hash"), bool(args.get("auto_legalise", True))


def t_preview_actions(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    info = s.info()
    _not_report(info)
    actions, expected, auto = _action_args(args)
    refuse_unsupported(actions)
    raw = s.preview(actions, expected, auto, ms.actor)
    return _preview_shape(s.sid, raw, "preview_actions")


def _apply(
    env: ToolEnv,
    ms: McpSession,
    s: BoardSessionService,
    actions: list[JsonDict],
    message: str | None,
    expected: str | None,
    auto: bool,
    tool: str,
    allow_hard_increase: bool = False,
    note: Mapping[str, str] | None = None,
) -> JsonDict:
    info = s.info()
    if ms.explicit_txn and not info.get("txn"):
        _reset_txn(ms)  # the board session committed it after the idle timeout
    _write_gate(env, ms, info, step=True, board=s)
    refuse_unsupported(actions)
    raw = s.apply(actions, message, expected, auto, ms.actor, allow_hard_increase, **(note or {}))
    ms.session_steps += 1
    if ms.explicit_txn:
        ms.txn_steps += 1
    out = _preview_shape(s.sid, raw, tool)
    if out.get("state_hash_after"):
        env.note_state(s.sid, out["state_hash_after"])
    return out


def t_apply_actions(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    actions, expected, auto = _action_args(args)
    return _apply(
        env,
        ms,
        s,
        actions,
        args.get("message"),
        expected,
        auto,
        "apply_actions",
        bool(args.get("allow_hard_increase", False)),
        _noted(args),
    )


def t_apply_fix(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    report = s.report()
    v = _find_violation(report, args["violation_id"])
    if v is None:
        raise ServiceError(
            "unknown_violation",
            f"no violation {args['violation_id']} in the current report",
            hint="read the lint report again",
        )
    index = int(args.get("index", 0))
    fixes = v.get("fix", [])
    if index >= len(fixes):
        raise _bad_args(f"index: violation has {len(fixes)} fix entries")
    fix = {"tool": fixes[index]["tool"], "args": dict(fixes[index]["args"])}
    _refuse_routing([fix])
    members = group_of(fix, _crystal_groups(s))
    actions = group_actions(fix, members) if members else [fix]
    check_actions(actions)
    expected = args.get("expected_state_hash")
    auto = bool(args.get("auto_legalise", True))
    if args.get("dry_run"):
        info = s.info()
        _not_report(info)
        refuse_unsupported(actions)
        out = _preview_shape(s.sid, s.preview(actions, expected, auto, ms.actor), "apply_fix")
    else:
        out = _apply(
            env,
            ms,
            s,
            actions,
            None,
            expected,
            auto,
            "apply_fix",
            bool(args.get("allow_hard_increase", False)),
            _noted(args),
        )
    out["fix"] = fix
    if members:
        out["group"] = members
    return out


# ---- tools: transactions --------------------------------------------------------------------------


def _txn_out(tool: str, s: BoardSessionService, raw: Mapping[str, Any]) -> JsonDict:
    out = _shape(tool, s.sid, raw)
    if isinstance(out.get("txn"), dict):
        out["txn"] = _txn(out["txn"])
    return out


def t_begin(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    info = s.info()
    _not_report(info)
    if info.get("txn"):
        if info["txn"].get("state") == "pending":
            raise ServiceError("pending_commit", "a commit is waiting for the person", retryable=True)
        owner = info["txn"].get("owner")
        raise ServiceError(
            "transaction_open",
            "a transaction is already open",
            details={"owner": owner} if owner else None,
            hint="commit or roll back first",
        )
    raw = s.begin(args.get("label"), ms.actor)
    ms.explicit_txn = True
    ms.txn_steps = 0
    return _txn_out("begin", s, raw)


def _finish_txn(ms: McpSession, tool: str, out: JsonDict) -> None:
    _reset_txn(ms)
    rolled = out.get("rollback") is not None or out.get("committed") is False
    if tool == "commit" and not rolled:
        ms.commits += 1
    else:
        ms.rollbacks += 1


def t_commit(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _not_report(s.info())
    out = _txn_out("commit", s, s.commit(ms.actor, **_noted(args)))
    if out.get("pending"):  # neither a commit nor a rollback until the person decides
        _reset_txn(ms)
    else:
        _finish_txn(ms, "commit", out)
    env.note_state(s.sid, out.get("state_hash"))
    return out


def t_rollback(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _not_report(s.info())
    out = _txn_out("rollback", s, s.rollback(ms.actor))
    _finish_txn(ms, "rollback", out)
    env.note_state(s.sid, out.get("state_hash"))
    return out


def t_revert_to(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _write_gate(env, ms, s.info(), board=s)
    out = _txn_out("revert_to", s, s.revert_to(int(args["checkpoint"]), ms.actor))
    _finish_txn(ms, "revert_to", out)
    env.note_state(s.sid, out.get("state_hash"))
    return out


# ---- tools: overlays, selection, jobs, export -----------------------------------------------------


def t_render_overlays(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _write_gate(env, ms, s.info(), board=s)
    spec: JsonDict = {k: args[k] for k in ("tiers", "rules") if k in args}
    spec["top"] = args.get("top", env.config.overlays_top)
    out = _shape("render_overlays", s.sid, s.render_overlays(spec, ms.actor))
    env.note_state(s.sid, out.get("state_hash"))
    return out


def t_clear_overlays(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _write_gate(env, ms, s.info(), board=s)
    return _shape("clear_overlays", s.sid, s.clear_overlays(ms.actor))


def t_select_in_kicad(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    if s.info().get("mode") != "live":
        raise ServiceError("unavailable", "select_in_kicad needs a live KiCad session")
    res = s.select(
        list(args.get("ids", [])),
        list(args.get("refs", [])),
        args.get("violation_id"),
        bool(args.get("zoom", True)),
        **{k: args[k] for k in ("cluster", "sheet") if k in args},
    )
    refs = res.get("selected_refs")
    if refs is None:
        ids = set(res.get("selected", []))
        refs = sorted((c["ref"] for c in s.components() if c.get("id") in ids), key=_natural)
    out: JsonDict = {
        "session": s.sid,
        "selected_refs": list(refs),
        "zoomed": bool(res.get("zoomed", False)),
    }
    if res.get("sheets"):
        out["sheets"] = [{"sheet": x["sheet"], "n": x["n"]} for x in res["sheets"]]
    return out


def t_run_drc(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    if s.info().get("mode") == "report":
        raise ServiceError("unavailable", "a report-only session has no board to check")
    return {"session": s.sid, "job": s.run_drc()}


def _flow_stage(st: Mapping[str, Any]) -> JsonDict:
    return {
        "id": st["id"],
        "status": st["status"],
        "summary": st["summary"],
        "skippable": st["skippable"],
        **({"needs": st["needs"]} if st.get("needs") else {}),
        # an agent cannot press the window's buttons: it gets the tools, commands and steps
        "actions": [a for a in st["actions"] if a["kind"] != "ui"],
    }


def _trim_flow(out: JsonDict) -> None:
    """Bring a long flow under the size budget: first the actions of finished stages, then the text of the
    actions of stages that are not current, then their summaries. ``trimmed`` lists the stages cut."""
    cut: set[str] = set()
    stages: list[JsonDict] = out["stages"]

    def actions(keep: Callable[[JsonDict], list[JsonDict]], only: Callable[[JsonDict], bool]) -> bool:
        changed = False
        for st in stages:
            if st["id"] != out["current"] and only(st) and st["actions"]:
                new = keep(st)
                if new != st["actions"]:
                    st["actions"] = new
                    cut.add(st["id"])
                    changed = True
        return changed

    def labels(st: JsonDict) -> list[JsonDict]:
        return [
            {k: a[k] for k in ("kind", "label", "tool", "prompt", "command") if a.get(k)}
            for a in st["actions"]
        ]

    steps: list[Callable[[], bool]] = [
        lambda: actions(lambda _s: [], lambda st: st["status"] in ("done", "skipped")),
        lambda: actions(labels, lambda _s: True),
        lambda: actions(lambda _s: [], lambda _s: True),
    ]
    for step in steps:
        if size(out) <= BUDGET:
            break
        step()
    for st in stages:
        if size(out) <= BUDGET:
            break
        st["summary"] = str(st["summary"])[:80]
    if cut:
        out["trimmed"] = sorted(cut)


def t_get_flow(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _not_report(s.info())
    raw = s.flow()
    info = s.info()
    b = info.get("board", {})
    stages = [_flow_stage(st) for st in raw["stages"]]
    only = args.get("stage")
    if only is not None:
        stages = [st for st in stages if st["id"] == only]
        if not stages:
            raise _bad_args(
                f"stage: unknown stage {only!r}; stages: {', '.join(st['id'] for st in raw['stages'])}"
            )
    out: JsonDict = {
        "session": s.sid,
        "current": raw["current"],
        "next": raw["next"],
        "stages": stages,
        "running": raw.get("running", {}),
        "board": {
            "footprints": int(b.get("footprints", 0)),
            "held": int(b.get("held", 0)),
            "movable": int(b.get("movable", 0)),
        },
        "pending_bulk_change": _pending_bulk(info),
    }
    if raw.get("found_placement") == "ignore":  # read only: the person's switch in the window
        out["found_placement"] = "ignore"
    if only is None:
        _trim_flow(out)
    return out


def _run_variants(s: BoardSessionService, ms: McpSession, info: JsonDict, args: JsonDict) -> JsonDict:
    """``run_placer`` with ``variants n``: n placement candidates for a person to compare and pick in the
    window. An agent runs and reads them; it has no way to pick or apply one."""
    scope = args.get("scope")
    if scope is not None and not (isinstance(scope, dict) and set(scope) == {"cluster"}):
        raise ServiceError("invalid_arguments", "variants take no scope (the board) or one cluster")
    run_args: JsonDict = {"n": int(args["variants"]), "scope": scope["cluster"] if scope else "board"}
    if "seed" in args:
        run_args["seed"] = int(args["seed"])
    job = s.variants_run(run_args, ms.actor)["job"]
    b = info.get("board", {})
    return {
        "session": s.sid,
        "job": job,
        "variants": int(args["variants"]),
        "movable": int(b.get("movable", 0)),
        "held": int(b.get("held", 0)),
    }


def t_run_placer(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    info = s.info()
    _write_gate(env, ms, info, step=True, board=s)
    cap = int(args.get("time_cap_s", DEFAULT_TIME_CAP_S))
    if args.get("variants") is not None:
        return _run_variants(s, ms, info, args)
    job = s.run_placer(
        args.get("mode"),
        int(args.get("seed", 1)),
        ms.actor,
        time_cap_s=float(cap),
        scope=args.get("scope"),
        slack=str(args.get("slack", "plan")),
        patterns=str(args.get("patterns", "rigid")),
        note=str(args["note"]) if args.get("note") else None,
    )
    launch = s.job(job).get("launch") or {}
    b = info.get("board", {})
    total, movable, held = int(b.get("footprints", 0)), int(b.get("movable", 0)), int(b.get("held", 0))
    pending = _pending_bulk(info)
    out: JsonDict = {
        "session": s.sid,
        "job": job,
        "mode": launch.get("mode", args.get("mode", "improve")),
        "mode_reason": str(launch.get("mode_reason", "given by the caller")),
        "time_cap_s": cap,
        "movable": movable,
        "held": held,
        "pending_bulk_change": pending,
    }
    for key in ("patterns_held", "pattern_notes"):
        if key in launch:
            out[key] = list(launch[key])
    if "part_gap_mm" in launch:
        out["part_gap_mm"] = launch["part_gap_mm"]
    if total and movable * 100 < total * LOW_MOVABLE_PERCENT:
        if pending:
            cause = f"{pending['count']} parts changed in KiCad at once and wait for the person's decision"
        else:
            cause = f"{held} parts are held and {max(0, total - movable - held)} are locked"
        out["warning"] = (
            f"Only {movable} of {total} parts are movable, so the placer can move few parts: {cause}. "
            "Only the person can free them, in the copperlint window: the card "
            '"parts changed in KiCad at once" (Leave movable) or the button Release all holds.'
        )
    return out


JOB_WAIT_POLL_S = 0.2


def _job_mark(raw: Mapping[str, Any]) -> tuple[Any, Any]:
    """What a waiting caller wants to hear about: the status, and the stage of a running placer."""
    pr = raw.get("progress") or {}
    return raw.get("status"), (pr.get("stage_index"), pr.get("stage"))


def t_get_job(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    raw = s.job(args["job"])
    wait = min(max(float(args.get("wait_s", 0)), 0.0), 60.0)
    if wait and raw.get("status") in ("queued", "running"):
        first = _job_mark(raw)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not env.daemon.shutting_down:
            if ms.should_yield is not None and ms.should_yield():
                break
            time.sleep(min(JOB_WAIT_POLL_S, max(deadline - time.monotonic(), 0.0)))
            raw = s.job(args["job"])
            if _job_mark(raw) != first:
                break
    out = _shape("get_job", s.sid, raw)
    out.setdefault("job", args["job"])
    return out


def t_cancel_job(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    out = _shape("cancel_job", s.sid, s.cancel_job(args["job"], ms.actor))
    out.setdefault("job", args["job"])
    return out


def t_request_human_checkpoint(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _not_report(s.info())
    return {"session": s.sid, "job": s.request_checkpoint(args["kind"], args["message"], ms.actor)}


def t_export_copy(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    info = s.info()
    if info.get("mode") != "offline":
        raise ServiceError("unavailable", "export_copy is for offline sessions; use KiCad's own save")
    dest = None
    if args.get("dest_dir") is not None:
        dest = validate_export_dest(
            args["dest_dir"], validate_client_path(info["board"]["path"], (".kicad_pcb",), "board path")
        )
    raw = s.export_copy(dest)
    return {"session": s.sid, "path": str(raw["path"]), "moved_refs": list(raw.get("moved_refs", []))}


# ---- tools: planner ---------------------------------------------------------------------------------

PLANNER_ITEMS = 20


def _planner_page(
    env: ToolEnv,
    tool: str,
    s: BoardSessionService,
    args: JsonDict,
    state_key: str,
    make_filters: Callable[[], JsonDict],
) -> tuple[JsonDict, int, str]:
    """Cursor handling for the planner context pages: ``(filters, offset, filters hash)``."""
    offset = 0
    if args.get("cursor"):
        d, filters, _ = _open_cursor(env, tool, s.sid, args["cursor"], args)
        if d["s"] != state_prefix(state_key):
            raise ServiceError(
                "cursor_expired", "the board, intent or document changed; ask for the first page"
            )
        offset = d["o"]
    else:
        filters = make_filters()
    fh = filter_hash({"_k": tool, **filters})
    env.filters.put(fh, filters)
    return filters, offset, fh


def t_get_planner_context(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    kind: str = args["kind"]
    inputs = s.planner_inputs()
    if kind == "fetch":
        raise planner.refuse_fetch(env.config.documents_fetch, inputs)
    store = planner.doc_store(env.daemon.paths.data_dir)
    extra: JsonDict = {}
    if found_placement(inputs.intent_doc) == "ignore":  # read only: a person's switch in the window
        extra["found_placement"] = {"mode": "ignore", "note": IGNORE_NOTE}
    state_key = inputs.state_hash or planner.intent_hash_of(inputs.intent_doc)

    def mk() -> JsonDict:
        return {
            "kind": kind,
            "refs": list(args.get("refs", [])),
            "sections": list(args.get("sections", [])),
            "doc": args.get("doc"),
            "pages": args.get("pages"),
            "find": args.get("find"),
            "all_parts": bool(args.get("all_parts", False)),
            "full_refs": bool(args.get("full_refs", False)),
        }

    rows: list[JsonDict]
    if kind == "document":
        doc = args.get("doc")
        if doc is None:
            raise _bad_args("doc: is required for kind=document")
        text = store.text(doc)
        if text is None:
            raise ServiceError(
                "unknown_document",
                f"{doc} is not in the document store",
                hint="register a local file: copperlint documents add FILE --mpn PART (fetching is off)",
            )
        if text.error is not None:
            raise ServiceError("unavailable", f"{doc} cannot be read: {text.error} {text.extractor}".strip())
        state_key = doc
        n = len(text.pages)
        extra["doc"] = {"id": doc, "pages": n, "extractor": text.extractor}
        find = args.get("find")
        if find is not None:
            rows = planner.find_rows(text.pages, find)
        else:
            rng = args.get("pages")
            lo = int(rng["from"]) if rng else 1
            hi = int(rng.get("to", lo)) if rng else min(n, lo + 9)
            if hi < lo:
                raise _bad_args("pages: to must not be below from")
            if hi - lo >= 10:
                raise _bad_args("pages: at most 10 pages per call")
            rows = planner.document_units(text.pages, lo, hi)
    elif kind == "parts":
        rows = planner.part_rows(
            inputs,
            store,
            all_parts=bool(args.get("all_parts")),
            refs=list(args.get("refs", [])),
            full_refs=bool(args.get("full_refs")),
        )
        extra["fetch"] = planner.fetch_policy(env.config.documents_fetch, inputs)
    elif kind == "suggestions":
        unknown = [x for x in args.get("sections", []) if x not in LIST_KINDS]
        if unknown:
            raise _bad_args(f"sections: unknown section {unknown[0]!r}; known: {', '.join(LIST_KINDS)}")
        rows = planner.suggestion_rows(
            inputs, list(args.get("sections", [])), list(args.get("refs", [])), full=bool(args.get("refs"))
        )
    elif kind == "unknowns":
        rows = planner.unknown_rows(inputs.report_body)
    elif kind == "kinds":
        rows = planner.kind_rows()
        wanted = set(args.get("refs", []))
        if wanted:
            rows = [r for r in rows if r["rule"] in wanted]
    else:  # verify
        rows = planner.verify_rows(inputs, store, list(args.get("refs", [])))

    _, offset, fh = _planner_page(env, "get_planner_context", s, args, state_key, mk)
    total = len(rows)
    page_rows = rows[offset:]

    def build(chunk: Sequence[JsonDict]) -> JsonDict:
        end = offset + len(chunk)
        return {
            "session": s.sid,
            "kind": kind,
            "state_hash": inputs.state_hash,
            "intent_hash": planner.current_intent_hash(inputs),
            "items": list(chunk),
            "page": {
                "total": total,
                "returned": len(chunk),
                "next_cursor": encode_cursor("get_planner_context", state_key, fh, end, s.sid)
                if end < total
                else None,
            },
            **extra,
        }

    _, out, _ = fit_rows(build, page_rows, 200)
    if not inputs.state_hash:
        out.pop("state_hash")
    return out


def _shrink_proposal(out: JsonDict) -> None:
    """Drop the detail of the result rows (checks, findings, then reasons) until the result fits."""
    for key in ("checks", "findings", "reasons"):
        if size(out) <= BUDGET:
            return
        for r in out["results"]:
            r.pop(key, None)
        out["truncated"] = True


def t_propose_intent(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    entries = [(str(e["section"]), dict(e["entry"])) for e in args.get("entries", [])]
    accept = list(args.get("accept", []))
    withdraw = list(args.get("withdraw", []))
    for i, (section, _) in enumerate(entries):
        if section not in LIST_KINDS:
            raise _bad_args(
                f"entries[{i}].section: {section!r} is not a list section; one of {', '.join(LIST_KINDS)}"
            )
    if len(entries) + len(accept) + len(withdraw) > PLANNER_ITEMS:
        raise _bad_args(f"at most {PLANNER_ITEMS} items in entries, accept and withdraw together")
    _write_gate(env, ms, s.info())
    if not args.get("dry_run", False):
        s.refuse_open_transaction()
    with answer_lock(s.sid):  # as the window's answer and undo: read, merge and write are one step
        inputs = s.planner_inputs()
        store = planner.doc_store(env.daemon.paths.data_dir)
        res = planner.propose(
            inputs,
            store,
            entries=entries,
            accept=accept,
            withdraw=withdraw,
            expected_hash=args.get("expected_intent_hash"),
            dry_run=bool(args.get("dry_run", False)),
        )
        if res.written:
            s.intent_written(res.path)
    out: JsonDict = {
        "session": s.sid,
        "intent_hash_before": res.before,
        "intent_hash_after": res.after,
        "written": res.written,
        "intent_path": str(res.path),
        "results": res.results,
    }
    state = s.info().get("state_hash")
    if state:
        out["state_hash"] = state
        env.note_state(s.sid, state)
    _shrink_proposal(out)
    return out


# ---- staged assembly ------------------------------------------------------------------------------


def t_get_assembly(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _not_report(s.info())
    kind = str(args.get("kind", "card"))
    out = s.get_assembly(
        kind, args.get("cluster"), args.get("cursor"), ms.actor, compact=True, ids=bool(args.get("ids"))
    )
    if out.get("state_hash"):
        env.note_state(s.sid, out["state_hash"])
    return out


def t_assembly_step(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    _write_gate(env, ms, s.info(), step=True, board=s)
    auto = args["answer"] == "auto"
    if auto:  # an auto run may take many steps: cap it to what the session budget has left
        left = max(0, env.config.mcp_max_steps_per_session - ms.session_steps)
        args = {**args, "max_steps": max(1, min(int(args.get("max_steps", 1)), left))}

    def count() -> None:
        with ms.lock:  # each step the run takes, as it takes it (on the run's own thread)
            ms.session_steps += 1

    out = s.assembly_step(
        args, ms.actor, args.get("source"), count if auto else None, should_yield=ms.should_yield
    )
    if not auto and out.get("result") in ("committed", "pending", "rolled_back"):
        with ms.lock:
            ms.session_steps += 1
    if ms.explicit_txn:
        ms.txn_steps += 1
    card = out.get("card")
    if isinstance(card, dict) and card.get("state_hash"):  # pyright: ignore[reportUnknownMemberType]
        env.note_state(s.sid, card["state_hash"])
    return out


class _BatchFailed(ServiceError):
    """A ``propose_assembly`` batch with a failing op: the result has the shape of a successful call
    (``results`` with an ``error`` per failing op, the untouched plan's hashes, ``written: false``) plus
    the top-level ``error``; it is still an error result (``isError``)."""

    def __init__(self, exc: ServiceError, body: JsonDict) -> None:
        super().__init__(exc.code, exc.message, retryable=exc.retryable, http_status=exc.http_status)
        self.body = body

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.body,
            "error": {"code": self.code, "message": self.message, "retryable": self.retryable},
        }


CHECK_CLUSTERS: Final = 60
"""Most cluster entries of a ``check`` in a ``propose_assembly`` result."""


def _cap_check(out: JsonDict, most: int) -> None:
    check: Any = out.get("check")
    if not isinstance(check, dict):
        return
    clusters: dict[str, Any] = check.get("clusters") or {}  # pyright: ignore[reportUnknownVariableType]
    if len(clusters) > most:
        check["clusters"] = dict(list(clusters.items())[:most])
        out["check_more"] = int(out.get("check_more", 0)) + len(clusters) - most


def _cap_kept(out: JsonDict, most: int) -> None:
    kept: Any = out.get("kept_person")
    if not isinstance(kept, dict):
        return
    for key, items in list(kept.items()):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        if isinstance(items, list) and len(items) > most:  # pyright: ignore[reportUnknownArgumentType]
            kept[key] = items[:most]
            kept["truncated"] = True


def _shrink_assembly(out: JsonDict) -> None:
    """Fit a ``propose_assembly`` result in the budget: first the plain ``ok`` results go (counted in
    ``results_omitted``; the ops that failed or report something stay), then the diff lists are cut, then
    only the first failing ops are kept. A ``check`` lists at most ``CHECK_CLUSTERS`` clusters; it and
    ``kept_person`` are cut further when the result is still too long."""
    _cap_check(out, CHECK_CLUSTERS)
    if size(out) <= BUDGET:
        return
    results: list[JsonDict] = list(out.get("results") or [])
    keep = [r for r in results if not r.get("ok") or set(r) - {"index", "op", "ok"}]
    out["results"] = keep
    out["results_omitted"] = int(out.get("results_omitted", 0)) + len(results) - len(keep)
    diff = out.get("diff")
    for cap in (20, 5, 0):
        if size(out) <= BUDGET or not isinstance(diff, dict):
            break
        for k in ("added", "removed", "changed"):
            items = diff.get(k)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(items, list) and len(items) > cap:  # pyright: ignore[reportUnknownArgumentType]
                diff[k] = items[:cap]
                diff["truncated"] = True
    for most in (30, 10, 0):
        if size(out) <= BUDGET:
            break
        _cap_check(out, most)
        _cap_kept(out, most)
    while size(out) > BUDGET and out["results"]:
        out["results"].pop()
        out["results_omitted"] += 1
    if size(out) > BUDGET:
        out["warnings"] = []


def _forbid_reviewed(name: str, args: JsonDict) -> None:
    """``review: reviewed`` is set only by a person in the window: say so before the schema check (which
    allows only skipped) would answer with a bare enum error."""
    ops = args.get("ops") if name == "propose_assembly" else None
    if isinstance(ops, list) and any(
        isinstance(o, dict) and o.get("op") == "review" and o.get("state") == "reviewed"  # pyright: ignore[reportUnknownMemberType]
        for o in ops  # pyright: ignore[reportUnknownVariableType]
    ):
        raise ServiceError(
            "forbidden_review",
            "a person sets reviewed in the window; an MCP client may set the review to skipped",
        )


_REPORT_HEAD: Final = ("plan_hash_after", "doc_hash_after", "written", "dry_run")


def _report_page(sid: str, out: JsonDict, stored: Mapping[str, Any], offset: int, advance: bool) -> None:
    """Add to ``out`` the page of a stored fill report from ``offset`` that fits beside what ``out`` holds
    (``report``, with the summary on the first page, and ``page``). With ``advance`` (a cursor page) at least
    one row goes, cut to fit (``cut: true``) when even it alone is over the budget, so a cursor always moves
    on; else no rows when not even one fits beside the rest of the result."""
    rows: list[Any] = stored["rows"]
    view: str = stored["view"]
    total = len(rows)

    def build(chunk: Sequence[Any]) -> JsonDict:
        end = offset + len(chunk)
        state = stored["head"].get("doc_hash_after") or "sha256:0"
        nxt = encode_cursor("propose_assembly", state, stored["fh"], end, sid) if end < total else None
        return {
            **out,
            "report": asm_report.page(view, stored["summary"] if offset == 0 else None, chunk),
            "page": {"total": total, "offset": offset, "returned": len(chunk), "next_cursor": nxt},
        }

    _, page, fits = fit_rows(build, rows[offset:], total)
    if not fits:
        page = _cut_row(build, rows[offset]) if advance and offset < total else build([])
    out.update(page)


def _cut_row(build: Callable[[Sequence[Any]], JsonDict], row: tuple[str, Mapping[str, Any]]) -> JsonDict:
    """The page of one report row over the budget, its long texts and lists cut (``cut: true``)."""
    section, body = row
    for most in (400, 100, 20, 0):
        cut: JsonDict = {k: v[:most] if isinstance(v, (str, list)) else v for k, v in body.items()}
        page = build([(section, {**cut, "cut": True})])
        if size(page) <= BUDGET:
            return page
    return build([(section, {"cut": True})])


def _attach_report(env: ToolEnv, sid: str, out: JsonDict, report: Mapping[str, Any], args: JsonDict) -> None:
    """Put the first page of the fill report in a ``propose_assembly`` result, in the budget the rest of the
    result leaves; the rest is kept for ``propose_assembly {cursor}``."""
    view = str(args.get("report", "compact"))
    groups = args.get("preview_groups")
    rows = asm_report.rows(report, view, groups if isinstance(groups, list) else None)
    head = {k: out.get(k) for k in _REPORT_HEAD}
    fh = filter_hash({"_k": "propose_assembly", "sid": sid, "view": view, "head": head, "rows": rows})
    stored: JsonDict = {
        "_k": "propose_assembly",
        "sid": sid,
        "rows": rows,
        "view": view,
        "summary": report.get("summary") or {},
        "head": head,
        "fh": fh,
    }
    env.filters.put(fh, stored)
    _report_page(sid, out, stored, 0, advance=False)


def _propose_page(env: ToolEnv, s: BoardSessionService, args: JsonDict) -> JsonDict:
    """``propose_assembly {cursor}``: the next page of the fill report of an earlier call; reads only and
    writes nothing (``written: false``; the earlier call's hashes are under ``of_call``)."""
    if any(k in args for k in ("start", "ops", "plan")):
        raise ServiceError(
            "invalid_arguments", "a cursor continues the report of an earlier call: send it alone"
        )
    d, stored, ignored = _open_cursor(env, "propose_assembly", s.sid, args["cursor"], args)
    if "_k" not in stored:  # another tool's query under a forged cursor
        raise ServiceError("cursor_expired", "cursor expired; fetch the first page again")
    out: JsonDict = {"session": s.sid, "written": False, "of_call": dict(stored["head"])}
    if ignored:
        out["ignored_args"] = ignored
    _report_page(s.sid, out, stored, d["o"], advance=True)
    return out


def t_propose_assembly(env: ToolEnv, ms: McpSession, args: JsonDict) -> JsonDict:
    s = _session(env, ms, args)
    if "cursor" in args:
        return _propose_page(env, s, args)
    _write_gate(env, ms, s.info(), board=s)
    try:
        out = s.propose_assembly(args, ms.actor, should_yield=ms.should_yield)
        report = out.pop("report", None)
        if "check" in out or "kept_person" in out:
            _shrink_assembly(out)
        if isinstance(report, dict):
            _shrink_assembly(out)  # the rest of the result first; the report pages
            _attach_report(env, s.sid, out, report, args)  # pyright: ignore[reportUnknownArgumentType]
        return out
    except ServiceError as exc:
        det = exc.details or {}
        if "results" not in det:
            raise
        before = det.get("plan_hash_before")
        body: JsonDict = {
            "session": s.sid,
            "written": False,
            "dry_run": bool(det.get("dry_run", args.get("dry_run", False))),
            "plan_hash_before": before,
            "plan_hash_after": before,
            "doc_hash_before": det.get("doc_hash_before"),
            "doc_hash_after": det.get("doc_hash_before"),
            "results": det["results"],
            "diff": {"added": [], "removed": [], "changed": []},
        }
        _shrink_assembly(body)
        raise _BatchFailed(exc, body) from exc


HANDLERS: dict[str, Handler] = {  # by operation (``schemas.operation``): a merged tool has several
    "list_sessions": t_list_sessions,
    "open_session": t_open_session,
    "get_board_summary": t_get_board_summary,
    "get_lint_report": t_get_lint_report,
    "get_violation": t_get_violation,
    "get_components": t_get_components,
    "get_facts": t_get_facts,
    "preview_actions": t_preview_actions,
    "apply_actions": t_apply_actions,
    "apply_fix": t_apply_fix,
    "begin": t_begin,
    "commit": t_commit,
    "rollback": t_rollback,
    "revert_to": t_revert_to,
    "render_overlays": t_render_overlays,
    "clear_overlays": t_clear_overlays,
    "select_in_kicad": t_select_in_kicad,
    "run_drc": t_run_drc,
    "get_flow": t_get_flow,
    "run_placer": t_run_placer,
    "get_job": t_get_job,
    "cancel_job": t_cancel_job,
    "request_human_checkpoint": t_request_human_checkpoint,
    "export_copy": t_export_copy,
    "get_planner_context": t_get_planner_context,
    "propose_intent": t_propose_intent,
    "get_assembly": t_get_assembly,
    "get_pins": t_get_pins,
    "get_placement_map": t_get_placement_map,
    "get_board_digest": t_get_board_digest,
    "get_project_docs": t_get_project_docs,
    "get_netgraph": t_get_netgraph,
    "assembly_step": t_assembly_step,
    "propose_assembly": t_propose_assembly,
}


# ---- entry point ----------------------------------------------------------------------------------


def _finalize(name: str, out: JsonDict) -> JsonDict:
    """Bring an over-long result under the size budget or fail loudly."""
    if size(out) <= BUDGET:
        return out
    if name in ("preview_actions", "apply_actions", "apply_fix"):
        while size(out) > BUDGET and _shrink_preview(out):
            pass
    elif name == "propose_assembly":
        _shrink_assembly(out)
    elif name == "get_violation":
        v = out["violation"]
        v.pop("ids", None)
        v["hint"] = v["hint"][:300]
        v["fix"] = v["fix"][:3]
        out["fixes"] = out["fixes"][:3]
    if size(out) > BUDGET:
        raise ServiceError("internal", f"the result of {name} is too large", http_status=500)
    return out


def call_tool(env: ToolEnv, ms: McpSession, name: str, arguments: JsonDict) -> tuple[JsonDict, bool]:
    """Run a tool, or an old tool name (an alias): ``(output object, is_error)``. Never raises."""
    t0 = time.monotonic()
    try:
        tool, args = resolve_call(name, arguments)
        op = schemas.operation(tool, args)
        out = _finalize(op, HANDLERS[op](env, ms, args))
        return out, False
    except ServiceError as exc:
        err = exc.to_dict()
        if size(err) > BUDGET:
            err["error"].pop("details", None)
        return err, True
    except Exception:  # noqa: BLE001 - a tool must never take the daemon down
        env.logger.error("mcp tool %s failed", name, exc_info=True)
        return ServiceError("internal", "internal error; see the daemon log").to_dict(), True
    finally:
        with ms.lock:
            ms.busy_s += time.monotonic() - t0
