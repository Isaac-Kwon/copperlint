"""HIZ-UNDER: no copper of another potential lies under a high-impedance trace on the next copper layer.

Copper of another net directly above or below a high-impedance trace couples to it through the thin
dielectric: stray capacitance, leakage across the board and pickup, with a plane the worst case. For every
net a ``guards`` entry lists as ``guarded`` the rule walks each track of the net on each copper layer and, on
each copper layer next to it in stack order, measures how much of the track lies over copper of every other
net (tracks, vias, pour pieces and pads, grown by half the track width so the whole trace is judged, not
only its centre line). Each (guarded net, other net, track layer, neighbour layer) whose covered length
exceeds ``max_under_mm`` is reported.

Not judged: the entry's own guard net (a driven guard under the trace is the cure), its ``ignore_nets`` (same
potential, e.g. a virtual ground), the guarded nets of the entry, and pads of parts that carry a pad of the
guarded net (the package fixes that). A pour whose fill is missing is unknown, not clear: the copper model
sees no copper there, so the rule lists the layer as an unknown instead of passing it.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import CopperModel
from copperlint.copper.kernels import isqrt_round, polyline_covered_length
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "HIZ-UNDER"
SECTION = "guards"

_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})

PARAMS: Mapping[str, Param] = {
    "max_under_mm": Param(
        0.5,
        "mm",
        "(heuristic) length of a high-impedance trace that may lie over copper of another potential on the "
        "next layer (a crossing track is its own width long); remove copper under the node (TI LMC6035/6036 "
        "data sheet, section 7.3.1.1, and the op-amp summing-node layout notes in manufacturer application "
        "notes, secondary); no document gives a length",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _pieces(model: CopperModel, net: str, layer: int) -> list[tuple[tuple[int, int], tuple[int, int], int]]:
    """``(a, b, width)`` of the straight pieces of ``net`` on ``layer``, in a fixed order."""
    out: list[tuple[tuple[int, int], tuple[int, int], int]] = []
    for ti in model.net_tracks(net):
        t = model.routing.tracks[ti]
        if model.layer_of(t.layer) == layer and t.start != t.end:
            out.append((t.start, t.end, t.width))
    for ai in model.net_arcs(net):
        a = model.routing.arcs[ai]
        if model.layer_of(a.layer) == layer:
            pts = model.arc_points(ai)
            out.extend((p, q, a.width) for p, q in zip(pts, pts[1:], strict=False) if p != q)
    return sorted(out)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    found: list[Violation] = []
    checked = 0
    entries = approved(intent, SECTION)
    names = model.net_names
    for e in entries:
        eid = str(e.get("id", ""))
        guarded = [str(x) for x in as_list(e.get("guarded"))]
        skip = set(guarded) | {str(x) for x in as_list(e.get("ignore_nets"))}
        if e.get("guard") is not None:
            skip.add(str(e["guard"]))
        for net in guarded:
            if net not in static.net_index:
                ctx.unknown(f"{RULE_ID}:net_missing", f"guards entry {eid}: no net named {net}")
                continue
            keys: list[InstanceKey] = [group_key(f"{SECTION}/{eid}"), net_key(net)]
            lim = ctx.limit_for("max_under_mm", PARAMS, keys)
            limit = mm_to_nm(float(lim.value))
            own_parts = {r.fp for r in model.net_pads(net)}
            net_pads = model.net_pads(net)
            fp0 = static.footprints[net_pads[0].fp] if net_pads else None
            for layer, lname in enumerate(model.layers):
                pieces = _pieces(model, net, layer)
                if not pieces:
                    continue
                xs = [p[0] for a, b, _ in pieces for p in (a, b)]
                ys = [p[1] for a, b, _ in pieces for p in (a, b)]
                wmax = max(w for _, _, w in pieces)
                for adj in model.adjacent_layers(layer):
                    aname = model.layers[adj]
                    if model.ref_unknown(adj, [n for n in names if n not in skip]):
                        ctx.unknown(
                            f"{RULE_ID}:fill_unknown",
                            f"guards entry {eid}: a zone on {aname} has no fill or is hatched, so the copper "
                            f"under {net} on {lname} cannot be judged",
                        )
                    box = hz.grow((min(xs), min(ys), max(xs), max(ys)), wmax)
                    for other in names:
                        if other in skip:
                            continue
                        shapes: list[hz.Shape] = list(model.copper_shapes(other, adj, box))
                        for ref in model.net_pads(other):
                            pc = model.pad(ref)
                            if adj in pc.layers and ref.fp not in own_parts and pc.ring.box_hits(*box):
                                shapes.append(pc.ring)
                        if not shapes:
                            continue
                        checked += 1
                        total = 0
                        worst: tuple[int, tuple[int, int]] | None = None
                        for a, b, w in pieces:
                            pbox = hz.grow(
                                (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])), w
                            )
                            near = [s for s in shapes if _meets(s, pbox)]
                            if not near:
                                continue
                            cov = min(
                                polyline_covered_length([a, b], hz.inflated(near, w // 2, pbox)),
                                isqrt_round((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2),
                            )
                            total += cov
                            if cov > 0 and (worst is None or cov > worst[0]):
                                worst = (cov, ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2))
                        if total <= limit or worst is None:
                            continue
                        fpo = fp0 if fp0 is not None else static.footprints[0]
                        found.append(
                            Violation(
                                RULE_ID,
                                (fpo.key,),
                                (fpo.ref,),
                                f"{eid}|{net}|{other}|{lname}>{aname}",
                                total,
                                limit,
                                "mm",
                                worst[1],
                                cost=_cost(total, limit),
                                nets=(net, other),
                                extra={
                                    "entry": eid,
                                    "net": net,
                                    "other": other,
                                    "layer": lname,
                                    "under_layer": aname,
                                },
                                limit_ref=lim,
                            )
                        )
    return found, checked, len(entries)


def _meets(s: hz.Shape, box: tuple[int, int, int, int]) -> bool:
    b = hz.bbox_of([s])
    assert b is not None
    return not (b[2] < box[0] or b[0] > box[2] or b[3] < box[1] or b[1] > box[3])


class HizUnder:
    id = RULE_ID
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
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
        found, _, entries = _evaluate(static, placement, routing, intent, ctx)
        if entries == 0:
            ctx.not_applicable("no approved guards entry lists a guarded net")
        return found

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _Empty()

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Zero: a placement move does not move copper, so the cost stays at its start value."""
        return Delta()

    def apply(self, state: RuleState, move: Move) -> RuleState:
        return state

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the (guarded net, layer pair, other net) triples with copper of both near."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e.get('net')} on {e.get('layer')} runs {fmt_mm(v.measured)} mm over {e.get('other')} copper "
            f"on "
            f"{e.get('under_layer')} (limit {fmt_mm(v.limit or 0)} mm); clear that copper from under the "
            f"trace "
            f"or put the guard there."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": "clearance"})]


REGISTRY.register(HizUnder())
