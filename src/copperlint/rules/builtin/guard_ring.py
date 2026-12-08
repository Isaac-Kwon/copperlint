"""GUARD-RING: the copper of a guarded high-impedance net has guard copper along both its flanks.

For every net a ``guards`` entry lists as ``guarded`` and that has a guard net, the rule walks both flanks
of each track the net has on a copper layer, a line ``guard_gap_mm`` outside the track edge, and measures how
much of that line is not covered by copper of the guard net (tracks widened by ``guard_tol_mm`` on each
side, vias, pads and pour pieces). A flank end that starts inside a pad of the net is trimmed by
``entry_mm`` (the pad entry, where a ring cannot close). The uncovered length per net and layer is compared
with ``max_gap_mm``; a layer the net has tracks on and the guard has no copper near is the whole flank.

``style`` (entry field or parameter) says what counts as a guard. ``hug`` (the default) is the ring above:
guard copper right beside the flank. ``reach``: guard-net copper on that side of the track and on the
same layer
within ``reach_mm`` of the guarded copper edge counts (a box guard or a pour a little further out; a pour
that surrounds the track counts on both sides). ``fence``: only guard-net vias on that side within
``reach_mm`` count, each covering ``fence_pitch_mm`` of the flank (an edge to edge spacing of the vias at most
that long closes the fence).

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import Capsule, CopperModel, Ring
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

RULE_ID = "GUARD-RING"
SECTION = "guards"

_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})
_SRC = (
    "place guard rings on both the top and the bottom of the PCB; a guard held within 5 mV of the inputs "
    "leaves 0.05 pA of leakage through 1e11 ohm (TI LMC6035/6036 data sheet, section 7.3.1.1, Printed "
    "Circuit Board Layout for High-Impedance Work)"
)

PARAMS: Mapping[str, Param] = {
    "style": Param(
        "hug",
        "text",
        "what counts as a guard: hug (copper beside the flank, the ring of the data sheet), reach (guard "
        "copper within reach_mm, a box or pour guard) or fence (guard vias within reach_mm at most "
        "fence_pitch_mm apart); a declaration, not a number",
        choices=("hug", "reach", "fence"),
        keys=_KEYS,
    ),
    "reach_mm": Param(
        5.0,
        "mm",
        "(heuristic) style reach / fence: guard copper or vias this close to the guarded copper edge count "
        "as guarding it; no document gives a distance",
        minimum=0.0,
        keys=_KEYS,
    ),
    "fence_pitch_mm": Param(
        2.0,
        "mm",
        "(heuristic) style fence: longest edge to edge spacing of guard vias along the guarded copper that "
        "still closes the fence; no document gives a distance",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "guard_gap_mm": Param(
        0.4,
        "mm",
        f"(heuristic) distance of the checked line from the guarded copper edge; {_SRC}; no document gives a "
        "distance",
        minimum=0.0,
        keys=_KEYS,
    ),
    "guard_tol_mm": Param(
        0.1,
        "mm",
        "(heuristic) guard tracks count as covering the line when within this distance of it",
        minimum=0.0,
    ),
    "entry_mm": Param(
        1.0,
        "mm",
        "(heuristic) length of a flank at a pad entry that is not judged (the ring cannot close there)",
        minimum=0.0,
    ),
    "max_gap_mm": Param(
        0.5,
        "mm",
        "(heuristic) uncovered flank length of a net on one layer that still counts as a closed ring; "
        f"{_SRC}",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _flanks(
    model: CopperModel, net: str, layer: int, offset_extra: int, entry: int, pad_rings: list[Ring]
) -> list[tuple[list[tuple[int, int]], int, int]]:
    """``(line, side, track index)`` per flank: ``side`` is +1 left of the track direction, -1 right."""
    out: list[tuple[list[tuple[int, int]], int, int]] = []
    for ti in model.net_tracks(net):
        t = model.routing.tracks[ti]
        if model.layer_of(t.layer) != layer:
            continue
        dx, dy = t.end[0] - t.start[0], t.end[1] - t.start[1]
        length = isqrt_round(dx * dx + dy * dy)
        if length == 0:
            continue
        o = t.width // 2 + offset_extra
        nx, ny = -dy * o // length, dx * o // length
        for sign in (1, -1):
            a = (t.start[0] + sign * nx, t.start[1] + sign * ny)
            b = (t.end[0] + sign * nx, t.end[1] + sign * ny)
            # trim a pad entry: an end of the track inside a pad of the net
            for end, other, which in ((t.start, t.end, 0), (t.end, t.start, 1)):
                if entry > 0 and any(r.contains(end) >= 0 for r in pad_rings):
                    f = min(entry, length) / length
                    cut = (round(end[0] + (other[0] - end[0]) * f), round(end[1] + (other[1] - end[1]) * f))
                    sx, sy = sign * nx, sign * ny
                    if which == 0:
                        a = (cut[0] + sx, cut[1] + sy)
                    else:
                        b = (cut[0] + sx, cut[1] + sy)
            if a != b:
                out.append(([a, b], sign, ti))
    return out


def _side(a: tuple[int, int], b: tuple[int, int], p: tuple[int, int]) -> int:
    """+1 when ``p`` is left of the direction a to b, -1 right, 0 on the line."""
    c = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
    return (c > 0) - (c < 0)


def _reach_cover(
    model: CopperModel,
    guard: str,
    layer: int,
    track: tuple[tuple[int, int], tuple[int, int], int],
    side: int,
    style: str,
    reach: int,
    infl: int,
    pitch: int,
    tol: int,
    line: list[tuple[int, int]],
) -> list[hz.Shape]:
    """Guard shapes that cover the flank ``line`` of ``track`` on ``side`` under ``style`` reach or fence."""
    a, b, width = track
    box = hz.grow(
        (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])), reach + width + pitch + tol
    )
    out: list[hz.Shape] = []
    if style == "fence":
        for vi in model.net_vias(guard):
            v = model.routing.vias[vi]
            if layer not in model.via_span(v) or not (
                box[0] <= v.at[0] <= box[2] and box[1] <= v.at[1] <= box[3]
            ):
                continue
            if _side(a, b, v.at) != side:
                continue
            foot = foot_on_segment(v.at, line[0], line[1])
            out.append(Capsule(foot, foot, v.size + pitch))
        return out
    for s in hz.net_shapes(model, guard, layer, box):
        if isinstance(s, Capsule):
            mid = ((s.a[0] + s.b[0]) // 2, (s.a[1] + s.b[1]) // 2)
            if _side(a, b, mid) not in (side, 0):
                continue
        out.extend(hz.inflated([s], infl + tol, box))  # a pour piece covers both sides
    return out


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    tol = mm_to_nm(float(ctx.param("guard_tol_mm", PARAMS)))
    entry_nm = mm_to_nm(float(ctx.param("entry_mm", PARAMS)))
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
            gap_lim = ctx.limit_for("guard_gap_mm", PARAMS, keys)
            max_lim = ctx.limit_for("max_gap_mm", PARAMS, keys)
            style = str(ctx.limit_for("style", PARAMS, keys).value)
            reach = mm_to_nm(float(ctx.limit_for("reach_mm", PARAMS, keys).value))
            pitch = mm_to_nm(float(ctx.limit_for("fence_pitch_mm", PARAMS, keys).value))
            offset = mm_to_nm(float(gap_lim.value))
            limit = mm_to_nm(float(max_lim.value))
            for layer, lname in enumerate(model.layers):
                if not hz.has_track_copper(model, net, layer):
                    continue
                pad_rings = [model.pad(r).ring for r in model.net_pads(net) if layer in model.pad(r).layers]
                flanks = _flanks(model, net, layer, offset, entry_nm, pad_rings)
                if not flanks:
                    continue
                checked += 1
                shapes: list[hz.Shape] = []
                if style == "hug":
                    for s in hz.net_shapes(model, guard, layer):
                        shapes.append(Capsule(s.a, s.b, s.width + 2 * tol) if isinstance(s, Capsule) else s)
                total = 0
                covered = 0
                worst: tuple[int, tuple[int, int]] | None = None
                for line, side, ti in flanks:
                    (ax, ay), (bx, by) = line
                    seg = isqrt_round((bx - ax) ** 2 + (by - ay) ** 2)
                    cover = shapes
                    if style != "hug":
                        t = model.routing.tracks[ti]
                        cover = _reach_cover(
                            model, guard, layer, (t.start, t.end, t.width), side, style,
                            reach, max(reach - offset, 0), pitch, tol, line,
                        )  # fmt: skip
                    cov = polyline_covered_length(line, cover)
                    total += seg
                    covered += min(cov, seg)
                    miss = seg - min(cov, seg)
                    if worst is None or miss > worst[0]:
                        worst = (miss, ((ax + bx) // 2, (ay + by) // 2))
                uncovered = total - covered
                if uncovered <= limit:
                    continue
                row = model.net_pads(net)[0].fp if model.net_pads(net) else 0
                fp = static.footprints[row]
                assert worst is not None
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{eid}|{net}|{lname}",
                        uncovered,
                        limit,
                        "mm",
                        worst[1],
                        cost=_cost(uncovered, limit),
                        nets=(net, guard),
                        extra={
                            "entry": eid,
                            "net": net,
                            "guard": guard,
                            "layer": lname,
                            "flank_mm": total / 1e6,
                            **({} if style == "hug" else {"style": style}),
                        },
                        limit_ref=max_lim,
                    )
                )
    return found, checked, len(entries)


class GuardRing:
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
        """Instances are the (guarded net, layer) pairs the net has tracks on."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e.get('net')} on {e.get('layer')}: {fmt_mm(v.measured)} mm of its flanks have no "
            f"{e.get('guard')} "
            f"copper beside them (limit {fmt_mm(v.limit or 0)} mm); close the guard ring."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": "guard"})]


REGISTRY.register(GuardRing())
