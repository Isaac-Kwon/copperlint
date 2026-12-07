"""Helpers for the routed-rule tests: the synthetic board builder of the copper tests and a rule runner."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tests.unit.copper.synth import BoardSpec, PadSpec, PartSpec, nm, poly, trk, via, zone
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "unit" / "copper"))
    from synth import BoardSpec, PadSpec, PartSpec, nm, poly, trk, via, zone

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Rule, RuleContext, Violation

__all__ = ["BoardSpec", "PadSpec", "PartSpec", "facts_of", "nm", "poly", "run", "trk", "via", "zone"]

BoardTuple = tuple[BoardStatic, Placement, Routing]


def facts_of(
    static: BoardStatic,
    roles: Mapping[str, str] | None = None,
    kinds: Mapping[str, str] | None = None,
    candidates: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Facts by part reference (role) and net name (kind); unlisted nets are signals."""
    roles = roles or {}
    kinds = kinds or {}
    return {
        "schema": "copperlint/facts@0",
        "nets": [
            {"name": n.name, "kind": kinds.get(n.name, "signal"), "plane_net": False} for n in static.nets
        ],
        "components": [
            {
                "id": fp.key,
                "ref": fp.ref,
                "package_class": "unknown",
                "height_mm": None,
                "height_source": "none",
                "role": roles.get(fp.ref, "other"),
            }
            for fp in static.footprints
        ],
        "diff_pair_candidates": [{"p": p, "n": n} for p, n in (candidates or [])],
    }


def run(
    rule: Rule,
    board: BoardTuple,
    *,
    facts: Mapping[str, Any] | None = None,
    intent: Mapping[str, Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> tuple[list[Violation], RuleContext]:
    static, placement, routing = board
    ctx = RuleContext(
        rule.id, 3.0, {}, facts=facts if facts is not None else facts_of(static), params=params or {}
    )
    vs = rule.violations(static, placement, routing, intent or {}, ctx)
    return vs, ctx
