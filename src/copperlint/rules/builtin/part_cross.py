"""PART-CROSS: routed copper crosses the outline of an analog or digital partition only in a crossing window.

Input: the approved ``partitions`` of kind ``analog`` or ``digital`` with the region PART-AD judges them by
(``region_mm``, else the hulls of the members' courtyard clusters; one definition, read through PART-AD), and
the routed tracks and arcs. Without such a partition, or without copper, the rule is not applicable.

A *crossing* is a point where a net's track or arc centreline passes from inside the region to outside it
(every layer projected, as PART-AD measures). Copper that only touches the outline, or runs along it and
returns to the same side, does not cross. A stretch along the outline that joins an inside and an outside run
is one crossing. Pads and pours are not followed. Lengths and points are exact integers (nm).

*Windows* are where a crossing is allowed: the courtyard of each ``boundary_components`` part grown by
GND-POLICY's ``bridge_margin_mm`` (the same windows GND-POLICY gives the ground planes), and, on a partition
whose ``ground_policy`` is not ``split_at_boundary``, also the bridge parts of an approved ``ground_domains``
entry that has a domain of the partition's kind. On a ``split_at_boundary`` partition the ground pour opens
only at the boundary parts, so a bridge part there opens no window. A crossing is in a window when a point of
it lies in one.

Judged nets, per partition, among PART-AD's routable nets (signal, power and ground nets that are not plane
nets), fully routed only (a partly routed net is not judged):

* nets with a pin on a member or a boundary part of the partition and a pin elsewhere (the nets that must
  cross), supply and ground lines included: every crossing goes through a window;
* on an analog partition, signal nets from parts outside every partition (no pin on any partition's member)
  that the intent does not mark analog: they may not enter the analog region at all.

PART-AD's foreign nets are left out (PART-AD reports their length inside the region), so no defect is
reported twice. A net whose pins are all on the partition's members and boundary parts is not judged either.
Where two partitions share an outline, a crossing there is judged by each with its own windows. Three checks,
one finding per (partition, net, check):

* ``outside``: crossings outside every window; any is a finding, cost = the count;
* ``window``: crossings in the windows above ``max_crossings``; cost = count - limit;
* ``unzoned``: every crossing of a net from parts outside every partition; cost = the count.

``max_crossings`` (2, heuristic: in and out once) can be set per net and per partition (key ``group``
``partitions/<id>``); the strictest value that applies wins. The points of a finding are listed in its hint.
PART-AD's and GND-POLICY's parameters are read with their own values from the intent (board level and per
instance); a ruleset override of theirs does not reach this rule. Routed-only: placement moves do not move
copper.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final, Literal, cast

from copperlint.copper.kernels import Ring
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import div_round, nm_to_mm
from copperlint.rules.base import FixAction, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import gnd_policy as gp
from copperlint.rules.builtin import part_ad as pa
from copperlint.rules.builtin._mixed import net_domains, quiet, read_ground_domains
from copperlint.rules.builtin._prox import facts_nets
from copperlint.rules.builtin._routed import copper_of
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import group_key, net_key, resolve_params, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "PART-CROSS"
SHOWN_POINTS: Final = 8
"""Crossing points named in a hint; the rest are counted."""

Check = Literal["outside", "window", "unzoned"]
Pt = tuple[int, int]

PARAMS: Mapping[str, Param] = {
    "max_crossings": Param(
        2,
        "count",
        "(heuristic) crossings in the windows one net may make per partition: in and out once; more "
        "crossings mean more return-current loops across the boundary",
        minimum=0.0,
        keys=frozenset({"net", "group"}),
        stricter="lower",
    ),
}

_IN, _OUT = 1, 2


# --------------------------------------------------------------------------- crossing points


def _point(a: Pt, b: Pt, t: Fraction) -> tuple[Fraction, Fraction]:
    return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))


def _state(rings: Sequence[Ring], x: Fraction, y: Fraction) -> int:
    """1 strictly inside the union of the rings, 0 on its outline, -1 outside."""
    den = x.denominator * y.denominator
    px, py = x.numerator * y.denominator, y.numerator * x.denominator
    on = False
    for ring in rings:
        c = ring.contains_scaled(px, py, den)
        if c > 0:
            return 1
        on = on or c == 0
    return 0 if on else -1


def _breaks(a: Pt, b: Pt, rings: Sequence[Ring]) -> list[Fraction]:
    """Parameters in [0, 1] where segment ``a b`` meets an outline edge (ends included), ascending."""
    xlo, xhi = min(a[0], b[0]), max(a[0], b[0])
    ylo, yhi = min(a[1], b[1]), max(a[1], b[1])
    rx, ry = b[0] - a[0], b[1] - a[1]
    rr = rx * rx + ry * ry
    ts: set[Fraction] = {Fraction(0), Fraction(1)}
    if rr == 0:
        return [Fraction(0)]
    for ring in rings:
        if not ring.box_hits(xlo, ylo, xhi, yhi):
            continue
        for cx, cy, dx, dy in ring.edges_in_box(xlo, ylo, xhi, yhi):
            sx, sy = dx - cx, dy - cy
            den = rx * sy - ry * sx
            qx, qy = cx - a[0], cy - a[1]
            if den != 0:
                t = Fraction(qx * sy - qy * sx, den)
                u = Fraction(qx * ry - qy * rx, den)
                if 0 <= t <= 1 and 0 <= u <= 1:
                    ts.add(t)
            elif qx * ry - qy * rx == 0:
                for ex, ey in ((cx, cy), (dx, dy)):
                    t = Fraction((ex - a[0]) * rx + (ey - a[1]) * ry, rr)
                    if 0 <= t <= 1:
                        ts.add(t)
    return sorted(ts)


def crossings(segs: Sequence[pa.Seg], rings: Sequence[Ring]) -> list[tuple[Pt, ...]]:
    """The crossings of the copper ``segs`` with the outline of the union of ``rings``, in point order.

    Each crossing is given by its points on the outline (one, or the ends of a stretch along it), rounded
    half to even to nm and sorted; the list is sorted by the first point. The segments are cut where they
    meet an outline edge; a piece is inside, outside or on the outline by its midpoint. Points joined by
    pieces on the outline form one place; a place touched by an inside and an outside piece is a crossing.
    """
    if not rings or not segs:
        return []
    x0 = min(r.bbox[0] for r in rings)
    y0 = min(r.bbox[1] for r in rings)
    x1 = max(r.bbox[2] for r in rings)
    y1 = max(r.bbox[3] for r in rings)
    index: dict[tuple[Fraction, Fraction], int] = {}
    keys: list[tuple[Fraction, Fraction]] = []
    marks: list[int] = []
    parent: list[int] = []

    def node(p: tuple[Fraction, Fraction]) -> int:
        k = index.get(p)
        if k is None:
            k = index[p] = len(keys)
            keys.append(p)
            marks.append(0)
            parent.append(k)
        return k

    def find(k: int) -> int:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for s in sorted(set(s[:4] for s in segs)):
        a, b = (s[0], s[1]), (s[2], s[3])
        if max(a[0], b[0]) < x0 or min(a[0], b[0]) > x1 or max(a[1], b[1]) < y0 or min(a[1], b[1]) > y1:
            continue  # no point of it is on the outline
        ts = _breaks(a, b, rings)
        prev = node(_point(a, b, ts[0]))
        for t0, t1 in zip(ts, ts[1:], strict=False):
            mx, my = _point(a, b, (t0 + t1) / 2)
            nxt = node(_point(a, b, t1))
            st = _state(rings, mx, my)
            if st == 0:
                ra, rb = find(prev), find(nxt)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
            else:
                bit = _IN if st > 0 else _OUT
                marks[prev] |= bit
                marks[nxt] |= bit
            prev = nxt
    groups: dict[int, list[int]] = {}
    for k in range(len(keys)):
        groups.setdefault(find(k), []).append(k)
    out: list[tuple[Pt, ...]] = []
    for members in groups.values():
        m = 0
        for k in members:
            m |= marks[k]
        if m != _IN | _OUT:
            continue
        pts = sorted(
            {
                (div_round(x.numerator, x.denominator), div_round(y.numerator, y.denominator))
                for x, y in (keys[k] for k in members)
            }
        )
        out.append(tuple(pts))
    return sorted(out)


# --------------------------------------------------------------------------- partitions and nets


def _sibling(ctx: RuleContext, rule_id: str, intent: Mapping[str, Any]) -> RuleContext:
    """A context of ``rule_id`` that reads that rule's own parameters from the intent and the run's
    per-instance values; its unknowns are that rule's and are dropped here."""
    rule = REGISTRY.get(rule_id)
    params, _ = resolve_params(rule, intent, {})
    return RuleContext(
        rule_id,
        0.0,
        ctx.fab,
        facts=ctx.facts,
        params={n: p.value for n, p in params.items()},
        copper=ctx.copper,
        overrides=ctx.overrides,
    )


