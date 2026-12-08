"""AREA: the board is no larger than its parts need, and fits the box the intent fixes.

* ``area``: outline area (outer ring minus cut-outs) against ``max_area_ratio`` times the area the parts
  need (sum of their courtyard areas, the box around the pads for a part without one). Skipped when the
  intent says the outline is fixed.
* ``width`` / ``height``: the bounding box of the outline against the intent's maximum extents.

A footprint move changes neither the outline nor the area the parts need, so ``delta_cost`` is exactly zero
and the placer holds the rule at its start value; resizing the outline is a different edit, evaluated by
running the rule again.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.geometry import area2
from copperlint.core.model import BoardStatic, Outline, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin._extent import cover_area
from copperlint.rules.builtin._intent import as_map
from copperlint.rules.registry import REGISTRY

RULE_ID = "AREA"

PARAMS: Mapping[str, Param] = {
    "max_area_ratio": Param(
        1.9,
        "ratio",
        "corpus 85th percentile of outline area / sum of courtyard areas: 15 public boards, p50 1.60, "
        "p75 1.79, p85 1.86, p90 2.70, max 10.66, rounded up",
        minimum=0.0,
    ),
}


@dataclass(frozen=True, slots=True)
class _Check:
    kind: str
    measured: int
    limit: int
    unit: str
    ref: Limit


@dataclass(frozen=True)
class _State(RuleState):
    """Nothing a footprint move can change."""


def _outline_area(outline: Outline) -> int:
    return abs(area2(outline.outer)) // 2 - sum(abs(area2(h)) // 2 for h in outline.holes)


def _num(raw: object) -> int | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return mm_to_nm(raw)
    return None


def _checks(
    static: BoardStatic, placement: Placement, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[_Check], bool]:
    """The measurable checks, and whether the board gave anything to judge at all."""
    board = as_map(intent.get("board"))
    out: list[_Check] = []
    pts = placement.outline.outer.pts
    for kind, axis, key in (("width", 0, "max_width_mm"), ("height", 1, "max_height_mm")):
        limit = _num(board.get(key))
        if limit is not None:
            # the extent limits are statements of the intent's own board section
            ref = Limit(key, nm_to_mm(limit), "board", "board")
            out.append(_Check(kind, int(pts[:, axis].max() - pts[:, axis].min()), limit, "mm", ref))
    if board.get("fixed_outline") is True:
        return out, bool(out)
    need = sum(cover_area(fp) for fp in static.footprints)
    if need <= 0:
        ctx.unknown("courtyard_missing", "no part has a courtyard or pads; the board area cannot be compared")
        return out, bool(out)
    ratio = ctx.limit_for("max_area_ratio", PARAMS)
    alpha = float(ratio.value)
    out.insert(0, _Check("area", _outline_area(placement.outline), round(alpha * need), "mm2", ratio))
    return out, True


class Area:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        checks, judged = _checks(static, placement, intent, ctx)
        if not judged:
            ctx.not_applicable("the outline is fixed, or no part has an area to compare with")
            return []
        pts = placement.outline.outer.pts
        at = (int((pts[:, 0].max() + pts[:, 0].min()) // 2), int((pts[:, 1].max() + pts[:, 1].min()) // 2))
        out: list[Violation] = []
        for c in checks:
            if c.limit > 0 and c.measured > c.limit:
                out.append(
                    Violation(
                        RULE_ID,
                        (),
                        (),
                        c.kind,
                        c.measured,
                        c.limit,
                        "mm2" if c.unit == "mm2" else "mm",
                        at,
                        cost=(c.measured - c.limit) / c.limit,
                        limit_ref=c.ref,
                        side="both",
                        extra={"kind": c.kind},
                    )
                )
        return out

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the checks (area, width, height) the intent and the board allow."""
        checks, _ = _checks(
            static, placement, intent, RuleContext(RULE_ID, ctx.weight, ctx.fab, params=ctx.params)
        )
        return len(checks), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _State()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: a footprint move changes neither the outline nor the area the parts need."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

    def hint(self, v: Violation) -> str:
        if v.unit == "mm2":
            return (
                f"The board is {v.measured / 1e12:.0f} mm2 "
                f"against {(v.limit or 0) / 1e12:.0f} mm2 the parts justify; shrink the outline."
            )
        return (
            f"The board {v.discriminator} is {nm_to_mm(v.measured):.2f} mm, "
            f"the intent allows {nm_to_mm(v.limit or 0):.2f} mm."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if v.unit == "mm2":
            return [FixAction("resize_outline", {"area_mm2": round((v.limit or 0) / 1e12, 3)})]
        return [FixAction("resize_outline", {"kind": v.discriminator, "extent_mm": nm_to_mm(v.limit or 0)})]


REGISTRY.register(Area())
