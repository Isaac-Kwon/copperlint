"""MEANDER-UNMATCHED: serpentine copper on a net that has no length target.

Fast nets get length-matched, slow nets should not wiggle: a serpentine on a net that no length or timing
entry asks for is wasted board area and extra loop and crosstalk for nothing.

Scope: fully routed signal nets (not power, ground or plane nets) that no length or timing entry owns
(the set ROUTE-DETOUR leaves out as well): a differential pair, a matched group (whether or not it states a
limit), a net class with a length, delay or skew field, a clock that is matched or limited, a CON-NET-LEN
entry (its ``net``, or the net of its ``from`` and ``to`` pins when both are pins on one net), and a sensor
chain pair. Entries may name nets with glob patterns. A net class whose length field is null owns nothing. The
``exempt_nets`` parameter (comma-separated names) adds nets.

Since version 2 the owned set is the shared one. Against version 1 this adds a matched or limited clock, the
pin form of a CON-NET-LEN entry and nets named by a glob pattern, and it no longer counts a net class whose
length field is null.

Along the net's trunk (the shortest copper path between the two pads that are furthest apart) the copper is
cut into legs: runs of pieces that stay within 20 degrees of the first piece of the leg, on one layer.
Legs shorter than ``min_leg_mm`` are dropped. A reversal is a leg pair two apart (i, i + 2), antiparallel
within 20 degrees, whose connecting leg is at most ``max_amplitude_mm`` long. A meander is
``min_reversals`` or more consecutive reversals (i, i + 2, i + 4, ...) on one layer; a detour around an
obstacle makes at most two, so it does not fire. One finding per meander region: its bounding box, and the
extra length (the region's copper length minus the straight chord between its ends).

Cost per finding is extra length / L0, L0 the courtyard size constant of the board (as HPWL and LOOP-AREA).
Routed-only: placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel
from copperlint.copper.kernels import idist
from copperlint.core.geometry import sincos_q30
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._length_owner import length_owned_nets
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import courtyard_l0
from copperlint.rules.registry import REGISTRY

RULE_ID = "MEANDER-UNMATCHED"
MAX_PADS = 24
ANGLE_MDEG = 20_000
"""Legs within this angle are one leg; legs this close to opposite are antiparallel. Heuristic."""
_SCALE = 1 << 30

PARAMS: Mapping[str, Param] = {
    "min_leg_mm": Param(
        0.3,
        "mm",
        "heuristic default: shorter legs are corners, pad escapes and jogs, not serpentine runs; "
        "candidate (unverified) source",
        minimum=0.0,
    ),
    "max_amplitude_mm": Param(
        3.0,
        "mm",
        "heuristic default: the connecting leg of a serpentine turn is a few track pitches long, a longer "
        "one is a route, not a turn; candidate (unverified) source",
        minimum=0.0,
    ),
    "min_reversals": Param(
        3,
        "count",
        "heuristic default: one detour makes at most two reversals, so three in a row are a serpentine",
        minimum=1.0,
    ),
    "exempt_nets": Param(
        "",
        "none",
        "comma-separated net names that are matched outside the intent; empty by default",
    ),
}


@dataclass(frozen=True, slots=True)
class _Leg:
    layer: int
    a: tuple[int, int]
    b: tuple[int, int]
    start: int
    """Distance along the route from its first pad to ``a``, nm."""
    end: int

    @property
    def vec(self) -> tuple[int, int]:
        return (self.b[0] - self.a[0], self.b[1] - self.a[1])

    @property
    def length2(self) -> int:
        x, y = self.vec
        return x * x + y * y


@dataclass(frozen=True, slots=True)
class _Meander:
    net: str
    layer: str
    bbox: tuple[int, int, int, int]
    extra: int
    reversals: int


def _close(ux: int, uy: int, wx: int, wy: int) -> bool:
    """Exact: the angle between the two vectors is at most ``ANGLE_MDEG`` (same direction)."""
    dot = ux * wx + uy * wy
    c = sincos_q30(ANGLE_MDEG)[1]
    return dot > 0 and dot * dot * (_SCALE * _SCALE) >= c * c * (ux * ux + uy * uy) * (wx * wx + wy * wy)


def _legs(route: pp.Route, min_leg: int) -> list[_Leg]:
    legs: list[_Leg] = []
    cur: _Leg | None = None
    for p in route.pieces:
        end = p.start + p.length
        if cur is not None and cur.layer == p.layer and cur.b == p.a:
            x, y = cur.vec
            if _close(x, y, p.b[0] - p.a[0], p.b[1] - p.a[1]):
                cur = _Leg(cur.layer, cur.a, p.b, cur.start, end)
                continue
        if cur is not None:
            legs.append(cur)
        cur = _Leg(p.layer, p.a, p.b, p.start, end)
    if cur is not None:
        legs.append(cur)
    return [g for g in legs if g.length2 >= min_leg * min_leg and g.length2 > 0]


def _reversal(legs: Sequence[_Leg], i: int, max_amp: int) -> bool:
    a, mid, b = legs[i], legs[i + 1], legs[i + 2]
    if not (a.layer == mid.layer == b.layer) or mid.length2 > max_amp * max_amp:
        return False
    bx, by = b.vec
    return _close(a.vec[0], a.vec[1], -bx, -by)


def _regions(legs: Sequence[_Leg], max_amp: int, min_rev: int) -> list[tuple[int, int, int]]:
    """``(first leg, last leg, reversal count)`` of every run of consecutive reversals."""
    rev = {i for i in range(len(legs) - 2) if _reversal(legs, i, max_amp)}
    out: list[tuple[int, int, int]] = []
    for i in sorted(rev):
        if i - 2 in rev:
            continue
        j = i
        while j + 2 in rev:
            j += 2
        n = (j - i) // 2 + 1
        if n >= min_rev:
            out.append((i, j + 2, n))
    return out


def _exempt(static: BoardStatic, intent: Mapping[str, Any], names: set[str], ctx: RuleContext) -> set[str]:
    """Nets a length or timing entry owns (the shared definition, every matched group counted), a sensor
    chain pair, or the ``exempt_nets`` parameter."""
    out = length_owned_nets(static, intent, ctx, RULE_ID, all_groups=True)
    for entry in approved(intent, "sensor_chains"):
        for item in (entry.get("p"), entry.get("n")):
            text = str(item)
            out.update(n for n in ([text] if text in names else text.split("+")) if n in names)
    for item in str(ctx.param("exempt_nets", PARAMS)).split(","):
        text = item.strip()
        out.update(n for n in ([text] if text in names else text.split("+")) if n in names)
    return out


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[_Meander], list[str]]:
    model = ctx.copper if isinstance(ctx.copper, CopperModel) else CopperModel(static, placement, routing)
    kinds = {str(n.get("name")): str(n.get("kind")) for n in as_list(ctx.facts.get("nets"))}
    names = {n.name for n in static.nets}
    skip = _exempt(static, intent, names, ctx)
    classed = {
        str(x)
        for e in approved(intent, "net_classes")
        if e.get("kind") in ("power", "ground")
        for x in as_list(e.get("nets"))
    }
    min_leg = mm_to_nm(float(ctx.param("min_leg_mm", PARAMS)))
    max_amp = mm_to_nm(float(ctx.param("max_amplitude_mm", PARAMS)))
    min_rev = int(ctx.param("min_reversals", PARAMS))
    found: list[_Meander] = []
    checked: list[str] = []
    for net in sorted(n for n in names if kinds.get(n, "signal") == "signal"):
        if net in skip or net in classed:
            continue
        pads = model.net_pads(net)
        if len({r.fp for r in pads}) < 2 or len(pads) > MAX_PADS:
            continue
        if len(model.net_tracks(net)) + len(model.net_arcs(net)) < 2 * min_rev + 1:
            continue  # too few pieces to hold the legs of a meander
        graph = model.net(net)
        if not graph.is_fully_routed():
            continue
        trunk = pp.diameter(graph, pads)
        if trunk is None:
            continue
        checked.append(net)
        route = pp.route_of(trunk)
        legs = _legs(route, min_leg)
        layers = {model.layer_index[n]: n for n in model.layer_index}
        for first, last, n in _regions(legs, max_amp, min_rev):
            span = legs[first : last + 1]
            xs = [p[0] for g in span for p in (g.a, g.b)]
            ys = [p[1] for g in span for p in (g.a, g.b)]
            copper = span[-1].end - span[0].start
            extra = max(0, copper - idist(span[0].a, span[-1].b))
            found.append(
                _Meander(
                    net,
                    layers.get(span[0].layer, str(span[0].layer)),
                    (min(xs), min(ys), max(xs), max(ys)),
                    extra,
                    n,
                )
            )
    found.sort(key=lambda m: (m.net, m.layer, m.bbox))
    return found, checked


class MeanderUnmatched(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 2
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset({"tracks"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found, checked = _evaluate(static, placement, routing, intent, ctx)
        if not checked:
            ctx.not_applicable("no fully routed signal net outside the length and timing intent")
        l0 = max(1, courtyard_l0(static, placement.outline))
        out: list[Violation] = []
        for m in found:
            x0, y0, x1, y1 = m.bbox
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"{m.net}|{m.layer}|{x0},{y0}",
                    m.extra,
                    0,
                    "mm",
                    ((x0 + x1) // 2, (y0 + y1) // 2),
                    cost=m.extra / l0,
                    nets=(m.net,),
                    extra={
                        "net": m.net,
                        "layer": m.layer,
                        "bbox": list(m.bbox),
                        "reversals": m.reversals,
                    },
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
        """Instances are the fully routed nets outside the length intent; a net fired with any meander."""
        _, checked = _evaluate(static, placement, routing, intent, ctx)
        return len(checked), len({v.nets[0] for v in violations})

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e.get('net')} has a serpentine of {e.get('reversals')} turns on {e.get('layer')} that adds "
            f"{fmt_mm(v.measured)} mm of copper, but no length or timing entry asks for it; straighten it, "
            "or declare the net in a matched group."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        net = str(v.extra.get("net", ""))
        return [FixAction("reroute_hint", {"net": net, "change": "straighten"})]


REGISTRY.register(MeanderUnmatched())
