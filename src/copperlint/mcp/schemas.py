"""Tool catalogue of the MCP server: input and output JSON Schemas (2020-12), single source.

``tool_list()`` is what ``tools/list`` returns; a test compares its dump with a committed golden file.
Every schema is self contained (``$defs`` are embedded, only the ones a tool uses). Output schemas are
``{"type": "object", "anyOf": [<success>, <error>]}`` so error results validate too.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

Schema = dict[str, Any]

# ---- schema building blocks ---------------------------------------------------------------------------

_S: Final[Schema] = {"type": "string"}
_I: Final[Schema] = {"type": "integer"}
_N: Final[Schema] = {"type": "number"}
_B: Final[Schema] = {"type": "boolean"}


def ref(name: str) -> Schema:
    return {"$ref": f"#/$defs/{name}"}


def arr(items: Schema, **extra: Any) -> Schema:
    return {"type": "array", "items": items, **extra}


def obj(props: dict[str, Schema], required: list[str] | None = None, **extra: Any) -> Schema:
    out: Schema = {"type": "object", "additionalProperties": False, "properties": props}
    if required:
        out["required"] = required
    out.update(extra)
    return out


def nullable(s: Schema) -> Schema:
    return {"anyOf": [s, {"type": "null"}]}


_STRS = arr(_S)

DEFS: Final[dict[str, Schema]] = {
    "session": {"type": "string", "pattern": "^s[1-9][0-9]{0,5}$"},
    "hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
    "cursor": {"type": "string", "minLength": 1, "maxLength": 256},
    "violationId": {"type": "string", "pattern": "^[A-Z][A-Za-z0-9_-]*:[0-9a-f]{12}$"},
    "ref": {"type": "string", "minLength": 1, "maxLength": 64},
    "cid": {
        "type": "string",
        "minLength": 1,
        "maxLength": 512,
        "description": "component id: symbol path or fp:<uuid>",
    },
    "mm": {"type": "number", "minimum": -2000, "maximum": 2000},
    "deg": {"type": "number", "minimum": -360, "maximum": 360},
    "edge": {"enum": ["N", "E", "S", "W"]},
    "asmKind": {
        "enum": [
            "power",
            "clock",
            "analog_fe",
            "converter",
            "reference",
            "digital",
            "connector",
            "glue",
            "block",
            "protection",
            "switch",
            "relay",
            "driver",
            "indicator",
            "passive_network",
        ]
    },
    "asmDomain": {"enum": ["analog", "digital", "power", "mixed", None]},
    "score": obj(
        {
            "hard": {"type": "integer", "minimum": 0},
            "hard_magnitude_mm": {"type": "number", "minimum": 0},
            "soft_cost": {"type": "number", "minimum": 0},
        },
        ["hard", "hard_magnitude_mm", "soft_cost"],
    ),
    "delta": obj(
        {"hard": _I, "hard_magnitude_mm": _N, "soft_cost": _N}, ["hard", "hard_magnitude_mm", "soft_cost"]
    ),
    "pose": obj({"x_mm": _N, "y_mm": _N, "rot_deg": _N}, ["x_mm", "y_mm", "rot_deg"]),
    "error": obj(
        {
            "error": obj(
                {
                    "code": _S,
                    "message": _S,
                    "retryable": _B,
                    "hint": _S,
                    "details": {"type": "object"},
                },
                ["code", "message", "retryable"],
            )
        },
        ["error"],
    ),
    "cviolation": obj(
        {
            "id": ref("violationId"),
            "rule": _S,
            "tier": {"enum": ["HARD", "SOFT"]},
            "prio": {"enum": ["P1", "P2", "P3"]},
            "refs": _STRS,
            "ids": _STRS,
            "measured": _N,
            "limit": {"type": ["number", "null"]},
            "unit": _S,
            "at_mm": arr(_N, minItems=2, maxItems=2),
            "magnitude_mm": _N,
            "cost": _N,
            "side": {"enum": ["top", "bottom", "both"]},
            "pins": _STRS,
            "hint": _S,
            "fix": arr(
                {
                    "type": "object",
                    "required": ["tool", "args"],
                    "properties": {
                        "tool": _S,
                        "args": {"type": "object"},
                        "executable": _B,
                        "needs": {"enum": ["routing", "unavailable"]},
                        "group": _STRS,
                    },
                }
            ),
            "limit_layer": {"enum": ["instance", "board", "ruleset", "fab", "default"]},
            "limit_entry": _S,
            "fixable": _B,
            "group": _STRS,
            "stale_routing": _B,
            "truncated": _B,
        },
        ["id", "rule", "tier", "refs", "measured", "limit", "unit", "hint", "fix", "fixable"],
    ),
    "txn": obj(
        {
            "id": _I,
            "state": {"enum": ["open", "pending", "committed", "rolled_back", "reverted", "interrupted"]},
            "steps": _I,
            "auto": _B,
            "hard_before": _I,
            "hard_after": _I,
        },
        ["id", "state", "steps", "auto"],
    ),
    "rollback": obj(
        {"restored_refs": _STRS, "conflict_refs": _STRS, "removed": _I, "recreated": _I, "exact": _B},
        ["restored_refs", "conflict_refs", "removed", "recreated", "exact"],
    ),
    "page": obj(
        {"total": _I, "returned": _I, "next_cursor": {"type": ["string", "null"]}},
        ["total", "returned", "next_cursor"],
    ),
    "clusterId": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_.:-]{0,47}$"},
    "stepId": {"type": "string", "pattern": "^(st|fl|fi):[A-Za-z0-9_.:-]{1,48}:[1-9][0-9]{0,2}$"},
    "slackMm": {"type": "number", "minimum": 0, "maximum": 50},
    "action": {
        "type": "object",
        "required": ["tool", "args"],
        "additionalProperties": False,
        "properties": {
            "tool": {
                "enum": [
                    "move_to",
                    "nudge",
                    "move_inward",
                    "move_out",
                    "rotate",
                    "place_adjacent",
                    "swap",
                    "snap_to_edge",
                    "legalise",
                    "lock",
                    "flip",
                    "pack_and_lock_group",
                    "apply_pattern",
                    "resize_outline",
                    "adjust_region",
                    "run_placer",
                ]
            },
            "args": {"type": "object"},
        },
        "description": (
            "Like a fix entry; part by ref or id. args: move_to {x_mm,y_mm,rot_deg?}; "
            "nudge|move_inward|move_out {dx_mm,dy_mm}; rotate {rot_deg}; place_adjacent "
            "{target_ref|target_id,target_pin?,side?}; swap {target_ref|target_id}; snap_to_edge {side}; "
            "legalise {max_radius_mm?}; lock {}; apply_pattern {entry,channels?,conflict?} (no part)."
        ),
    },
}

# ---- action argument branches (validated in code for exact messages) --------------------------------

_WHO: Final[dict[str, Schema]] = {"ref": ref("ref"), "id": ref("cid")}
_TARGET: Final[dict[str, Schema]] = {"target_ref": ref("ref"), "target_id": ref("cid")}

ACTION_ARGS: Final[dict[str, Schema]] = {
    "move_to": obj({**_WHO, "x_mm": ref("mm"), "y_mm": ref("mm"), "rot_deg": ref("deg")}, ["x_mm", "y_mm"]),
    "nudge": obj({**_WHO, "dx_mm": ref("mm"), "dy_mm": ref("mm")}, ["dx_mm", "dy_mm"]),
    "move_inward": obj({**_WHO, "dx_mm": ref("mm"), "dy_mm": ref("mm")}, ["dx_mm", "dy_mm"]),
    "move_out": obj({**_WHO, "dx_mm": ref("mm"), "dy_mm": ref("mm")}, ["dx_mm", "dy_mm"]),
    "rotate": obj({**_WHO, "rot_deg": ref("deg")}, ["rot_deg"]),
    "place_adjacent": obj(
        {**_WHO, **_TARGET, "target_pin": {"type": "string", "maxLength": 32}, "side": ref("edge")}
    ),
    "swap": obj({**_WHO, **_TARGET}),
    "snap_to_edge": obj({**_WHO, "side": ref("edge")}, ["side"]),
    "legalise": obj({**_WHO, "max_radius_mm": {"type": "number", "minimum": 0.1, "maximum": 20}}),
    "lock": obj({**_WHO}),
    "pack_and_lock_group": obj(
        {
            "who": {"type": "string", "minLength": 1, "maxLength": 512},
            "members": arr({"type": "string", "minLength": 1, "maxLength": 512}, minItems=1, maxItems=40),
            "lock": {"type": "boolean", "default": False},
        },
        ["who", "members"],
    ),
    "flip": obj({**_WHO, "side": {"enum": ["top", "bottom"]}}),
    "apply_pattern": obj(
        {
            "entry": {"type": "string", "minLength": 1, "maxLength": 128},
            "channels": arr({"type": "string", "minLength": 1, "maxLength": 32}, minItems=1, maxItems=64),
            "conflict": {"enum": ["skip", "move"], "default": "skip"},
        },
        ["entry"],
    ),
}
"""Branches with a known shape. The ``not_implemented`` tools take any object."""

NOT_IMPLEMENTED_ACTIONS: Final = ("resize_outline", "adjust_region", "run_placer")
UNSUPPORTED_ACTIONS: Final = ("flip",)
EXECUTABLE_ACTIONS: Final = tuple(
    t for t in ACTION_ARGS if t not in UNSUPPORTED_ACTIONS
)  # fix entries with these tools can be applied
XOR_WHO: Final = (("ref", "id"),)
XOR_TARGET: Final = {"place_adjacent": ("target_ref", "target_id"), "swap": ("target_ref", "target_id")}

# ---- tools ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolDef:
    name: str
    description: str
    input: Schema
    output: Schema
    writes: bool = False
    idempotent: bool = False


def _in(props: dict[str, Schema] | None = None, required: list[str] | None = None, **extra: Any) -> Schema:
    # inline, not a $ref: a $defs entry per tool made the list about 1 kB longer
    p: dict[str, Schema] = {"session": copy.deepcopy(DEFS["session"])}
    p.update(props or {})
    return obj(p, required, **extra)


def _out(props: dict[str, Schema], required: list[str] | None = None) -> Schema:
    p = {"session": ref("session"), **props}
    req = ["session", *(required if required is not None else [k for k in props])]
    return obj(p, req)


_BULK_OUT = obj(
    {"count": _I, "refs": arr(_S), "at": _N, "window_action": _S}, ["count", "refs", "at", "window_action"]
)
_JOB: Schema = {"type": "string", "pattern": "^job-[1-9][0-9]*$"}
_JOB_OUT = _out(
    {
        "job": _S,
        "kind": {"enum": ["drc", "place", "checkpoint", "assembly"]},
        "status": {"enum": ["queued", "running", "done", "failed", "cancelled"]},
        "progress": {  # placer: the listed keys; an assembly job adds its own (n, of, step_id, steps)
            "type": "object",
            "properties": {
                "stage": _S,
                "stage_index": _I,
                "stages": _I,
                "candidates_used": _I,
                "candidates_max": _I,
                "elapsed_s": _N,
            },
        },
        "result": {"type": "object"},
        "error": obj({"code": _S, "message": _S, "details": {"type": "object"}}, ["code", "message"]),
    },
    ["job", "kind", "status"],
)

_SCORE_STATE = {"state_hash": ref("hash"), "score": ref("score")}
_SUMMARY_OUT = _out(
    {
        "mode": {"enum": ["live", "offline", "report"]},
        "connection": _S,
        "board": obj(
            {
                "name": _S,
                "footprints": _I,
                "nets": _I,
                "locked": _I,
                "held": _I,
                "movable": _I,
                "outline_bbox_mm": nullable(arr(_N, minItems=4, maxItems=4)),
                "overlay_layer": {"type": ["string", "null"]},
            },
            ["name", "footprints", "nets", "locked", "held", "movable", "outline_bbox_mm", "overlay_layer"],
        ),
        "pending_bulk_change": nullable(_BULK_OUT),
        "state_hash": ref("hash"),
        "placement_hash": ref("hash"),
        "score": ref("score"),
        "txn": nullable(ref("txn")),
        "checkpoints": arr(
            obj({"id": _I, "label": _S, "hard": {"type": ["integer", "null"]}}, ["id", "label", "hard"])
        ),
        "agent": obj(
            {"paused": _B, "escalated": _B, "steps_left_txn": _I, "steps_left_session": _I},
            ["paused", "escalated", "steps_left_txn", "steps_left_session"],
        ),
        "overlays": obj({"count": _I, "stale": _B}, ["count", "stale"]),
        "drc": obj({"state": _S}, ["state"]),
    }
)
_OPEN_OUT = copy.deepcopy(_SUMMARY_OUT)
_OPEN_OUT["properties"].update({"already_open": _B, "unapplied_edits": _B, "replaced": _S, "note": _S})
_OPEN_OUT["required"] = [*_OPEN_OUT["required"], "already_open", "unapplied_edits"]

_VIOLATION_FULL = copy.deepcopy(DEFS["cviolation"])
_VIOLATION_FULL["properties"]["nets"] = _STRS
_VIOLATION_FULL["properties"]["limit_source"] = {"type": "object"}

_COUNTS = obj({"new": _I, "resolved": _I, "changed": _I}, ["new", "resolved", "changed"])

_PREVIEW_PROPS: dict[str, Schema] = {
    "state_hash_before": ref("hash"),
    "state_hash_after": ref("hash"),
    "resolved": arr(
        obj(
            {
                "index": _I,
                "tool": _S,
                "moves": arr(obj({"ref": _S, "from": ref("pose"), "to": ref("pose")}, ["ref", "from", "to"])),
                "legalised": _B,
                "legalise_failed": _B,
                "error": nullable(obj({"code": _S, "message": _S}, ["code", "message"])),
                "pattern": obj(
                    {
                        "entry": _S,
                        "moved": _I,
                        "skipped": arr(obj({"ref": _S, "reason": _S}, ["ref", "reason"])),
                        "notes": _STRS,
                    },
                    ["entry", "moved", "skipped", "notes"],
                ),
            },
            ["index", "tool", "moves", "legalised", "legalise_failed", "error"],
        )
    ),
    "refused": nullable(obj({"code": _S, "refs": _STRS}, ["code", "refs"])),
    "score_before": ref("score"),
    "score_after": ref("score"),
    "delta": ref("delta"),
    "improves": _B,
    "would_raise_hard": _B,
    "legalise_failed": _B,
    "legalise_failed_refs": _STRS,
    "stale_routing": obj(
        {"count": _I, "cost": _N, "refs": _STRS, "soft_cost_without": _N},
        ["count", "cost", "refs", "soft_cost_without"],
    ),
    "violations": obj(
        {
            "counts": _COUNTS,
            "new": arr(ref("cviolation")),
            "resolved": arr(ref("violationId")),
            "changed": arr(
                obj(
                    {"id": ref("violationId"), "rule": _S, "before": _N, "after": _N},
                    ["id", "rule", "before", "after"],
                )
            ),
        },
        ["counts", "new", "resolved", "changed"],
    ),
    "truncated": _B,
}
_PREVIEW_REQUIRED = [k for k in _PREVIEW_PROPS if k not in ("truncated", "stale_routing")]
_APPLY_PROPS: dict[str, Schema] = {
    "applied": _B,
    "txn_state": {"enum": ["none", "open", "pending", "committed", "rolled_back"]},
    "predicted": obj({"state_hash": ref("hash"), "score": ref("score")}, ["state_hash", "score"]),
    "step": obj({"moved_refs": _STRS, "unchanged_refs": _STRS}, ["moved_refs", "unchanged_refs"]),
    "txn": nullable(ref("txn")),
    "checkpoint": _I,
    "prediction_matched": _B,
    "rollback": nullable(ref("rollback")),
    "overlays": obj({"refreshed": _B, "count": _I}, ["refreshed", "count"]),
}
_ACTION_LIST = arr(ref("action"), minItems=1, maxItems=20)
_ACTION_INPUT: dict[str, Schema] = {
    "actions": _ACTION_LIST,
    "expected_state_hash": ref("hash"),
    "auto_legalise": {"type": "boolean", "default": True},
}
_NOTE: dict[str, Schema] = {"note": {"type": "string", "maxLength": 200}}
"""Why the agent does this, for the person: logged and shown in the window."""
_ALLOW_RAISE: dict[str, Schema] = {"allow_hard_increase": {"type": "boolean", "default": False}}
_COMMIT_PROPS: dict[str, Schema] = {
    "txn": ref("txn"),
    "committed": _B,
    "hard_before": _I,
    "hard_after": _I,
    "rollback": nullable(ref("rollback")),
    **_SCORE_STATE,
}

_SESSION_ROW = obj(
    {
        "session": ref("session"),
        "mode": _S,
        "board_name": _S,
        "connection": _S,
        "state_hash": nullable(ref("hash")),
        "score": nullable(ref("score")),
        "txn_open": _B,
    },
    ["session", "mode", "board_name", "connection", "state_hash", "score", "txn_open"],
)

_BY_RULE = {
    "type": "object",
    "additionalProperties": obj({"count": _I, "cost": _N, "magnitude_mm": _N}, ["count"]),
}

_LINT_OUT = _out(
    {
        "state_hash": ref("hash"),
        "summary": obj(
            {
                "hard": _I,
                "hard_magnitude_mm": _N,
                "soft_cost": _N,
                "by_rule": _BY_RULE,
                "clean_rules": _STRS,
                "inactive_rules": arr(obj({"rule": _S, "reason": _S}, ["rule", "reason"])),
                "unjudged": arr(
                    obj(
                        {"rule": _S, "kind": _S, "refs": _STRS, "detail": _S},
                        ["rule", "kind", "refs", "detail"],
                    )
                ),
                "unknowns": _I,
                "manual": obj(
                    {"unattested": _I, "attested": _I, "stale": _I, "failed": _I},
                    ["unattested", "attested", "stale", "failed"],
                ),
                "coverage": obj(
                    {"checked": _I, "catalog_rows": _I, "manual": _I},
                    ["checked", "catalog_rows", "manual"],
                ),
                "excluded_nets": arr(_S, maxItems=20),
                "excluded_nets_total": _I,
                "overrides": obj(
                    {k: _I for k in ("applied", "shadowed", "unused", "stale", "inactive")},
                    ["applied", "shadowed", "unused", "stale", "inactive"],
                ),
                "drc": obj({"state": _S, "hard": _I}, ["state"]),
            },
            [
                "hard",
                "hard_magnitude_mm",
                "soft_cost",
                "by_rule",
                "clean_rules",
                "inactive_rules",
                "unjudged",
                "unknowns",
                "manual",
                "coverage",
                "excluded_nets",
                "excluded_nets_total",
                "drc",
            ],
        ),
        "since": obj(
            {
                "base": ref("hash"),
                "available": _B,
                "counts": _COUNTS,
                "new": arr(ref("violationId")),
                "resolved": arr(ref("violationId")),
                "changed": arr(
                    obj(
                        {"id": ref("violationId"), "before": _N, "after": _N},
                        ["id", "before", "after"],
                    )
                ),
            },
            ["base", "available"],
        ),
        "violations": arr(ref("cviolation")),
        "stale_routing": obj({"count": _I, "cost": _N, "refs": _STRS}, ["count", "cost", "refs"]),
        "needs_sim": arr(
            obj(
                {
                    "id": _S,
                    "rule": _S,
                    "victim": _S,
                    "aggressor": _S,
                    "link": _S,
                    "layers": _STRS,
                    "coupled_mm": _N,
                    "allow_mm": _N,
                    "gap_mm": _N,
                    "reasons": _STRS,
                },
                ["id", "rule", "victim", "aggressor"],
            )
        ),
        "needs_sim_total": _I,
        "needs_sim_more": _S,
        "needs_sim_next": ref("cursor"),
        "group_fixes": arr(
            obj(
                {
                    "rule": _S,
                    "refs": _STRS,
                    "actions": arr(obj({"tool": _S, "args": {"type": "object"}}, ["tool", "args"])),
                    "more": _I,
                },
                ["rule", "refs", "actions", "more"],
            )
        ),
        "page": ref("page"),
        "overview": obj(
            {
                "hard": _I,
                "hard_magnitude_mm": _N,
                "soft_cost": _N,
                "findings": _I,
                "by_tier": {"type": "object"},
                "hard_outline": obj({"count": _I, "refs": _STRS}, ["count", "refs"]),
                "top_parts": arr(obj({"ref": _S, "findings": _I}, ["ref", "findings"])),
            },
            ["hard", "hard_magnitude_mm", "soft_cost", "findings", "by_tier", "hard_outline"],
        ),
        "ignored_args": _STRS,
    },
    ["state_hash", "violations", "page"],
)

_VIOLATION_OUT = _out(
    {
        "state_hash": ref("hash"),
        "violation": _VIOLATION_FULL,
        "fixes": arr(
            obj(
                {
                    "index": _I,
                    "tool": _S,
                    "args": {"type": "object"},
                    "executable": _B,
                    "reason": _S,
                    "needs": {"enum": ["routing"]},
                    "group": _STRS,
                    "actions": arr(ref("action")),
                },
                ["index", "tool", "args", "executable"],
            )
        ),
    }
)

_PREVIEW_OUT = _out(_PREVIEW_PROPS, _PREVIEW_REQUIRED)
_APPLY_OUT = _out(
    {**_PREVIEW_PROPS, **_APPLY_PROPS},
    [*_PREVIEW_REQUIRED, *(k for k in _APPLY_PROPS if k != "rollback")],
)
_BEGIN_OUT = _out({"txn": ref("txn"), "checkpoint": _I, **_SCORE_STATE})
_COMMIT_OUT = _out({**_COMMIT_PROPS, "pending": _B, "hard_now": _I}, list(_COMMIT_PROPS))
_ROLLBACK_OUT = _out(
    {k: v for k, v in _COMMIT_PROPS.items() if k not in ("committed", "hard_before", "hard_after")}
    | {"rollback": ref("rollback")}
)
_RENDER_OUT = _out({"layer": _S, "created": _I, "deleted": _I, "state_hash": ref("hash")})
_CLEAR_OUT = _out({"deleted": _I, "missing": _I})

TXN_OPS: Final = {"begin": "begin", "commit": "commit", "rollback": "rollback", "revert": "revert_to"}
"""``transaction`` op to the operation (the tool name it had before the merge)."""
OVERLAY_OPS: Final = {"render": "render_overlays", "clear": "clear_overlays"}

TOOLS: tuple[ToolDef, ...] = (
    ToolDef(
        "list_sessions",
        "List open board sessions (id, mode, board, connection, score, txn_open).",
        _in(),
        obj({"sessions": arr(_SESSION_ROW)}, ["sessions"]),
    ),
    ToolDef(
        "open_session",
        "Open a board session: live (KiCad socket) or offline (board_path, intent_path?). Returns the "
        "summary. An open board gives its session back (already_open, unapplied_edits, note); fresh: true "
        "closes it and reads the file again.",
        _in(
            {
                "mode": {"enum": ["live", "offline"]},
                "kicad_socket": {"type": "string", "maxLength": 1024},
                "board_path": {"type": "string", "maxLength": 4096},
                "intent_path": {"type": "string", "maxLength": 4096},
                "fab": {"type": "string", "maxLength": 256},
                "project_exclusions": {
                    "type": "boolean",
                    "description": "Apply the project's DRC exclusions as exempt HARD-OVERLAP limits "
                    "(default true; false lists every overlap).",
                },
                "fresh": {"type": "boolean", "default": False},
            },
            ["mode"],
            allOf=[
                {"if": {"properties": {"mode": {"const": "offline"}}}, "then": {"required": ["board_path"]}}
            ],
        ),
        _OPEN_OUT,
        writes=True,
        idempotent=True,
    ),
    ToolDef(
        "get_board_summary",
        "Board counts, connection, score, open transaction, checkpoints and the step budgets left.",
        _in(),
        _SUMMARY_OUT,
    ),
    ToolDef(
        "get_lint_report",
        "Lint report. Summary: by_rule (rules with findings), clean_rules (found nothing), inactive_rules "
        "(could not run), unjudged (parts a rule skipped). Fixable violations first, 6000 chars a page: "
        "follow page.next_cursor. Filters: tier, rule, refs, priority, actionable_only; since_hash adds "
        "new/resolved/changed. stale_routing: routing findings on parts moved since open. "
        "group_fixes (first page): one action set per rule whose findings repeat one fix, for "
        'apply_actions. view="summary": under 1 kB (counts by tier and rule, outline-finding parts, top '
        "10 parts); use it first on a big board. needs_sim: coupled runs to simulate; cursor=needs_sim_next "
        "pages the rest. A cursor takes no other argument. violation: <id> alone "
        "(since_hash: did it exist there) gives that finding in full (ids, nets, pins) with its fixes; "
        "apply_fix takes the fix index (a fix with group moves its parts together).",
        _in(
            {
                "view": {"enum": ["full", "summary"], "default": "full"},
                "rule": arr(_S, maxItems=20),
                "tier": {"enum": ["HARD", "SOFT"]},
                "priority": {"enum": ["P1", "P2", "P3"]},
                "refs": arr(ref("ref"), maxItems=20),
                "top": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                "since_hash": ref("hash"),
                "include_ids": {"type": "boolean", "default": False},
                "include_drc": {"type": "boolean", "default": False},
                "actionable_only": {"type": "boolean", "default": False},
                "cursor": ref("cursor"),
                "violation": ref("violationId"),
            }
        ),
        _LINT_OUT,
    ),
    ToolDef(
        "get_components",
        "Component poses (KiCad board mm, degrees), locks, holds, boxes; by refs or near a point; paged. "
        "selected: KiCad's selection (schematic picks count under the project manager; deselects there "
        "do not).",
        _in(
            {
                "refs": arr(ref("ref"), maxItems=50),
                "near": obj(
                    {
                        "x_mm": ref("mm"),
                        "y_mm": ref("mm"),
                        "radius_mm": {"type": "number", "exclusiveMinimum": 0, "maximum": 200},
                    },
                    ["x_mm", "y_mm", "radius_mm"],
                ),
                "selected": _B,
                "include_ids": {"type": "boolean", "default": True},
                "cursor": ref("cursor"),
            }
        ),
        _out(
            {
                "state_hash": ref("hash"),
                "selection": {"type": "object"},
                "components": arr(
                    obj(
                        {
                            "ref": _S,
                            "id": _S,
                            "x_mm": _N,
                            "y_mm": _N,
                            "rot_deg": _N,
                            "side": {"enum": ["top", "bottom"]},
                            "locked": _B,
                            "held": _B,
                            "bbox_mm": arr(_N, minItems=4, maxItems=4),
                            "pkg": _S,
                            "value": _S,
                        },
                        ["ref", "x_mm", "y_mm", "rot_deg", "side", "locked", "held", "bbox_mm", "pkg"],
                    )
                ),
                "page": ref("page"),
            },
            ["state_hash", "components", "page"],
        ),
    ),
    ToolDef(
        "get_pins",
        "Pins, paged. ref: a part's pins {pad, name, type, net}. net: pins on a net {ref, pad, name, type}.",
        _in(
            {
                "ref": ref("ref"),
                "net": {"type": "string", "minLength": 1, "maxLength": 200},
                "cursor": ref("cursor"),
            },
            anyOf=[{"required": ["ref"]}, {"required": ["net"]}],
        ),
        _out(
            {
                "state_hash": ref("hash"),
                "part": {"type": "object"},
                "net": {"type": "object"},
                "pins": arr({"type": "object"}),
                "page": ref("page"),
            },
            ["pins", "page"],
        ),
    ),
    ToolDef(
        "get_placement_map",
        "Read only: how the lint key changes if one part's origin moves to each grid point near it. rows: "
        "one char per cell. Pick a cell, then apply_actions (preview first). Locked parts: no map.",
        _in(
            {
                "ref": ref("ref"),
                "id": {"type": "string", "minLength": 1, "maxLength": 512},
                "rot_deg": {"enum": [0, 90, 180, 270]},
                "pitch_mm": {"enum": [0.25, 0.5, 1, 2], "default": 0.5},
                "radius_mm": {"type": "integer", "minimum": 1, "maximum": 25, "default": 8},
                "exact_cells": {"type": "integer", "minimum": 0, "maximum": 16, "default": 8},
                "best": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            anyOf=[{"required": ["ref"]}, {"required": ["id"]}],
        ),
        _out(
            {
                "state_hash": ref("hash"),
                "ref": _S,
                "pose": obj(
                    {"x_mm": _N, "y_mm": _N, "rot_deg": _N, "side": {"enum": ["top", "bottom"]}},
                    ["x_mm", "y_mm", "rot_deg", "side"],
                ),
                "pitch_mm": _N,
                "first_mm": arr(_N, minItems=2, maxItems=2),
                "nx": _I,
                "ny": _I,
                "here": nullable(arr(_I, minItems=2, maxItems=2)),
                "rows": arr(_S),
                "clip_soft": _N,
                "counts": obj(
                    {"exact": _I, "predicted": _I, "hard": _I, "none": _I, "off": _I},
                    ["exact", "predicted", "hard", "none", "off"],
                ),
                "not_repriced": _STRS,
                "pitch_raised_from_mm": _N,
                "held": _B,
                "best": arr({"type": "object"}),
                "trimmed": arr({"enum": ["why", "best"]}),
            },
            [
                "state_hash",
                "ref",
                "pose",
                "pitch_mm",
                "first_mm",
                "nx",
                "ny",
                "here",
                "rows",
                "clip_soft",
                "counts",
                "not_repriced",
                "best",
            ],
        ),
        idempotent=True,
    ),
    ToolDef(
        "get_facts",
        "Derived facts, paged, compact rows (refs). kinds: components, nets, sheets (name, file, id), "
        "decap_candidates, decap_serves (by the current placement; on an unplaced board use get_assembly "
        "kind=ties), crystals, connectors, unknowns. full: raw rows with ids.",
        _in(
            {
                "kinds": arr(_S, maxItems=20),
                "cursor": ref("cursor"),
                "full": {"type": "boolean", "default": False},
            }
        ),
        _out(
            {
                "state_hash": ref("hash"),
                "kinds_available": _STRS,
                "items": arr(obj({"kind": _S, "data": {"type": "object"}}, ["kind", "data"])),
                "page": ref("page"),
            }
        ),
    ),
    ToolDef(
        "apply_actions",
        "Apply actions (report fix entries, not those with executable:false) as ONE step (one KiCad undo "
        "entry). dry_run: nothing changes; gives the resolved moves, score before/after, would_raise_hard, "
        "legalise_failed (+ refs) and the violation diff. A bad action, or one raising HARD without "
        "allow_hard_increase, is refused and nothing runs. Outside a transaction it is its own, through the "
        "HARD gate. Result: applied, txn_state, state_hash_after and score_after (the board now), "
        "predicted. Pass expected_state_hash from your last read. Hand parts: hand_group.",
        _in(
            {
                **_ACTION_INPUT,
                **_ALLOW_RAISE,
                "message": {"type": "string", "maxLength": 80},
                "dry_run": {"type": "boolean", "default": False},
                **_NOTE,
            },
            ["actions"],
        ),
        _APPLY_OUT,
        writes=True,
    ),
    ToolDef(
        "apply_fix",
        "Apply (or dry_run) fix[index] of a violation like apply_actions; a crystal fix also moves its "
        "load caps.",
        _in(
            {
                "violation_id": ref("violationId"),
                "index": {"type": "integer", "minimum": 0, "maximum": 9, "default": 0},
                "dry_run": {"type": "boolean", "default": False},
                "expected_state_hash": ref("hash"),
                "auto_legalise": {"type": "boolean", "default": True},
                **_ALLOW_RAISE,
                **_NOTE,
            },
            ["violation_id"],
        ),
        _out(
            {
                **_PREVIEW_PROPS,
                **_APPLY_PROPS,
                "fix": obj({"tool": _S, "args": {"type": "object"}}, ["tool", "args"]),
                "group": _STRS,
            },
            [*_PREVIEW_REQUIRED, "fix"],
        ),
        writes=True,
    ),
    ToolDef(
        "transaction",
        "Group steps: begin (label) opens one and sets a checkpoint; commit (rolled back when the HARD "
        "count rose); rollback (one compensating commit); revert to a checkpoint (compensating, HARD gated; "
        "parts the user touched since are conflict_refs).",
        _in(
            {
                "op": {"enum": list(TXN_OPS)},
                "label": {"type": "string", "maxLength": 80},
                "checkpoint": {"type": "integer", "minimum": 0},
                **_NOTE,
            },
            ["op"],
        ),
        _COMMIT_OUT,
        writes=True,
    ),
    ToolDef(
        "overlays",
        "render: draw violation markers (tiers, rules, top) on the overlay layer the human chose. clear: "
        "remove every copperlint marker; other items are untouched.",
        _in(
            {
                "op": {"enum": list(OVERLAY_OPS)},
                "tiers": arr({"enum": ["HARD", "SOFT"]}),
                "rules": arr(_S, maxItems=20),
                "top": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            },
            ["op"],
        ),
        _RENDER_OUT,
        writes=True,
    ),
    ToolDef(
        "select_in_kicad",
        "Select and zoom to parts in KiCad (live sessions only); cluster: a plan cluster with its "
        "subgroups; sheet: only that sheet. The schematic shows one sheet at a time.",
        _in(
            {
                "refs": arr(ref("ref"), maxItems=50),
                "ids": arr(ref("cid"), maxItems=50),
                "violation_id": ref("violationId"),
                "cluster": ref("clusterId"),
                "sheet": {"type": "string", "minLength": 1, "maxLength": 200},
                "zoom": {"type": "boolean", "default": True},
            },
            oneOf=[{"required": [k]} for k in ("refs", "ids", "violation_id", "cluster")],
        ),
        _out(
            {"selected_refs": _STRS, "zoomed": _B, "sheets": arr({"type": "object"})},
            ["selected_refs", "zoomed"],
        ),
        writes=True,
        idempotent=True,
    ),
    ToolDef(
        "run_drc",
        "Start a kicad-cli DRC job on a temporary copy; poll get_job.",
        _in(),
        _out({"job": {"type": "string", "pattern": "^job-[1-9][0-9]*$"}}),
    ),
    ToolDef(
        "get_flow",
        "Stages from schematic to placed board: status of each, the current one, how to do it. Start here on "
        "a new board. Long answers cut the actions of other stages (trimmed); stage: <id> gives one in full.",
        _in({"stage": {"type": "string", "maxLength": 20}}),
        _out(
            {
                "current": {"type": ["string", "null"]},
                "next": _S,
                "stages": arr(
                    obj(
                        {
                            "id": _S,
                            "status": {"enum": ["done", "todo", "optional", "waiting", "skipped"]},
                            "summary": _S,
                            "skippable": _B,
                            "needs": _STRS,
                            "actions": arr({"type": "object"}),
                        },
                        ["id", "status", "summary", "actions"],
                    )
                ),
                "running": {"type": "object"},
                "trimmed": _STRS,
                "board": obj(
                    {"footprints": _I, "held": _I, "movable": _I}, ["footprints", "held", "movable"]
                ),
                "pending_bulk_change": nullable(_BULK_OUT),
                "found_placement": {"const": "ignore"},
            },
            ["current", "next", "stages", "board"],
        ),
    ),
    ToolDef(
        "run_placer",
        "Placer job (wait: get_job wait_s; stop: cancel_job), one undoable step. scratch: first placement; "
        "improve: lower the cost; no mode: scratch when over half the movable parts lie off the outline or "
        "get_flow says found_placement: ignore, else improve (mode_reason). time_cap_s (default 120): the "
        "best so far is applied (time_capped). "
        "scope (refs, cluster ids or one cluster) places only those; slack plan keeps the plan's room. "
        "Locked, held and routed parts stay. "
        "variants n: n placement candidates (no scope or one cluster) for a person to compare and pick "
        "in the window; nothing is applied; read them with get_assembly kind variants.",
        _in(
            {
                "mode": {"enum": ["scratch", "improve", "readjust"]},
                "seed": {"type": "integer", "minimum": 0, "maximum": 2147483647, "default": 1},
                "time_cap_s": {"type": "integer", "minimum": 1, "maximum": 600, "default": 120},
                "scope": {
                    "oneOf": [
                        obj({"refs": arr(ref("ref"), minItems=1, maxItems=200)}, ["refs"]),
                        obj({"ids": arr(ref("cid"), minItems=1, maxItems=200)}, ["ids"]),
                        obj({"cluster": ref("clusterId")}, ["cluster"]),
                    ]
                },
                "slack": {"enum": ["plan", "none"], "default": "plan"},
                "variants": {"type": "integer", "minimum": 2, "maximum": 8},
                "patterns": {
                    "enum": ["rigid", "off"],
                    "default": "rigid",
                    "description": "rigid: an approved array or mirror already in shape moves as one body.",
                },
                **_NOTE,
            }
        ),
        {
            **_out(
                {
                    "job": {"type": "string", "pattern": "^job-[1-9][0-9]*$"},
                    "mode": {"enum": ["scratch", "improve", "readjust"]},
                    "mode_reason": _S,
                    "time_cap_s": _I,
                    "movable": _I,
                    "held": _I,
                    "variants": _I,
                    "pending_bulk_change": nullable(_BULK_OUT),
                    "warning": _S,
                    "patterns_held": _STRS,
                    "pattern_notes": _STRS,
                    "part_gap_mm": _N,
                },
                ["job", "movable", "held"],
            ),
            # a normal run reports its mode and time cap; a variants run (it carries ``variants``) does not
            "oneOf": [
                {"required": ["mode", "mode_reason", "time_cap_s"], "not": {"required": ["variants"]}},
                {"required": ["variants"]},
            ],
        },
        writes=True,
    ),
    ToolDef(
        "get_job",
        "Status and result of a job (DRC, placer or human checkpoint). Do not poll: wait_s (0-60) blocks "
        "until the status or the stage changes or the time is up, then answers. A running placer job "
        "carries progress.",
        _in(
            {
                "job": _JOB,
                "wait_s": {"type": "integer", "minimum": 0, "maximum": 60, "default": 0},
            },
            ["job"],
        ),
        _JOB_OUT,
    ),
    ToolDef(
        "cancel_job",
        "Stop a running job: a placer job at its next budget check (nothing applied), an assembly auto job "
        "before its next step (steps taken stay). A finished job is returned as it is.",
        _in({"job": _JOB}, ["job"]),
        _JOB_OUT,
        writes=True,
        idempotent=True,
    ),
    ToolDef(
        "request_human_checkpoint",
        "Ask the human to look and decide (CP2, CP3, review); poll get_job.",
        _in(
            {
                "kind": {"enum": ["CP2", "CP3", "review"]},
                "message": {"type": "string", "minLength": 1, "maxLength": 500},
            },
            ["kind", "message"],
        ),
        _out({"job": _S}),
    ),
    ToolDef(
        "export_copy",
        "Offline sessions: write the session's board to a new folder (never over the source).",
        _in({"dest_dir": {"type": "string", "maxLength": 4096}}),
        _out({"path": _S, "moved_refs": _STRS}),
        writes=True,
    ),
    ToolDef(
        "get_board_digest",
        "Parts for grouping, paged: sheet tree on the first page, then per part {ref, sheet, value, mpn, "
        "pkg, role, pins: '1=GND 2=+5V', pins_more} (24 pins at most; get_pins has the rest). Filters sheet "
        "(name or id), role, refs; pins false drops pins.",
        _in(
            {
                "sheet": {"type": "string", "maxLength": 200},
                "role": {"type": "string", "maxLength": 40},
                "refs": arr(ref("ref"), maxItems=50),
                "pins": {"type": "boolean", "default": True},
                "cursor": ref("cursor"),
            }
        ),
        _out(
            {
                "state_hash": ref("hash"),
                "sheets": arr({"type": "object"}),
                "sheets_more": _I,
                "parts": arr({"type": "object"}),
                "page": ref("page"),
            },
            ["parts", "page"],
        ),
    ),
    ToolDef(
        "get_project_docs",
        "Project docs. No args: list (figures hidden; kind=all). path: text, or glob filter. "
        "query: find sections. section: hit id, or heading with path.",
        _in(
            {
                "path": {"type": "string", "minLength": 1, "maxLength": 300},
                "kind": {"enum": ["text", "datasheet", "figure", "all"]},
                "query": {"type": "string", "maxLength": 500},
                "section": {"type": "string", "maxLength": 300},
                "cursor": ref("cursor"),
            }
        ),
        _out(
            {
                "root": _S,
                "shown": _I,
                "hidden": {"type": "object"},
                "hint": _S,
                "hidden_guesses": arr(_S),
                "filter": {"type": "object"},
                "path": _S,
                "kind": _S,
                "readable": _B,
                "error": _S,
                "truncated": _B,
                "section": {"type": "object"},
                "other_matches": arr({"type": "object"}),
                "query": _S,
                "terms": arr(_S),
                "match": _S,
                "documents_searched": _I,
                "documents_unsearched": _I,
                "unsearched_note": _S,
                "hits_total": _I,
                "hits_cut": _I,
                "hits": arr({"type": "object"}),
                "documents": arr({"type": "object"}),
                "chunks": arr({"type": "object"}),
                "page": ref("page"),
            },
            ["page"],
        ),
    ),
    ToolDef(
        "get_netgraph",
        "Netlist graph for grouping, paged; no view reads part positions. text: per sheet, each master "
        "(IC, connector) with the parts serving it (value, size, tag, why, ~medium/~low, alt) and its links "
        "(signal nets; * control). summary: counts, sheets, rails, board box; forest (text as rows); edges; "
        "clusters; blocks: group weights (rows: all for pairs); check: per group size, area, in/cut, wide, "
        "misplaced, apart, regions (rows: flagged default). plan: start=planner spec; none: stored plan.",
        _in(
            {
                "view": {"enum": ["summary", "text", "forest", "edges", "clusters", "blocks", "check"]},
                "refs": arr(ref("ref"), maxItems=50),
                "sheet": {"type": "string", "maxLength": 200},
                "plan": {"anyOf": [{"type": "string", "maxLength": 262144}, {"type": "object"}]},
                "fill": {"enum": [True, False, "graph"]},
                "rows": {"enum": ["none", "flagged", "all"]},
                "cursor": ref("cursor"),
            }
        ),
        _out(
            {
                "graph_state": ref("hash"),
                "view": _S,
                "head": {"type": "object"},
                "rows": arr({"type": "object"}),
                "lines": arr(_S),
                "page": ref("page"),
                "ignored_args": _STRS,
            },
            ["view", "page"],
        ),
    ),
    ToolDef(
        "get_planner_context",
        "What a planner needs. kind: parts (groups of up to 12 refs, or all with full_refs; "
        "stored datasheets, fetch policy); suggestions (proposer drafts not in the intent; refs: full "
        "entries); unknowns (what rules could not judge); kinds (limit "
        "params and CON-* fields you may set); document (doc + pages {from,to} or find); verify (intent "
        "citations against stored documents; refs filters); fetch (refused: off).",
        _in(
            {
                "kind": {
                    "enum": ["parts", "suggestions", "unknowns", "kinds", "document", "verify", "fetch"]
                },
                "refs": arr(_S, maxItems=20),
                "sections": arr(_S, maxItems=25),
                "doc": ref("hash"),
                "pages": obj(
                    {"from": {"type": "integer", "minimum": 1}, "to": {"type": "integer", "minimum": 1}},
                    ["from"],
                ),
                "find": {"type": "string", "minLength": 3, "maxLength": 200},
                "all_parts": {"type": "boolean", "default": False},
                "full_refs": {"type": "boolean", "default": False},
                "cursor": ref("cursor"),
            },
            ["kind"],
        ),
        _out(
            {
                "kind": _S,
                "state_hash": ref("hash"),
                "intent_hash": ref("hash"),
                "items": arr({"type": "object"}),
                "page": obj({"total": _I, "returned": _I, "next_cursor": nullable(ref("cursor"))}),
                "fetch": {"type": "object"},
                "doc": obj({"id": ref("hash"), "pages": _I, "extractor": _S}),
                "found_placement": obj({"mode": {"const": "ignore"}, "note": _S}, ["mode", "note"]),
            },
            ["kind", "items", "page"],
        ),
    ),
    ToolDef(
        "propose_intent",
        "Propose board-specific intent (the intent file, status proposed; never the board; a person "
        "approves; approved entries never change). entries: {section, entry}; limits and constraints need "
        "citations [{doc, page, quote}], the quote verbatim from the stored document. accept: suggestion "
        "refs. withdraw: proposed refs. dry_run checks only. At most 20 items.",
        _in(
            {
                "entries": arr(
                    obj(
                        {"section": {"type": "string", "maxLength": 30}, "entry": {"type": "object"}},
                        ["section", "entry"],
                    ),
                    maxItems=20,
                ),
                "accept": arr(_S, maxItems=20),
                "withdraw": arr(_S, maxItems=20),
                "expected_intent_hash": ref("hash"),
                "dry_run": {"type": "boolean", "default": False},
            },
            anyOf=[{"required": ["entries"]}, {"required": ["accept"]}, {"required": ["withdraw"]}],
        ),
        _out(
            {
                "intent_hash_before": ref("hash"),
                "intent_hash_after": ref("hash"),
                "written": _B,
                "intent_path": _S,
                "state_hash": ref("hash"),
                "results": arr({"type": "object"}),
                "truncated": _B,
            },
            ["intent_hash_before", "intent_hash_after", "written", "results"],
        ),
        writes=True,
    ),
)


_ANY: Schema = {}
_ASM_CARD: Schema = {"type": "object"}
_ASM_CARD_KEYS = (
    "step_id",
    "card_id",
    "n",
    "of",
    "phase",
    "status",
    "job",
    "blocked",
    "cluster",
    "local",
    "candidates",
    "held_members",
    "copper_held",
    "answers",
    "default",
    "default_index",
    "attempt",
    "needs_person",
    "time_capped",
    "new_hard_refs",
    "new_hard",
    "note",
    "counts",
    "loose",
    "current",
    "last",
    "review",
    "warnings",
    "plan_path",
    "changed",
    "params",
    "regions",
    "clusters",
    "page",
    "members",
    "ties_lost",
    "body",
    "draft_hash",
    "diff",
    "ties",
    "basis",
    "notes",
    "doc_hash",
    "single_part_leaves",
    "rows",
    "sheets",
    "sheets_more",
    "check",
)
_ASM_OUT_COMMON: dict[str, Schema] = {
    "kind": _S,
    "plan_hash": {"type": ["string", "null"]},
    "state_hash": {"type": ["string", "null"]},
}
_ASM_OP = obj(
    {
        "op": {
            "enum": [
                "set",
                "add",
                "remove",
                "move_members",
                "merge_into",
                "set_parent",
                "set_region",
                "remove_region",
                "reset",
                "params",
                "review",
                "set_unassigned",
            ]
        },
        "ok": _B,
        "cluster": ref("clusterId"),
        "id": ref("clusterId"),
        "parent": nullable(ref("clusterId")),
        "kind": ref("asmKind"),
        "seed": ref("ref"),
        "order": {"type": "integer", "minimum": 0, "maximum": 9999},
        "members": arr(ref("ref"), maxItems=60),
        "to": nullable(ref("clusterId")),
        "into": ref("clusterId"),
        "children": arr(ref("clusterId"), maxItems=60),
        "new_seed": {"anyOf": [ref("ref"), arr(ref("ref"), maxItems=20)]},
        "members_to": {"enum": ["parent", "loose"], "default": "parent"},
        "reason": {"type": "string", "maxLength": 200},
        "fields": {
            "type": "object",
            "properties": {
                "kind": ref("asmKind"),
                "domain": ref("asmDomain"),
                "single": _B,
                "single_reason": {"type": "string", "maxLength": 200},
            },
            "maxProperties": 13,
            "description": "set: kind, domain, region, order, slack_mm, member_slack_mm, seed (null: a "
            "block), label, note, single (+ single_reason)",
        },
        "region": {
            "type": "object",
            "properties": {"id": ref("clusterId"), "domain": ref("asmDomain")},
            "description": "set_region: id, domain, polygon_mm [[x, y], ...] or edge_band {edge, depth_mm}",
        },
        "params": {"type": "object", "maxProperties": 12},
        "state": {"const": "skipped"},
    },
    ["op"],
)
"""One op object; which fields an op needs is checked on the server (``intent.assembly.edits.apply_ops``,
which reports each failing op in ``results``): set: cluster, fields. add: id, kind, parent?, seed?, members?,
children?, order?, reason?. remove: cluster, members_to? (parent by default). reset: cluster. move_members:
members, to, new_seed?, reason?. merge_into: cluster, into, reason?. set_parent: cluster, parent. set_region:
region. remove_region: id. params: params. review: state.
set_unassigned: members, ok, reason?."""

TOOLS = TOOLS + (
    ToolDef(
        "get_assembly",
        "The assembly plan (staged placement for large boards). kind: card (current step, default), "
        "summary, plan, cluster (members), proposal (unwritten draft, with a diff), ties, tree (plan and "
        "parts; works without a plan), hand, variants (placement candidates; cursor = a variant id pages "
        "its moves). plan, cluster and ties are paged. ids: full ids.",
        _in(
            {
                "kind": {
                    "enum": [
                        "card",
                        "summary",
                        "plan",
                        "cluster",
                        "proposal",
                        "ties",
                        "tree",
                        "hand",
                        "variants",
                    ],
                    "default": "card",
                },
                "cluster": ref("clusterId"),
                "cursor": ref("cursor"),
                "ids": {"type": "boolean", "default": False},
            },
            allOf=[
                {
                    "if": {"properties": {"kind": {"const": "cluster"}}, "required": ["kind"]},
                    "then": {"required": ["cluster"]},
                }
            ],
        ),
        obj(
            {"session": ref("session"), **{k: _ANY for k in _ASM_CARD_KEYS}, **_ASM_OUT_COMMON},
            ["session", "kind"],
        ),
    ),
    ToolDef(
        "assembly_step",
        "Answer the current assembly step: accept (stage), choose index (floor), retry (new seed), split, "
        "merge_into a cluster, skip; auto runs the default policy for up to max_steps steps. Each applied "
        "step is one undoable, HARD-gated KiCad step. Returns the result and the next card.",
        _in(
            {
                "answer": {"enum": ["accept", "choose", "retry", "split", "merge_into", "skip", "auto"]},
                "step_id": ref("stepId"),
                "index": {"type": "integer", "minimum": 0, "maximum": 9},
                "seed": {"type": "integer", "minimum": 0, "maximum": 2147483647},
                "into": ref("clusterId"),
                "max_steps": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 1},
                "wait_s": {"type": "number", "minimum": 0, "maximum": 55, "default": 25},
                "source": {"enum": ["model", "policy"]},
                **_NOTE,
            },
            ["answer"],
            allOf=[
                {
                    "if": {"properties": {"answer": {"const": "choose"}}},
                    "then": {"required": ["index", "step_id"]},
                },
                {
                    "if": {"properties": {"answer": {"const": "merge_into"}}},
                    "then": {"required": ["into", "step_id"]},
                },
                {
                    "if": {"properties": {"answer": {"enum": ["accept", "retry", "split", "skip"]}}},
                    "then": {"required": ["step_id"]},
                },
            ],
        ),
        obj(
            {
                "session": ref("session"),
                **{k: _ANY for k in ("step_id", "job", "txn", "auto", "hard_before", "hard_after", "kind")},
                "answer": _S,
                "result": {"enum": ["committed", "pending", "rolled_back", "edited", "skipped", "running"]},
                "moved": _I,
                "plan_hash": {"type": ["string", "null"]},
                "card": _ASM_CARD,
            },
            ["session", "answer", "result"],
        ),
        writes=True,
    ),
    ToolDef(
        "propose_assembly",
        "Create or edit the assembly plan. start 'planner': your grouping (plan); fill (default) forms "
        "leaves of decaps, regulator and dedicated-pin parts inside each group, 'graph' also graph "
        "dependents; parts no group names stay unassigned. start 'proposal': the automatic draft; "
        "'sheets': a group per schematic sheet; 'empty'. Replacing needs replace + expected_doc_hash. "
        "A person's groups are kept; ops may not change them unless override_person (only if asked). "
        "placement: person_only. auto_seed: seed leaves. check: warnings. ops (up to 200): "
        "all-or-nothing, results per op, even on failure. expected_plan_hash guards the plan, "
        "expected_doc_hash every field. review: skipped only.",
        _in(
            {
                "start": {"enum": ["proposal", "planner", "empty", "sheets"]},
                "override_person": _B,
                "auto_seed": _B,
                "check": _B,
                "plan": {
                    "anyOf": [{"type": "string", "maxLength": 262144}, {"type": "object"}],
                    "description": "start planner, YAML or object: order [root ids], groups [{id, "
                    "label?, kind?, domain?, note?, region?, slack_mm?, members [ref|{ref, reason}], "
                    "member_slack {ref: mm}?, order?, children?, seed?, block?, single? + single_reason}], "
                    "unassigned_ok [ref|{ref, reason}]?, params?, regions?. {id, mirror {of, ...}} "
                    "copies a group",
                },
                "fill": {"enum": [True, False, "graph"]},
                "preview_groups": arr(ref("clusterId"), maxItems=50),
                "report": {"enum": ["summary", "compact", "full"]},
                "cursor": ref("cursor"),
                "replace": {"type": "boolean", "default": False},
                "ops": arr(_ASM_OP, maxItems=200),
                "expected_plan_hash": ref("hash"),
                "expected_doc_hash": ref("hash"),
                "dry_run": {"type": "boolean", "default": False},
            },
            anyOf=[{"required": ["start"]}, {"required": ["ops"]}, {"required": ["cursor"]}],
        ),
        obj(
            {
                "session": ref("session"),
                **{k: _ANY for k in ("results", "diff", "warnings", "review", "dry_run", "plan_path")},
                **{k: _ANY for k in ("report", "page", "ignored_args", "of_call")},
                "plan_hash_before": {"type": ["string", "null"]},
                "plan_hash_after": {"type": ["string", "null"]},
                "doc_hash_before": {"type": ["string", "null"]},
                "doc_hash_after": {"type": ["string", "null"]},
                "results_omitted": _I,
                **{k: _ANY for k in ("unassigned", "filled", "restarted")},
                **{k: _ANY for k in ("kept_person", "check", "check_more")},
                "written": _B,
                "error": obj(
                    {"code": _S, "message": _S, "retryable": _B, "hint": _S, "details": {"type": "object"}},
                    ["code", "message", "retryable"],
                ),
            },
            ["session", "written"],
        ),
        writes=True,
    ),
)


TOOL_NAMES: Final = tuple(t.name for t in TOOLS)
BY_NAME: Final = {t.name: t for t in TOOLS}

# ---- merged tools: operations and the old names ------------------------------------------------------
#
# Tools that differ only by one argument are one listed tool (a shorter tools/list). Each call still runs one
# *operation*, named as the tool was before the merge (begin, preview_actions, get_violation, ...): handlers,
# result shapes, accounting and the chat's role permissions key on the operation, so a merged tool checks
# exactly what the old tool checked. The old names stay callable as hidden aliases (not listed).

OPS_OF: Final[dict[str, tuple[str, ...]]] = {
    "get_lint_report": ("get_lint_report", "get_violation"),
    "apply_actions": ("preview_actions", "apply_actions"),
    "transaction": tuple(TXN_OPS.values()),
    "overlays": tuple(OVERLAY_OPS.values()),
}
"""A merged tool's operations; every other tool is one operation of its own name."""

