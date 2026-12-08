"""Tool catalogue of the MCP server: input and output JSON Schemas (2020-12), single source.

``tool_list()`` is what ``tools/list`` returns; a test compares its dump with a committed golden file.
Every schema is self contained (``$defs`` are embedded, only the ones a tool uses). Output schemas are
``{"type": "object", "anyOf": [<success>, <error>]}`` so error results validate too.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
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
                    "properties": {"tool": _S, "args": {"type": "object"}},
                }
            ),
            "limit_layer": {"enum": ["instance", "board", "ruleset", "fab", "default"]},
            "limit_entry": _S,
            "truncated": _B,
        },
        ["id", "rule", "tier", "refs", "measured", "limit", "unit", "hint", "fix"],
    ),
    "txn": obj(
        {
            "id": _I,
            "state": {"enum": ["open", "committed", "rolled_back", "reverted", "interrupted"]},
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
                    "resize_outline",
                    "adjust_region",
                    "run_placer",
                ]
            },
            "args": {"type": "object"},
        },
        "description": (
            "Same shape as a report fix entry. args per tool: move_to {x_mm,y_mm,rot_deg?}; "
            "nudge|move_inward|move_out {dx_mm,dy_mm}; rotate {rot_deg}; place_adjacent "
            "{target_ref|target_id,target_pin?,side?}; swap {target_ref|target_id}; snap_to_edge {side}; "
            "legalise {max_radius_mm?}; lock {}. Every action names the part with ref or id."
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
    "flip": obj({**_WHO, "side": {"enum": ["top", "bottom"]}}),
}
"""Branches with a known shape. The ``not_implemented`` tools take any object."""

NOT_IMPLEMENTED_ACTIONS: Final = ("pack_and_lock_group", "resize_outline", "adjust_region", "run_placer")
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
    p: dict[str, Schema] = {"session": ref("session")}
    p.update(props or {})
    return obj(p, required, **extra)


def _out(props: dict[str, Schema], required: list[str] | None = None) -> Schema:
    p = {"session": ref("session"), **props}
    req = ["session", *(required if required is not None else [k for k in props])]
    return obj(p, req)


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
                "outline_bbox_mm": nullable(arr(_N, minItems=4, maxItems=4)),
                "overlay_layer": {"type": ["string", "null"]},
            },
            ["name", "footprints", "nets", "locked", "held", "outline_bbox_mm", "overlay_layer"],
        ),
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
            },
            ["index", "tool", "moves", "legalised", "legalise_failed", "error"],
        )
    ),
    "refused": nullable(obj({"code": _S, "refs": _STRS}, ["code", "refs"])),
    "score_before": ref("score"),
    "score_after": ref("score"),
    "delta": ref("delta"),
    "improves": _B,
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
_PREVIEW_REQUIRED = [k for k in _PREVIEW_PROPS if k != "truncated"]
_APPLY_PROPS: dict[str, Schema] = {
    "committed": _B,
    "step": obj({"moved_refs": _STRS, "unchanged_refs": _STRS}, ["moved_refs", "unchanged_refs"]),
    "txn": ref("txn"),
    "checkpoint": _I,
    "prediction_matched": _B,
    "overlays": obj({"refreshed": _B, "count": _I}, ["refreshed", "count"]),
}
_ACTION_LIST = arr(ref("action"), minItems=1, maxItems=20)
_ACTION_INPUT: dict[str, Schema] = {
    "actions": _ACTION_LIST,
    "expected_state_hash": ref("hash"),
    "auto_legalise": {"type": "boolean", "default": True},
}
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

TOOLS: Final[tuple[ToolDef, ...]] = (
    ToolDef(
        "list_sessions",
        "List the open board sessions (id, mode, board, connection, score, open transaction).",
        _in(),
        obj({"sessions": arr(_SESSION_ROW)}, ["sessions"]),
    ),
    ToolDef(
        "open_session",
        "Open a board session: live (KiCad socket) or offline (.kicad_pcb path). Returns the board summary.",
        _in(
            {
                "mode": {"enum": ["live", "offline"]},
                "kicad_socket": {"type": "string", "maxLength": 1024},
                "board_path": {"type": "string", "maxLength": 4096},
                "intent_path": {"type": "string", "maxLength": 4096},
                "fab": {"type": "string", "maxLength": 256},
            },
            ["mode"],
            allOf=[
                {"if": {"properties": {"mode": {"const": "offline"}}}, "then": {"required": ["board_path"]}}
            ],
        ),
        _SUMMARY_OUT,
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
        "Lint report, summary first, violations in report order, at most 6000 characters per page; follow "
        "page.next_cursor. since_hash lists new/resolved/changed violations against an earlier state.",
        _in(
            {
                "rule": arr(_S, maxItems=20),
                "tier": {"enum": ["HARD", "SOFT"]},
                "priority": {"enum": ["P1", "P2", "P3"]},
                "refs": arr(ref("ref"), maxItems=20),
                "top": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                "since_hash": ref("hash"),
                "include_ids": {"type": "boolean", "default": False},
                "include_drc": {"type": "boolean", "default": False},
                "cursor": ref("cursor"),
            }
        ),
        _out(
            {
                "state_hash": ref("hash"),
                "summary": obj(
                    {
                        "hard": _I,
                        "hard_magnitude_mm": _N,
                        "soft_cost": _N,
                        "by_rule": _BY_RULE,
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
                "page": ref("page"),
                "ignored_args": _STRS,
            },
            ["state_hash", "violations", "page"],
        ),
    ),
    ToolDef(
        "get_violation",
        "One violation in full (ids, nets, pins) with its fix list; fix index is the one apply_fix takes.",
        _in(
            {"id": ref("violationId"), "state_hash": ref("hash")},
            ["id"],
        ),
        _out(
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
                        },
                        ["index", "tool", "args", "executable"],
                    )
                ),
            }
        ),
    ),
    ToolDef(
        "get_components",
        "Component poses (KiCad board mm, degrees), locks, holds, boxes; by refs or near a point; paged.",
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
                "include_ids": {"type": "boolean", "default": True},
                "cursor": ref("cursor"),
            }
        ),
        _out(
            {
                "state_hash": ref("hash"),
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
            }
        ),
    ),
    ToolDef(
        "get_facts",
        "Derived board facts (nets, groups, anchors, ...), paged item by item.",
        _in({"kinds": arr(_S, maxItems=20), "cursor": ref("cursor")}),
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
        "preview_actions",
        "Dry run of a list of actions (same shape as report fix entries): resolved moves, score delta and "
        "violation diff. Nothing is changed.",
        _in(_ACTION_INPUT, ["actions"]),
        _out(_PREVIEW_PROPS, _PREVIEW_REQUIRED),
    ),
    ToolDef(
        "apply_actions",
        "Apply a list of actions as ONE step (one undo entry in KiCad). Without begin it runs in its own "
        "transaction and commits through the HARD gate. Pass expected_state_hash from your last read.",
        _in({**_ACTION_INPUT, "message": {"type": "string", "maxLength": 80}}, ["actions"]),
        _out(
            {**_PREVIEW_PROPS, **_APPLY_PROPS},
            [*_PREVIEW_REQUIRED, *_APPLY_PROPS],
        ),
        writes=True,
    ),
    ToolDef(
        "apply_fix",
        "Apply (or preview with dry_run) fix[index] of a violation through the same path as apply_actions.",
        _in(
            {
                "violation_id": ref("violationId"),
                "index": {"type": "integer", "minimum": 0, "maximum": 9, "default": 0},
                "dry_run": {"type": "boolean", "default": False},
                "expected_state_hash": ref("hash"),
                "auto_legalise": {"type": "boolean", "default": True},
            },
            ["violation_id"],
        ),
        _out(
            {
                **_PREVIEW_PROPS,
                **_APPLY_PROPS,
                "fix": obj({"tool": _S, "args": {"type": "object"}}, ["tool", "args"]),
            },
            [*_PREVIEW_REQUIRED, "fix"],
        ),
        writes=True,
    ),
    ToolDef(
        "begin",
        "Open a transaction: a checkpoint to commit or roll back several steps together.",
        _in({"label": {"type": "string", "maxLength": 80}}),
        _out({"txn": ref("txn"), "checkpoint": _I, **_SCORE_STATE}),
    ),
    ToolDef(
        "commit",
        "Commit the open transaction through the HARD gate: when the HARD count rose it is rolled back.",
        _in(),
        _out(_COMMIT_PROPS),
        writes=True,
    ),
    ToolDef(
        "rollback",
        "Roll back the open transaction with one compensating commit.",
        _in(),
        _out(
            {k: v for k, v in _COMMIT_PROPS.items() if k not in ("committed", "hard_before", "hard_after")}
            | {"rollback": ref("rollback")}
        ),
        writes=True,
    ),
    ToolDef(
        "revert_to",
        "Go back to a checkpoint with a compensating transaction (HARD gated). Parts the user touched since "
        "are reported as conflict_refs.",
        _in({"checkpoint": {"type": "integer", "minimum": 0}}, ["checkpoint"]),
        _out(_COMMIT_PROPS),
        writes=True,
    ),
    ToolDef(
        "render_overlays",
        "Draw violation markers on the overlay layer the human chose (one commit).",
        _in(
            {
                "tiers": arr({"enum": ["HARD", "SOFT"]}),
                "rules": arr(_S, maxItems=20),
                "top": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            }
        ),
        _out({"layer": _S, "created": _I, "deleted": _I, "state_hash": ref("hash")}),
        writes=True,
    ),
    ToolDef(
        "clear_overlays",
        "Remove every copperlint overlay marker (one commit); other items are untouched.",
        _in(),
        _out({"deleted": _I, "missing": _I}),
        writes=True,
        idempotent=True,
    ),
    ToolDef(
        "select_in_kicad",
        "Select (and zoom to) parts in KiCad so the human sees what you mean. Live sessions only.",
        _in(
            {
                "refs": arr(ref("ref"), maxItems=50),
                "ids": arr(ref("cid"), maxItems=50),
                "violation_id": ref("violationId"),
                "zoom": {"type": "boolean", "default": True},
            },
            oneOf=[{"required": ["refs"]}, {"required": ["ids"]}, {"required": ["violation_id"]}],
        ),
        _out({"selected_refs": _STRS, "zoomed": _B}),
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
        "get_job",
        "Status and result of a job (DRC or human checkpoint).",
        _in({"job": {"type": "string", "pattern": "^job-[1-9][0-9]*$"}}, ["job"]),
        _out(
            {
                "job": _S,
                "kind": {"enum": ["drc", "checkpoint"]},
                "status": {"enum": ["queued", "running", "done", "failed", "cancelled"]},
                "result": {"type": "object"},
                "error": obj({"code": _S, "message": _S}, ["code", "message"]),
            },
            ["job", "kind", "status"],
        ),
    ),
    ToolDef(
        "request_human_checkpoint",
        "Ask the human to look and decide (CP2, CP3 or review) in the copperlint window; poll get_job.",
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
)


TOOL_NAMES: Final = tuple(t.name for t in TOOLS)
BY_NAME: Final = {t.name: t for t in TOOLS}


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


def input_schema(name: str) -> Schema:
    return _embed(BY_NAME[name].input)


def output_schema(name: str) -> Schema:
    t = BY_NAME[name]
    root: Schema = {"type": "object", "anyOf": [t.output, ref("error")]}
    return _embed(root)


def tool_annotations(t: ToolDef) -> Schema:
    if not t.writes and t.name not in ("begin", "run_drc", "request_human_checkpoint"):
        return {"readOnlyHint": True, "openWorldHint": False}
    return {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": t.idempotent,
        "openWorldHint": False,
    }


def tool_list(structured_content: bool = True) -> list[Schema]:
    """The ``tools/list`` result entries, in catalogue order."""
    out: list[Schema] = []
    for t in TOOLS:
        entry: Schema = {
            "name": t.name,
            "description": t.description,
            "inputSchema": input_schema(t.name),
            "annotations": tool_annotations(t),
        }
        if structured_content:
            entry["outputSchema"] = output_schema(t.name)
        out.append(entry)
    return out
