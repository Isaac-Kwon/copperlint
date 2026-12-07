"""Synthetic boards, facts and intent for the proximity rule tests. Axis-aligned, exact in nm."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Net,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    Routing,
    StackUp,
)
from copperlint.rules.base import Move, Priority, Rule, RuleContext, Violation
from copperlint.rules.registry import REGISTRY

MM = 1_000_000
Pose = tuple[int, int, int, int]


def pad(
    number: str,
    net: str | None,
    at: tuple[int, int] = (0, 0),
    size: tuple[int, int] = (500_000, 500_000),
    pintype: str | None = None,
    function: str | None = None,
) -> Pad:
    return Pad(
        number,
        PadKind.SMD,
        PadShape.RECT,
        at,
        0,
        size,
        ("F.Cu",),
        net=net,
        pinfunction=function,
        pintype=pintype,
    )


def part(index: int, ref: str, pads: Sequence[Pad]) -> Footprint:
    return Footprint(
        ref=ref,
        fp_uuid=f"9b0f3e11-0000-4000-8000-{index:012d}",
        lib_id="Lib:Part",
        symbol_path=f"/5d1e7c2a-0000-4000-8000-{index:012d}",
        pads=tuple(pads),
    )


@dataclass
class Board:
    static: BoardStatic
    placement: Placement
    routing: Routing
    rows: dict[str, int]

    def fp(self, ref: str) -> Footprint:
        return self.static.footprints[self.rows[ref]]

    def comp(self, ref: str) -> dict[str, str]:
        return {"id": self.fp(ref).key, "ref": ref}

    def pin(self, ref: str, number: str) -> dict[str, str]:
        return {**self.comp(ref), "pad": number}

    def move(self, ref: str, x: int, y: int, rot: int = 0, side: int = 0) -> Move:
        return Move((self.rows[ref],), (x,), (y,), (rot,), (side,))

    def pose(self, ref: str) -> Pose:
        r = self.rows[ref]
        p = self.placement
        return (int(p.x[r]), int(p.y[r]), int(p.rot[r]), int(p.side[r]))


def build(parts: Sequence[tuple[Footprint, Pose]], thickness: int = 1_600_000) -> Board:
    ordered = sorted(parts, key=lambda t: t[0].key)
    fps = tuple(f for f, _ in ordered)
    names = sorted({p.net for f in fps for p in f.pads if p.net is not None})
    static = BoardStatic(fps, tuple(Net(n) for n in names), StackUp((), thickness))
    ring = Polygon(
        np.array([[-500 * MM, -500 * MM], [500 * MM, -500 * MM], [500 * MM, 500 * MM], [-500 * MM, 500 * MM]])
    )
    placement = Placement(
        np.array([p[0] for _, p in ordered], dtype=np.int64),
        np.array([p[1] for _, p in ordered], dtype=np.int64),
        np.array([p[2] for _, p in ordered], dtype=np.int64),
        np.array([p[3] for _, p in ordered], dtype=np.int8),
        np.zeros(len(ordered), dtype=np.bool_),
        Outline(ring),
    )
    return Board(static, placement, Routing(), {f.ref: i for i, (f, _) in enumerate(ordered)})


def with_placement(
    b: Board, x: Sequence[int], y: Sequence[int], rot: Sequence[int], side: Sequence[int]
) -> Board:
    placement = Placement(
        np.array(x, dtype=np.int64),
        np.array(y, dtype=np.int64),
        np.array(rot, dtype=np.int64),
        np.array(side, dtype=np.int8),
        b.placement.locked,
        b.placement.outline,
    )
    return Board(b.static, placement, b.routing, b.rows)


def facts(
    *,
    nets: Mapping[str, str] | None = None,
    decaps: Sequence[dict[str, Any]] = (),
    crystals: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    return {
        "schema": "copperlint/facts@0",
        "nets": [{"name": n, "kind": k} for n, k in sorted((nets or {}).items())],
        "decap_candidates": list(decaps),
        "crystals": list(crystals),
    }


def decap(
    b: Board, cap: str, supply: str, pins: Sequence[tuple[str, str]], cls: str = "decap"
) -> dict[str, Any]:
    return {
        "component": b.comp(cap),
        "class": cls,
        "nets": [supply, "GND"],
        "pins": [b.pin(r, n) for r, n in pins],
    }


FIRST_DEFAULTS: dict[str, dict[str, Any]] = {
    "PROX-DECAP": {"max_distance_mm": 3.5, "reach_mm": 1000.0},
    "PROX-CRIT": {"load_cap_max_distance_mm": 2.0, "max_distance_mm": 6.0},
}
"""The first provisional limits. The exact-limit tests of the proximity rules are written against them (round
numbers that make the arithmetic readable); the tuned corpus defaults have their own tests."""


def ctx(
    rule: Rule,
    fact_doc: Mapping[str, Any] | None = None,
    fab: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    tuned: bool = False,
) -> RuleContext:
    base = {} if tuned else FIRST_DEFAULTS.get(rule.id, {})
    return RuleContext(
        rule.id,
        9.0,
        fab if fab is not None else {},
        facts=dict(fact_doc or {}),
        params={**base, **(params or {})},
    )


def run(
    rule: Rule,
    b: Board,
    fact_doc: Mapping[str, Any] | None = None,
    intent: Mapping[str, Any] | None = None,
    fab: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> list[Violation]:
    c = ctx(rule, fact_doc, fab, params)
    return rule.violations(b.static, b.placement, b.routing, intent or {}, c)


def proximity_entry(
    entry_id: str,
    rule: str,
    component: str,
    target: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    status: str = "approved",
) -> dict[str, Any]:
    out: dict[str, Any] = {"id": entry_id, "rule": rule, "component": component, "status": status}
    if target is not None:
        out["target"] = target
    if params is not None:
        out["params"] = params
    return out


def registered(rule_id: str) -> Rule:
    return REGISTRY.get(rule_id)


def key(v: Violation) -> tuple[Any, ...]:
    """Everything that must not change under translation (values included)."""
    return (v.rule, v.ids, v.discriminator, v.measured, v.limit, v.cost, v.side, v.nets, v.pins)


P1 = Priority.P1
