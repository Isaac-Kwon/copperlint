"""Helpers for routing-stage rule tests: the synthetic routed boards of the copper tests plus run helpers."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tests.unit.copper.synth import BoardSpec, PadSpec, PartSpec, nm, pad_of, poly, rect, trk, via, zone
else:
    sys.path.insert(0, str(Path(__file__).parent / "unit" / "copper"))
    from synth import BoardSpec, PadSpec, PartSpec, nm, pad_of, poly, rect, trk, via, zone

from copperlint.copper import CopperModel
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Move, Rule, RuleContext, Violation

__all__ = [
    "BoardSpec",
    "PadSpec",
    "PartSpec",
    "full",
    "moved",
    "nm",
    "pad_of",
    "poly",
    "prepared",
    "rect",
    "run",
    "trk",
    "via",
    "zone",
]


def run(
    rule: Rule,
    spec_or_parts: BoardSpec | tuple[BoardStatic, Placement, Routing],
    *,
    intent: Mapping[str, Any] | None = None,
    facts: Mapping[str, Any] | None = None,
    fab: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
    with_copper: bool = True,
) -> tuple[list[Violation], RuleContext]:
    static, placement, routing = (
        spec_or_parts.build() if isinstance(spec_or_parts, BoardSpec) else spec_or_parts
    )
    ctx = RuleContext(rule.id, 1.0, fab or {}, facts=facts or {}, params=params or {})
    if with_copper:
        ctx.copper = CopperModel(static, placement, routing)
    vs = rule.violations(static, placement, routing, intent or {}, ctx)
    return vs, ctx


def prepared(
    rule: Rule,
    triple: tuple[BoardStatic, Placement, Routing],
    *,
    intent: Mapping[str, Any] | None = None,
    facts: Mapping[str, Any] | None = None,
    fab: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> Any:
    static, placement, routing = triple
    ctx = RuleContext(rule.id, 1.0, fab or {}, facts=facts or {}, params=params or {})
    ctx.copper = CopperModel(static, placement, routing)
    return rule.prepare(static, placement, routing, intent or {}, ctx)


def moved(
    placement: Placement,
    row: int,
    *,
    x: int | None = None,
    y: int | None = None,
    rot: int | None = None,
    side: int | None = None,
) -> Move:
    return Move(
        (row,),
        (int(placement.x[row]) if x is None else x,),
        (int(placement.y[row]) if y is None else y,),
        (int(placement.rot[row]) if rot is None else rot,),
        (int(placement.side[row]) if side is None else side,),
    )


def full(vs: list[Violation]) -> tuple[int, int]:
    """``(HARD count, HARD magnitude)`` of a violation list."""
    return len(vs), sum(v.magnitude or 0 for v in vs)
