"""HS-BEND: no sharp corners in routed copper.

A corner is a node where exactly two straight track segments of one net meet on one layer, outside any pad
of that net and not at a via. Arcs are not corners, and a node with an arc, a via, a pad or a third track on
it is a junction, not a corner. Segments shorter than ``min_segment_mm`` are merged into their neighbour
before the angle is measured, so a tiny jog neither hides nor fakes a corner.

The interior angle is 180 degrees for a straight run. Two kinds, one finding per corner:

* ``acute``: interior angle below 90 degrees on any signal net (an acid trap for etchant and a fab
  warning); switch off for non-scope nets with ``acute_all_nets`` = 0;
* ``right``: interior angle at or below ``max_angle_deg`` (90 by default) on a fast net, the same scope as
  STUB (high-speed and clock net classes, differential pairs, fast-signal names, and nets an approved
  ``net_signals`` record gives an edge of at most ``scope_max_rise_ps``).

The 90 degree test is exact integer math (the dot product of the two outward vectors is not negative).
Routed-only: placement moves do not move copper, so ``delta_cost`` is zero. Cost is the count of corners.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel
from copperlint.core.geometry import sincos_q30
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin._hs_scope import hs_scope
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._signal import SCOPE_MAX_RISE_PARAM
from copperlint.rules.registry import REGISTRY

RULE_ID = "HS-BEND"

PARAMS: Mapping[str, Param] = {
    "max_angle_deg": Param(
        90.0,
        "deg",
        "heuristic default: a right-angle corner on a fast net is the classic layout-guide ban (45 degree "
        "chamfers or arcs); candidate (unverified) source",
        minimum=0.0,
    ),
    "min_segment_mm": Param(
        0.02,
        "mm",
        "heuristic default: a segment this short is a jog from the router, not a bend; merged into its "
        "neighbour before measuring",
        minimum=0.0,
    ),
    "acute_all_nets": Param(
        1,
        "flag",
        "heuristic default: on; an angle below 90 degrees traps etchant and is a fabrication warning on "
        "every signal net, not only fast ones; candidate (unverified) source",
        minimum=0.0,
    ),
    "scope_max_rise_ps": SCOPE_MAX_RISE_PARAM,
}

Pt = tuple[int, int]
_RIGHT_MDEG = 90_000
_SCALE = 1 << 30


@dataclass(frozen=True, slots=True)
class _Corner:
    net: str
    layer: str
    at: Pt
    theta_mdeg: int
    acute: bool
    right: bool


def _within(dot: int, u2: int, w2: int, max_mdeg: int) -> bool:
    """Exact: interior angle <= ``max_mdeg`` (0..180 deg), for outward vectors with squared lengths."""
    c = sincos_q30(max_mdeg)[1]  # cos * 2**30, exact at multiples of 90 degrees
    if c == 0:
        return dot >= 0
    lhs = dot * dot * (_SCALE * _SCALE)
    rhs = c * c * u2 * w2
    if c > 0:
        return dot > 0 and lhs >= rhs
    return dot >= 0 or lhs <= rhs


def _theta_mdeg(ux: int, uy: int, wx: int, wy: int) -> int:
    dot = ux * wx + uy * wy
    cross = ux * wy - uy * wx
    return round(math.degrees(math.atan2(abs(cross), dot)) * 1000)


def _merge_short(pts: list[Pt], min_seg: int) -> list[Pt]:
    """Drop vertices next to segments shorter than ``min_seg``; the two ends of the chain stay."""
    pts = list(pts)
    limit = min_seg * min_seg
    while len(pts) > 2:
        for k in range(len(pts) - 1):
            (ax, ay), (bx, by) = pts[k], pts[k + 1]
            if (bx - ax) ** 2 + (by - ay) ** 2 < limit:
                del pts[k if k > 0 else k + 1]
                break
        else:
            break
    return pts


def _chains(model: CopperModel, net: str, junction: set[tuple[int, Pt]]) -> list[tuple[str, list[Pt]]]:
    """Maximal polylines of straight tracks of ``net`` through plain two-track nodes, with the layer name."""
    tracks = model.routing.tracks
    ends: dict[tuple[int, Pt], list[int]] = {}
    for i in model.net_tracks(net):
        t = tracks[i]
        layer = model.layer_of(t.layer)
        if layer is None or t.start == t.end:
            continue
        ends.setdefault((layer, t.start), []).append(i)
        ends.setdefault((layer, t.end), []).append(i)
    seen: set[int] = set()
    out: list[tuple[str, list[Pt]]] = []

    def other(node: tuple[int, Pt], i: int) -> int | None:
        if node in junction or len(ends[node]) != 2:
            return None
        j = ends[node][0] if ends[node][1] == i else ends[node][1]
        return None if j in seen else j

    for i in sorted(model.net_tracks(net)):
        t = tracks[i]
        layer = model.layer_of(t.layer)
        if layer is None or t.start == t.end or i in seen:
            continue
        seen.add(i)
        pts = [t.start, t.end]
        for forward in (True, False):
            cur = i
            while True:
                tip = pts[-1] if forward else pts[0]
                nxt = other((layer, tip), cur)
                if nxt is None:
                    break
                seen.add(nxt)
                n = tracks[nxt]
                far = n.end if n.start == tip else n.start
                if forward:
                    pts.append(far)
                else:
                    pts.insert(0, far)
                cur = nxt
        out.append((t.layer, pts))
    return out


def _junctions(model: CopperModel, net: str) -> set[tuple[int, Pt]]:
    """(layer, point) nodes that are not plain track corners: arc ends, vias and pads of the net."""
    nodes: set[tuple[int, Pt]] = set()
    for i in model.net_arcs(net):
        a = model.routing.arcs[i]
        layer = model.layer_of(a.layer)
        if layer is not None:
            nodes.update({(layer, a.start), (layer, a.end)})
    tracks = model.routing.tracks
    vias = [model.routing.vias[i] for i in model.net_vias(net)]
    pads = [model.pad(r) for r in model.net_pads(net)]
    for i in model.net_tracks(net):
        t = tracks[i]
        layer = model.layer_of(t.layer)
        if layer is None:
            continue
        for p in (t.start, t.end):
            if any((p[0] - v.at[0]) ** 2 + (p[1] - v.at[1]) ** 2 <= (v.size // 2) ** 2 for v in vias) or any(
                layer in c.layers and c.ring.contains(p) >= 0 for c in pads
            ):
                nodes.add((layer, p))
    return nodes


def _corners(
    model: CopperModel, net: str, min_seg: int, max_mdeg: int, acute_net: bool, right_net: bool
) -> list[_Corner]:
    found: list[_Corner] = []
    for lname, raw in _chains(model, net, _junctions(model, net)):
        pts = _merge_short(raw, min_seg)
        for k in range(1, len(pts) - 1):
            v = pts[k]
            ux, uy = pts[k - 1][0] - v[0], pts[k - 1][1] - v[1]
            wx, wy = pts[k + 1][0] - v[0], pts[k + 1][1] - v[1]
            u2, w2 = ux * ux + uy * uy, wx * wx + wy * wy
            if u2 == 0 or w2 == 0:
                continue
            dot = ux * wx + uy * wy
            acute = acute_net and dot > 0
            right = right_net and not acute and _within(dot, u2, w2, max_mdeg)
            if acute or right:
                found.append(_Corner(net, lname, v, _theta_mdeg(ux, uy, wx, wy), acute, right))
    return found


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[_Corner], list[str], int]:
    model = ctx.copper if isinstance(ctx.copper, CopperModel) else CopperModel(static, placement, routing)
    scope = hs_scope(static, intent, ctx, float(ctx.param("scope_max_rise_ps", PARAMS)))
    kinds = {str(n.get("name")): str(n.get("kind")) for n in as_list(ctx.facts.get("nets"))}
    min_seg = mm_to_nm(float(ctx.param("min_segment_mm", PARAMS)))
    max_mdeg = round(float(ctx.param("max_angle_deg", PARAMS)) * 1000)
    acute_all = int(ctx.param("acute_all_nets", PARAMS)) != 0
    in_scope = set(scope)
    corners: list[_Corner] = []
    checked: list[str] = []
    for net in sorted({t.net for t in routing.tracks if t.net}):
        if kinds.get(net, "signal") != "signal":
            continue
        fast = net in in_scope
        if not fast and not acute_all:
            continue
        checked.append(net)
        corners.extend(_corners(model, net, min_seg, max_mdeg, acute_all, fast))
    corners.sort(key=lambda c: (c.net, c.layer, c.at))
    return corners, checked, len(scope)


class HsBend(RoutingOnly):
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
        corners, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        if not checked:
            ctx.not_applicable("no routed signal nets in scope")
        out: list[Violation] = []
        for c in corners:
            kind = "acute" if c.acute else "right"
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"{c.net}|{kind}|{c.layer}|{c.at[0]},{c.at[1]}",
                    c.theta_mdeg,
                    _RIGHT_MDEG if c.acute else round(float(ctx.param("max_angle_deg", PARAMS)) * 1000),
                    "deg",
                    c.at,
                    cost=1.0,
                    nets=(c.net,),
                    extra={"kind": kind, "net": c.net, "layer": c.layer},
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
        """Instances are the routed signal nets judged; a net fired when it has a corner finding."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return len(checked), len({v.nets[0] for v in violations})

    def hint(self, v: Violation) -> str:
        e = v.extra
        deg = v.measured / 1000
        why = (
            "acute angle (etchant trap)"
            if e.get("kind") == "acute"
            else "sharp corner on a fast net (impedance bump, extra emission)"
        )
        return (
            f"{e.get('net')} has a {deg:.1f} degree corner on {e.get('layer')}: {why}; "
            "replace it with two 45 degree bends or an arc."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        net = str(v.extra.get("net", ""))
        return [
            FixAction("reroute_hint", {"net": net, "change": "chamfer_45"}),
            FixAction("reroute_hint", {"net": net, "change": "arc"}),
        ]


REGISTRY.register(HsBend())
