"""Synthetic routed boards, facts and intent for the routing-stage rule tests (millimetres in, nm out)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from unit.copper.synth import BoardSpec, PadSpec, PartSpec, nm, rect, trk, via, zone

from copperlint.copper import CopperModel
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Move, Rule, RuleContext, Violation

__all__ = [
    "BoardSpec",
    "PadSpec",
    "PartSpec",
    "approved_loop",
    "ctx_for",
    "facts_for",
    "key_of",
    "move",
    "nm",
    "placement_from",
    "rect",
    "run",
    "trk",
    "via",
    "zone",
]

MM = 1_000_000


def key_of(static: BoardStatic, ref: str) -> str:
    return next(f.key for f in static.footprints if f.ref == ref)


def row_of(static: BoardStatic, ref: str) -> int:
    return next(i for i, f in enumerate(static.footprints) if f.ref == ref)


def facts_for(
    static: BoardStatic,
    *,
    kinds: Mapping[str, str] | None = None,
    comps: Mapping[str, tuple[str, str, str]] | None = None,
    connectors: Sequence[str] = (),
    edge: Sequence[str] = (),
    decaps: Sequence[tuple[str, str, str, Sequence[tuple[str, str]]]] = (),
) -> dict[str, Any]:
    """``comps``: ref to (role, lib_id, value). ``decaps``: (cap ref, supply, ground, [(ic ref, pad)])."""

    def ref(r: str) -> dict[str, str]:
        return {"id": key_of(static, r), "ref": r}

    names = {p.net for f in static.footprints for p in f.pads if p.net}
    nets = [
        {"name": n, "kind": (kinds or {}).get(n, "signal"), "plane_net": False, "pin_count": 2}
        for n in sorted(names)
    ]
    components = []
    for f in static.footprints:
        role, lib, value = (comps or {}).get(f.ref, ("other", f.lib_id, ""))
        components.append({"id": f.key, "ref": f.ref, "role": role, "lib_id": lib, "value": value})
    return {
        "schema": "copperlint/facts@0",
        "nets": nets,
        "components": components,
        "connectors": [
            {"component": ref(c), "pin_count": 2, "edge_candidate": c in edge} for c in connectors
        ],
        "decap_candidates": [
            {
                "component": ref(c),
                "class": "decap",
                "nets": [s, g],
                "pins": [{**ref(r), "pad": p} for r, p in pins],
            }
            for c, s, g, pins in decaps
        ],
    }


def approved_loop(loop_id: str, pins: Sequence[str], **params: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": loop_id,
        "status": "approved",
        "provenance": {"by": "human"},
        "pins": list(pins),
    }
    if params:
        entry["params"] = params
    return {"hot_loops": [entry]}


def ctx_for(
    rule: Rule,
    facts: Mapping[str, Any] | None,
    board: tuple[BoardStatic, Placement, Routing],
    params: Mapping[str, Any] | None = None,
    *,
    copper: bool = True,
) -> RuleContext:
    static, placement, routing = board
    return RuleContext(
        rule.id,
        9.0,
        {},
        facts=dict(facts or {}),
        params=dict(params or {}),
        copper=CopperModel(static, placement, routing) if copper else None,
    )


def run(
    rule: Rule,
    board: tuple[BoardStatic, Placement, Routing],
    facts: Mapping[str, Any] | None = None,
    intent: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> tuple[list[Violation], RuleContext]:
    ctx = ctx_for(rule, facts, board, params)
    return rule.violations(*board, intent or {}, ctx), ctx


def move(static: BoardStatic, ref: str, x_mm: float, y_mm: float) -> Move:
    return Move((row_of(static, ref),), (nm(x_mm),), (nm(y_mm),), (0,), (0,))


def placement_from(base: Placement, x: Sequence[int], y: Sequence[int]) -> Placement:
    return Placement(
        np.array(x, dtype=np.int64),
        np.array(y, dtype=np.int64),
        base.rot,
        base.side,
        base.locked,
        base.outline,
    )