def _policies(intent: Mapping[str, Any]) -> dict[str, str]:
    raw: Any = intent.get("partitions")
    out: dict[str, str] = {}
    if isinstance(raw, list):
        for e in cast("list[object]", raw):
            if isinstance(e, Mapping):
                m = cast("Mapping[str, Any]", e)
                out.setdefault(str(m.get("id")), str(m.get("ground_policy")))
    return out


@dataclass(frozen=True, slots=True)
class _Pair:
    """One judged (partition, net): its crossings, each with whether a point of it is in a window."""

    pid: str
    kind: str
    net: str
    check: Literal["window", "unzoned"]
    crossings: tuple[tuple[tuple[Pt, ...], bool], ...]
    windows: tuple[str, ...]
    """References of the parts that open the partition's windows, sorted."""


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> tuple[list[_Pair], bool]:
    """Every judged pair, and whether any approved analog / digital partition exists."""
    q = quiet(ctx)
    lay = pa.zone_layout(static, placement, intent, _sibling(ctx, "PART-AD", intent))
    if not lay.specs:
        return [], False
    margin = gp.bridge_margin(static, intent, _sibling(ctx, "GND-POLICY", intent))
    rel = pa.relations_of(lay)
    policies = _policies(intent)
    domains = read_ground_domains(static, intent, q, RULE_ID)
    kinds = facts_nets(ctx.facts)
    analog = net_domains(static, intent, q).analog
    members_all = frozenset(r for sp in lay.specs for r in sp.members)
    copper = pa.copper_segments(routing)
    model = copper_of(ctx, static, placement, routing)
    fps = static.footprints
    pairs: list[_Pair] = []
    for sp, region in zip(lay.specs, lay.regions, strict=True):
        if region is None:
            ctx.unknown("PART-CROSS:no_region", f"partition {sp.pid} has no region; crossings not judged")
            continue
        rows = set(sp.boundary)
        if policies.get(sp.pid) != "split_at_boundary":
            for gd in domains:
                if any(role == sp.kind for _, role in gd.roles):
                    rows.update(gd.bridge_rows)
        order = sorted(rows)
        wins = gp.window_rings(gp.courtyard_windows(fps, lay.pose, order), margin)
        names = tuple(sorted(fps[r].ref for r in order))
        for net, r in rel[sp.pid].items():
            if r == "crossing":
                check: Literal["window", "unzoned"] = "window"
            elif (
                r == "none"
                and sp.kind == "analog"
                and kinds.get(net, "signal") == "signal"
                and net not in analog
                and not any(row in members_all for row in lay.net_rows[net])
            ):
                check = "unzoned"
            else:
                continue
            segs = copper.get(net)
            if not segs or not model.net(net).is_fully_routed():
                continue
            found = tuple(
                (pts, any(gp.in_windows(wins, margin, p) for p in pts))
                for pts in crossings(segs, region.rings)
            )
            pairs.append(_Pair(sp.pid, sp.kind, net, check, found, names))
    return pairs, True