OP_OUTPUT: Final[dict[str, Schema]] = {
    "get_lint_report": _LINT_OUT,
    "get_violation": _VIOLATION_OUT,
    "preview_actions": _PREVIEW_OUT,
    "apply_actions": _APPLY_OUT,
    "begin": _BEGIN_OUT,
    "commit": _COMMIT_OUT,
    "rollback": _ROLLBACK_OUT,
    "revert_to": _COMMIT_OUT,
    "render_overlays": _RENDER_OUT,
    "clear_overlays": _CLEAR_OUT,
}
"""Result schema of each operation of a merged tool."""


OP_ARGS: Final[dict[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    "get_violation": (("violation", "since_hash"), ("violation",)),
    "begin": (("label",), ()),
    "commit": (("note",), ()),
    "rollback": ((), ()),
    "revert_to": (("checkpoint",), ("checkpoint",)),
    "render_overlays": (("tiers", "rules", "top"), ()),
    "clear_overlays": ((), ()),
}
"""``(allowed, required)`` arguments of an operation of a merged tool, besides ``session`` and the tool's
selector (checked in code: a schema branch per operation would lengthen tools/list)."""
SELECTOR: Final = {
    "get_lint_report": "violation",
    "apply_actions": "dry_run",
    "transaction": "op",
    "overlays": "op",
}
"""The argument that picks a merged tool's operation."""


@dataclass(frozen=True)
class Alias:
    """An old tool name, callable but not listed: the tool it became and the arguments that select it."""

    tool: str
    fixed: dict[str, Any]
    """Set by the alias; the old name's own schema refuses them (``unknown argument``), as before."""
    rename: dict[str, str] = field(default_factory=lambda: {})
    """Old argument name to the tool's."""
    drop: tuple[str, ...] = ()
    """Arguments of the tool the old name never took (refused as unknown)."""
    description: str = ""
    """Shown where the alias is offered on its own (a chat role allowed only this operation)."""


ALIASES: Final[dict[str, Alias]] = {
    "get_violation": Alias("get_lint_report", {}, rename={"id": "violation", "state_hash": "since_hash"}),
    "preview_actions": Alias(
        "apply_actions",
        {"dry_run": True},
        drop=("message", "allow_hard_increase", "note"),
        description="Dry run, nothing changes: resolved moves, score before/after, would_raise_hard, "
        "legalise_failed (+ refs), violation diff. Actions are report fix entries (not those with "
        "executable:false).",
    ),
    **{op: Alias("transaction", {"op": key}) for key, op in TXN_OPS.items()},
    **{op: Alias("overlays", {"op": key}) for key, op in OVERLAY_OPS.items()},
}
"""Every operation of a merged tool that had a tool of its own, under its old name."""

OP_NAMES: Final = tuple(op for t in TOOLS for op in OPS_OF.get(t.name, (t.name,)))
"""Every operation, in catalogue order: the tools as they were before the merges."""


def operation(name: str, args: Mapping[str, Any]) -> str:
    """The operation a call of ``name`` (a tool or an alias) with ``args`` runs. Never raises: arguments
    that select nothing known give the tool's own name (validation then refuses the call)."""
    if name in ALIASES:
        return name
    if name == "transaction":
        return TXN_OPS.get(str(args.get("op")), name)
    if name == "overlays":
        return OVERLAY_OPS.get(str(args.get("op")), name)
    if name == "apply_actions" and args.get("dry_run") is True:
        return "preview_actions"
    if name == "get_lint_report" and "violation" in args:
        return "get_violation"
    return name


def alias_args(name: str, args: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """``(tool, arguments)`` for a call of ``name``: an alias becomes its tool with its arguments renamed and
    the selecting ones set; a tool stays as it is."""
    a = ALIASES.get(name)
    if a is None:
        return name, dict(args)
    out = {a.rename.get(k, k): v for k, v in args.items()}
    out.update(a.fixed)
    return a.tool, out


# ---- stage tool sets (profiles) ------------------------------------------------------------------------
#
# A model may see only the tools of its stage: a profile is the common tools plus one stage's tools. Whether
# they apply is the user's choice (``mcp.stage_profiles`` for MCP clients, ``chat.stage_tools`` for the chat).
# Membership is by listed tool; an old name (an alias) belongs wherever the tool it became belongs.

PROFILE_COMMON: Final[tuple[str, ...]] = (
    "list_sessions",
    "open_session",
    "get_board_summary",
    "get_flow",
    "get_job",
    "cancel_job",
    "request_human_checkpoint",
    "select_in_kicad",
)
"""In every profile: attach to a board, see where it stands, wait for or stop a job, ask the person, show
parts in KiCad."""

STAGE_PROFILES: Final[dict[str, tuple[str, ...]]] = {
    # the copperlint-planner skill and the plan_board prompt: read, cite, propose; never move a part
    "planner": (
        "get_lint_report",
        "get_components",
        "get_pins",
        "get_facts",
        "get_board_digest",
        "get_project_docs",
        "get_netgraph",
        "get_planner_context",
        "propose_intent",
        "get_assembly",
        "propose_assembly",
    ),
    # the copperlint-placer skill and the place_board prompt: read, preview, apply, run the placer and DRC
    "placer": (
        "get_lint_report",
        "get_components",
        "get_pins",
        "get_facts",
        "get_placement_map",
        "get_assembly",
        "apply_actions",
        "apply_fix",
        "transaction",
        "overlays",
        "run_placer",
        "run_drc",
        "export_copy",
    ),
    # the assemble_board prompt: one cluster at a time; plan edits only split / merge / skip
    "assembly": (
        "get_lint_report",
        "get_components",
        "get_assembly",
        "assembly_step",
        "propose_assembly",
        "overlays",
        "export_copy",
    ),
}
"""Each stage's own tools (``PROFILE_COMMON`` comes on top)."""

PROFILE_NAMES: Final = (*STAGE_PROFILES, "all")
"""What a client may ask for; ``all`` (every tool) is the default."""

STAGE_OF_FLOW: Final[dict[str, tuple[str, ...]]] = {
    "parts": ("planner",),
    "outline": ("planner",),
    "fab": ("planner",),
    "datasheets": ("planner",),
    "plan": ("planner",),
    "approve": ("planner",),
    "assemble": ("planner", "assembly"),  # the plan is authored (planner), then run (assembly)
    "place": ("placer",),
    "refine": ("placer",),
    "edges": ("placer",),
    "check": ("placer",),
    "signoff": ("placer",),
}
"""The profiles a flow stage (``get_flow`` ``current``) needs; a finished board (``current`` null) is the
placer's (polish and DRC)."""


def _tool_of(name: str) -> str:
    a = ALIASES.get(name)
    return a.tool if a is not None else name


def profile_tools(*profiles: str) -> tuple[str, ...]:
    """The listed tools of ``profiles`` together, common tools included, in catalogue order. ``all`` (or
    no profile) is every tool."""
    if not profiles or "all" in profiles:
        return TOOL_NAMES
    want: set[str] = set(PROFILE_COMMON)
    for p in profiles:
        want.update(STAGE_PROFILES[p])
    return tuple(n for n in TOOL_NAMES if n in want)


def stage_profiles(stage: str | None) -> tuple[str, ...]:
    """The profiles of a flow stage (``None``: the board is placed and checked)."""
    if stage is None:
        return ("placer",)
    return STAGE_OF_FLOW.get(stage, ("all",))


def profiles_of(name: str) -> tuple[str, ...]:
    """The stage profiles that list a tool or an old name's tool (every stage profile for a common tool)."""
    tool = _tool_of(name)
    if tool in PROFILE_COMMON:
        return tuple(STAGE_PROFILES)
    return tuple(p for p, tools in STAGE_PROFILES.items() if tool in tools)


def in_tools(name: str, tools: tuple[str, ...] | frozenset[str] | set[str]) -> bool:
    """Whether a call of ``name`` (a tool or an old name) is one of ``tools`` (listed tool names)."""
    return _tool_of(name) in tools


def profile_ops(*profiles: str) -> frozenset[str]:
    """The operations (``OP_NAMES``) of the tools of ``profiles``: what the chat's role filter keys on."""
    return frozenset(op for t in profile_tools(*profiles) for op in OPS_OF.get(t, (t,)))


def _used_defs(schema: Any, acc: set[str]) -> None:
    if isinstance(schema, dict):
        r = schema.get("$ref")  # pyright: ignore[reportUnknownMemberType]
        if isinstance(r, str) and r.startswith("#/$defs/"):
            name = r[len("#/$defs/") :]
            if name not in acc:
                acc.add(name)
                _used_defs(DEFS[name], acc)
        for v in schema.values():  # pyright: ignore[reportUnknownVariableType]
            _used_defs(v, acc)
    elif isinstance(schema, list):
        for v in schema:  # pyright: ignore[reportUnknownVariableType]
            _used_defs(v, acc)


def _embed(schema: Schema) -> Schema:
    out = copy.deepcopy(schema)
    used: set[str] = set()
    _used_defs(out, used)
    if used:
        out["$defs"] = {k: copy.deepcopy(DEFS[k]) for k in sorted(used)}
    return out


def _alias_input(name: str) -> Schema:
    a = ALIASES[name]
    src = BY_NAME[a.tool].input
    back = {new: old for old, new in a.rename.items()}
    gone = set(a.fixed) | set(a.drop)
    allowed, required = OP_ARGS.get(name, (tuple(src["properties"]), tuple(src.get("required", []))))
    keep = {"session", *allowed} - gone
    out = {k: v for k, v in src.items() if k not in ("properties", "required", "anyOf", "allOf")}
    out["properties"] = {back.get(k, k): v for k, v in src["properties"].items() if k in keep}
    if required:
        out["required"] = [back.get(k, k) for k in required]
    return out


def input_schema(name: str) -> Schema:
    """A tool's input schema; for an alias, its tool's without the selecting arguments (old names)."""
    if name in ALIASES:
        return _embed(_alias_input(name))
    return _embed(BY_NAME[name].input)


def output_schema(name: str) -> Schema:
    """A tool's result schema (a merged tool: any of its operations'; an alias: its operation's)."""
    if name in ALIASES:
        outs = [OP_OUTPUT[name]]
    else:
        outs = [OP_OUTPUT[op] for op in OPS_OF[name]] if name in OPS_OF else [BY_NAME[name].output]
    root: Schema = {"type": "object", "anyOf": [*outs, ref("error")]}
    return _embed(root)


def output_props(op: str) -> dict[str, Schema]:
    """The result keys of an operation (what ``tools._shape`` keeps)."""
    return (OP_OUTPUT.get(op) or BY_NAME[op].output)["properties"]


def tool_annotations(t: ToolDef) -> Schema:
    if not t.writes and t.name not in ("run_drc", "request_human_checkpoint"):
        return {"readOnlyHint": True, "openWorldHint": False}
    return {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": t.idempotent,
        "openWorldHint": False,
    }


def tool_list(structured_content: bool = True, names: Iterable[str] | None = None) -> list[Schema]:
    """The ``tools/list`` result entries, in catalogue order; ``names`` keeps only those tools (a profile).

    Output schemas are left out on purpose (they are 4/5 of the list and results are self describing);
    ``output_schema(name)`` still serves them to tests and tooling. ``structured_content`` is kept for the
    caller's signature."""
    del structured_content
    keep = None if names is None else set(names)
    return [
        {
            "name": t.name,
            "description": t.description,
            "inputSchema": input_schema(t.name),
            "annotations": tool_annotations(t),
        }
        for t in TOOLS
        if keep is None or t.name in keep
    ]
