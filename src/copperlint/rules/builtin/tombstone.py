"""TOMBSTONE: copper meeting the two pads of a small chip part must be of similar size.

A pad that sits in a solid pour next to a pad that ends in a thin trace heats up slower, and the part can
stand on its end in reflow. For every 2-pad SMD part of a small package class, the length of a ring just
outside each pad that lies in same-net copper (tracks, vias, zone fill) is measured, the ratio of the
larger to the smaller (at least the floor) is the asymmetry, and parts above the limit are reported.

Routing-only rule: placement moves do not move copper, so ``delta_cost`` returns no change and the placer
holds this rule at its starting value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.core.geometry import overlap_area
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin._routed import copper_of
from copperlint.rules.builtin._soft_common import fact_components
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY

PARAMS: Mapping[str, Param] = {
    "tombstone_classes": Param(
        "chip_0201,chip_0402",
        "none",
        "provisional default: 0402 and smaller; 0603 optional",
    ),
    "max_ratio": Param(
        6.0,
        "ratio",
        "corpus 85th percentile of 420 small chip parts on 5 public boards (5.7, rounded up); the "
        "assembler guides ask for equal trace widths and thermal relief with no number, and a limit of 2 "
        "would flag half of the human-routed parts",
        minimum=1.0,
        keys=frozenset({"part"}),
        stricter="lower",
    ),
    "delta_um": Param(50.0, "um", "provisional default", minimum=1.0),
    "c_floor_mm": Param(0.1, "mm", "provisional default", minimum=0.0),
}

PPM = 1_000_000


@dataclass(frozen=True)
class TombstoneState(RuleState):
    """Nothing to track: copper does not move with a placement move."""


@dataclass(frozen=True, slots=True)
class Candidate:
    row: int
    pads: tuple[int, int]
    cls: str


def _candidates(static: BoardStatic, ctx: RuleContext) -> list[Candidate]:
    classes = {c.strip() for c in str(ctx.param("tombstone_classes", PARAMS)).split(",") if c.strip()}
    comps = fact_components(ctx.facts)
    out: list[Candidate] = []
    for row, fp in enumerate(static.footprints):
        copper_pads = [i for i, p in enumerate(fp.pads) if p.kind is not PadKind.NPTH]
        if len(copper_pads) != 2 or any(
            fp.pads[i].kind not in (PadKind.SMD, PadKind.CONNECT) for i in copper_pads
        ):
            continue
        info = comps.get(fp.key)
        cls = str(info.get("package_class", "unknown")) if info is not None else "unknown"
        if cls == "unknown":
            ctx.unknown(
                "package_class",
                "TOMBSTONE: package class unknown; a 2-pad part is not judged by pad size",
                (fp.ref,),
                (fp.key,),
            )
            continue
        if cls in classes:
            out.append(Candidate(row, (copper_pads[0], copper_pads[1]), cls))
    return out


def _zone_unfilled_at_pad(static: BoardStatic, routing: Routing, cand: Candidate, model: CopperModel) -> bool:
    """A zone of the pad's net without fill reaches the pad: the fill decides, and it is not there."""
    fp = static.footprints[cand.row]
    for zi in model.unfilled_zones:
        z = routing.zones[zi]
        for pi in cand.pads:
            pad = fp.pads[pi]
            if z.net is None or z.net != pad.net:
                continue
            pc = model.pad(PadRef(cand.row, pi))
            names = {model.layers[li] for li in pc.layers}
            if not names & set(z.layers):
                continue
            if overlap_area(pc.polygon, z.outline) > 0:
                return True
    return False


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    ctx: RuleContext,
    intent: Mapping[str, Any],
) -> tuple[list[Violation], int]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    model = copper_of(ctx, static, placement, routing)
    delta = mm_to_nm(float(ctx.param("delta_um", PARAMS)) / 1000)
    floor = mm_to_nm(float(ctx.param("c_floor_mm", PARAMS)))
    cands = _candidates(static, ctx)
    out: list[Violation] = []
    for cand in cands:
        fp = static.footprints[cand.row]
        if _zone_unfilled_at_pad(static, routing, cand, model):
            ctx.unknown(
                "TOMBSTONE:zone_unfilled",
                "a zone of the pad's net has no fill; its contact cannot be measured",
                (fp.ref,),
                (fp.key,),
            )
            continue
        ratio_ref = ctx.limit_for("max_ratio", PARAMS, (part_key(fp),))
        ratio_limit = Fraction(str(ratio_ref.value))
        refs = [PadRef(cand.row, pi) for pi in cand.pads]
        c = [model.contact_width(r, delta) for r in refs]
        big, small = max(c), min(c)
        den = max(small, floor)
        if den <= 0:
            continue
        ratio = Fraction(big, den)
        if ratio <= ratio_limit:
            continue
        starved = 0 if c[0] <= c[1] else 1
        pad_a, pad_b = (fp.pads[i] for i in cand.pads)
        side = int(placement.side[cand.row])
        out.append(
            Violation(
                "TOMBSTONE",
                (fp.key,),
                (fp.ref,),
                "pads",
                div_round(ratio.numerator * PPM, ratio.denominator),
                div_round(ratio_limit.numerator * PPM, ratio_limit.denominator),
                "ratio",
                (int(placement.x[cand.row]), int(placement.y[cand.row])),
                cost=float(ratio / ratio_limit - 1),
                limit_ref=ratio_ref,
                side="bottom" if side == 1 else "top",
                nets=tuple(n for n in (pad_a.net, pad_b.net) if n is not None),
                pins=(f"{fp.ref}.{pad_a.number}", f"{fp.ref}.{pad_b.number}"),
                extra={
                    "package": cand.cls,
                    "pad_a": pad_a.number,
                    "pad_b": pad_b.number,
                    "contact_a": c[0],
                    "contact_b": c[1],
                    "starved": pad_a.number if starved == 0 else pad_b.number,
                    "starved_net": (pad_a if starved == 0 else pad_b).net or "",
                    "wanted": -(-big * ratio_limit.denominator // ratio_limit.numerator),
                    "limit_ratio": float(ratio_limit),
                },
            )
        )
    return out, len(cands)


class Tombstone:
    id = "TOMBSTONE"
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()
    """Copper (tracks or a filled zone) is checked in ``violations``: the engine knows no ``copper`` token."""

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        if not (routing.tracks or routing.arcs or any(z.filled for z in routing.zones)):
            ctx.not_applicable("needs copper: no tracks and no filled zones")
            return []
        out, checked = _evaluate(static, placement, routing, ctx, intent)
        if checked == 0:
            ctx.not_applicable("no 2-pad chip part of the configured small package classes")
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
        """Instances are the small 2-pad chip parts."""
        return len(_candidates(static, ctx)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return TombstoneState()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

    def hint(self, v: Violation) -> str:
        e = v.extra
        mm = nm_to_mm
        return (
            f"{v.refs[0]} ({e['package']}): pad {e['pad_a']} meets "
            f"{mm(int(e['contact_a'])):.2f} mm of copper, "
            f"pad {e['pad_b']} {mm(int(e['contact_b'])):.2f} mm (ratio {v.measured / PPM:.1f}, limit "
            f"{float(e['limit_ratio']):g}). Give both pads similar copper: relief or narrow the large side, "
            f"or widen the thin side to {mm(int(e['wanted'])):.2f} mm."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        net = str(v.extra["starved_net"])
        actions = [FixAction("reroute_hint", {"ref": v.refs[0], "net": net})] if net else []
        if net:
            actions.append(
                FixAction("widen_track", {"net": net, "width_mm": nm_to_mm(int(v.extra["wanted"]))})
            )
        return actions


REGISTRY.register(Tombstone())
