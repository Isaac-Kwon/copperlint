"""GUARD-VIA: a guard on more than one copper layer is stitched between the layers and reaches the pins.

A guard ring on the top and the bottom of the board only holds the guarded node at one potential on both
sides when the two rings are tied together. Per ``guards`` entry that names a guard net, for every guarded
net the rule reports two checks:

* ``stitch``: the guard net has copper within ``reach_mm`` of the guarded copper on at least two copper layers
  and the guarded copper runs further than ``max_unstitched_mm`` of its length farther than half of
  ``stitch_pitch_mm`` (along the track) from every guard via within ``reach_mm`` of it. A net whose guard
  sits on one layer only has nothing to stitch (GUARD-RING judges the missing layer) and is not judged;
* ``pad_unguarded``: a pad of the guarded net on a part with four or more pads (an amplifier or other IC;
  passives are not judged) has no guard copper (a track, pour, via or a pad of the guard net, among them a
  guard pin of the part) within ``pad_reach_mm`` on any layer the pad is on.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import Capsule, CopperModel
from copperlint.copper.kernels import foot_on_segment, isqrt_round, polyline_covered_length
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

RULE_ID = "GUARD-VIA"
SECTION = "guards"
CHECKS = ("stitch", "pad_unguarded")
MIN_IC_PADS = 4
SEARCH_MM = 20.0

_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})
_SRC = (
    "place guard rings on both the top and the bottom of the PCB (TI LMC6035/6036 data sheet, section "
    "7.3.1.1, Printed Circuit Board Layout for High-Impedance Work); no document gives a stitching pitch"
)

PARAMS: Mapping[str, Param] = {
    "stitch_pitch_mm": Param(
        5.0,
        "mm",
        f"(heuristic) longest distance along the guarded copper between guard vias; {_SRC}",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_unstitched_mm": Param(
        2.0,
        "mm",
        "(heuristic) length of the guarded copper that may lie further than half the stitching pitch from "
        "every guard via before the net is reported",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "reach_mm": Param(
        5.0,
        "mm",
        "(heuristic) guard copper and guard vias this close to the guarded copper edge count as its guard; "
        "no document gives a distance",
        minimum=0.0,
        keys=_KEYS,
    ),
    "pad_reach_mm": Param(
        1.5,
        "mm",
        "(heuristic) a guarded pad of an IC has guard copper within this distance (about one package pitch "
        "and a track width); the data sheet asks the guard to surround the input pin and its neighbours",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _centrelines(model: CopperModel, net: str) -> list[tuple[tuple[int, int], tuple[int, int], int, int]]:
    """``(a, b, width, layer)`` of every straight piece of ``net`` (tracks and arc chords)."""
    out: list[tuple[tuple[int, int], tuple[int, int], int, int]] = []
    for ti in model.net_tracks(net):
        t = model.routing.tracks[ti]
        layer = model.layer_of(t.layer)
        if layer is not None and t.start != t.end:
            out.append((t.start, t.end, t.width, layer))
    for ai in model.net_arcs(net):
        a = model.routing.arcs[ai]
        layer = model.layer_of(a.layer)
        if layer is None:
            continue
        pts = model.arc_points(ai)
        out.extend((p, q, a.width, layer) for p, q in zip(pts, pts[1:], strict=False) if p != q)
    return sorted(out)


def _guard_layers(model: CopperModel, net: str, guard: str, reach: int) -> int:
    """How many copper layers carry guard copper (not a lone via) within ``reach`` of the net's copper, seen
    from above: a ring on the bottom of the board guards a trace that runs on the top."""
    mine: list[hz.Shape] = []
    for layer in range(len(model.layers)):
        mine.extend(hz.net_shapes(model, net, layer))
    box = hz.bbox_of(mine)
    if box is None:
        return 0
    n = 0
    for layer in range(len(model.layers)):
        theirs = [
            s
            for s in hz.net_shapes(model, guard, layer, hz.grow(box, reach))
            if not (isinstance(s, Capsule) and s.a == s.b)
        ]
        if theirs and hz.min_gap(mine, theirs, reach + 1) is not None:
            n += 1
    return n


def _unstitched(
    model: CopperModel, net: str, guard: str, reach: int, pitch: int
) -> tuple[int, int, tuple[int, int]] | None:
    """(uncovered nm, total nm, a point on the longest bare piece) of the net's tracks, or None."""
    pieces = _centrelines(model, net)
    if not pieces:
        return None
    vias = [model.routing.vias[i] for i in model.net_vias(guard)]
    uncovered = 0
    total = 0
    worst: tuple[int, tuple[int, int]] | None = None
    for a, b, w, layer in pieces:
        seg = isqrt_round((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2)
        discs: list[hz.Shape] = []
        for v in vias:
            if layer not in model.via_span(v):
                continue
            foot = foot_on_segment(v.at, a, b)
            d = isqrt_round((v.at[0] - foot[0]) ** 2 + (v.at[1] - foot[1]) ** 2)
            if d - w // 2 - v.size // 2 > reach:
                continue
            discs.append(Capsule(foot, foot, pitch))
        cov = min(polyline_covered_length([a, b], discs), seg) if discs else 0
        total += seg
        uncovered += seg - cov
        if worst is None or seg - cov > worst[0]:
            worst = (seg - cov, ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2))
    assert worst is not None
    return uncovered, total, worst[1]


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    found: list[Violation] = []
    checked = 0
    entries = [e for e in approved(intent, SECTION) if e.get("guard") is not None]
    for e in entries:
        eid = str(e.get("id", ""))
        guard = str(e["guard"])
        if guard not in static.net_index:
            ctx.unknown(f"{RULE_ID}:net_missing", f"guards entry {eid}: no net named {guard}")
            continue
        for net in (str(x) for x in as_list(e.get("guarded"))):
            if net not in static.net_index:
                ctx.unknown(f"{RULE_ID}:net_missing", f"guards entry {eid}: no net named {net}")
                continue
            keys: list[InstanceKey] = [group_key(f"{SECTION}/{eid}"), net_key(net)]
            pitch_lim = ctx.limit_for("stitch_pitch_mm", PARAMS, keys)
            max_lim = ctx.limit_for("max_unstitched_mm", PARAMS, keys)
            reach_lim = ctx.limit_for("reach_mm", PARAMS, keys)
            pad_lim = ctx.limit_for("pad_reach_mm", PARAMS, keys)
            pitch = mm_to_nm(float(pitch_lim.value))
            limit = mm_to_nm(float(max_lim.value))
            reach = mm_to_nm(float(reach_lim.value))
            pad_reach = mm_to_nm(float(pad_lim.value))
            net_pads = model.net_pads(net)
            row0 = net_pads[0].fp if net_pads else 0
            fp0 = static.footprints[row0] if static.footprints else None
            ids0 = (fp0.key,) if fp0 is not None else ()
            refs0 = (fp0.ref,) if fp0 is not None else ()
            # stitching between the layers the guard is on
            if _guard_layers(model, net, guard, reach) >= 2:
                res = _unstitched(model, net, guard, reach, pitch)
                if res is not None:
                    checked += 1
                    uncovered, total, at = res
                    if uncovered > limit:
                        found.append(
                            Violation(
                                RULE_ID,
                                ids0,
                                refs0,
                                f"{eid}|{net}|stitch",
                                uncovered,
                                limit,
                                "mm",
                                at,
                                cost=_cost(uncovered, limit),
                                nets=(net, guard),
                                extra={
                                    "entry": eid,
                                    "check": "stitch",
                                    "net": net,
                                    "guard": guard,
                                    "length_mm": total / 1e6,
                                    "pitch_mm": pitch / 1e6,
                                },
                                limit_ref=max_lim,
                            )
                        )
            # the guarded pins of ICs have guard copper beside them
            for ref in net_pads:
                fp = static.footprints[ref.fp]
                if len(fp.pads) < MIN_IC_PADS:
                    continue
                pc = model.pad(ref)
                best: int | None = None
                for layer in pc.layers:
                    box = hz.grow(pc.ring.bbox, mm_to_nm(SEARCH_MM))
                    theirs = hz.net_shapes(model, guard, layer, box)
                    if not theirs:
                        continue
                    hit = hz.min_gap([pc.ring], theirs, mm_to_nm(SEARCH_MM))
                    if hit is not None and (best is None or hit[0] < best):
                        best = hit[0]
                checked += 1
                measured = mm_to_nm(SEARCH_MM) if best is None else best
                if measured <= pad_reach:
                    continue
                number = fp.pads[ref.pad].number
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{eid}|{net}|pad|{fp.ref}.{number}",
                        measured,
                        pad_reach,
                        "mm",
                        pc.center,
                        cost=_cost(measured, pad_reach),
                        nets=(net, guard),
                        pins=(f"{fp.ref}.{number}",),
                        extra={
                            "entry": eid,
                            "check": "pad_unguarded",
                            "net": net,
                            "guard": guard,
                            "pin": f"{fp.ref}.{number}",
                            "nearest": "none within search" if best is None else "found",
                        },
                        limit_ref=pad_lim,
                    )
                )
    return found, checked, len(entries)


class GuardVia:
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
            ctx.not_applicable("no approved guards entry names a guard net")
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
        """Instances are the stitched (guarded net) pairs plus the guarded IC pads."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        if e.get("check") == "stitch":
            return (
                f"{e.get('net')}: {fmt_mm(v.measured)} mm of its copper is over half the stitching pitch "
                f"({fmt_mm(round(float(e.get('pitch_mm', 0)) * 1e6))} mm) from a {e.get('guard')} via "
                f"(limit {fmt_mm(v.limit or 0)} mm); stitch the guard layers together with vias."
            )
        return (
            f"pin {e.get('pin')} of {e.get('net')} has no {e.get('guard')} copper within "
            f"{fmt_mm(v.limit or 0)} mm (nearest {fmt_mm(v.measured)} mm); guard the input pin."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": "guard"})]


REGISTRY.register(GuardVia())