# --------------------------------------------------------------------------- rule


class PartCross(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P1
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
        if not (routing.tracks or routing.arcs):
            ctx.not_applicable("unrouted board: no tracks")
            return []
        pairs, any_partition = _evaluate(static, placement, routing, intent, ctx)
        if not any_partition:
            ctx.not_applicable("no approved analog or digital partition in the intent")
            return []
        ctx = with_overrides(ctx, static, intent, PARAMS)
        origin = static.origin
        out: list[Violation] = []
        for p in pairs:
            if p.check == "unzoned":
                if p.crossings:
                    out.append(self._finding(p, "unzoned", [c for c, _ in p.crossings], 0, None, origin))
                continue
            outside = [c for c, w in p.crossings if not w]
            inside = [c for c, w in p.crossings if w]
            if outside:
                out.append(self._finding(p, "outside", outside, 0, None, origin))
            ref = ctx.limit_for("max_crossings", PARAMS, (net_key(p.net), group_key(f"partitions/{p.pid}")))
            limit = int(float(ref.value))
            if len(inside) > limit:
                out.append(self._finding(p, "window", inside, limit, ref, origin))
        out.sort(key=lambda v: v.discriminator)
        return out

    def _finding(
        self,
        p: _Pair,
        check: Check,
        found: Sequence[tuple[Pt, ...]],
        limit: int,
        ref: Limit | None,
        origin: Pt,
    ) -> Violation:
        points = [[c[0][0] + origin[0], c[0][1] + origin[1]] for c in found]
        return Violation(
            RULE_ID,
            (),
            (),
            f"{p.pid}|{p.net}|{check}",
            len(found),
            limit,
            "count",
            found[0][0],
            cost=float(len(found) - limit),
            nets=(p.net,),
            limit_ref=ref,
            extra={
                "partition": p.pid,
                "kind": p.kind,
                "net": p.net,
                "check": check,
                "points": points,
                "windows": list(p.windows),
            },
        )

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances: the judged (partition, net) pairs; fired: those with a finding."""
        if not (routing.tracks or routing.arcs):
            return 0, 0
        pairs, _ = _evaluate(static, placement, routing, intent, quiet(ctx))
        fired = {(str(v.extra["partition"]), str(v.extra["net"])) for v in violations}
        return len(pairs), len(fired)

    # -- text ---------------------------------------------------------------------------------

    def hint(self, v: Violation) -> str:
        e = v.extra
        pts = cast("list[list[int]]", list(e["points"]))
        shown = ", ".join(f"({nm_to_mm(x):.2f}, {nm_to_mm(y):.2f})" for x, y in pts[:SHOWN_POINTS])
        more = f" and {len(pts) - SHOWN_POINTS} more" if len(pts) > SHOWN_POINTS else ""
        where = f"at {shown}{more}"
        part, net = e["partition"], e["net"]
        wins = list(e["windows"])
        if e["check"] == "outside":
            fix = (
                f"route it through a window at {', '.join(wins)}"
                if wins
                else "the partition has no window: list the converter or the part the line must pass as a "
                "boundary component"
            )
            return (
                f"Net {net} crosses the outline of partition {part} {v.measured} time(s) outside the "
                f"crossing windows, {where}; {fix}."
            )
        if e["check"] == "window":
            return (
                f"Net {net} crosses the outline of partition {part} {v.measured} times in its windows (limit "
                f"{v.limit}), {where}; route it so that it crosses fewer times."
            )
        return (
            f"Net {net} comes from parts outside every partition, but its copper enters the {e['kind']} "
            f"partition {part}, crossing the outline {v.measured} time(s) {where}; route it around the "
            "region, or assign its parts to a partition."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        change = "avoid_region" if v.extra.get("check") == "unzoned" else "cross_in_window"
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": change})]


REGISTRY.register(PartCross())
