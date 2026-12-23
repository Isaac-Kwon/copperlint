"""PART-CROSS: routed copper crosses the outline of an analog or digital partition only in a crossing window.

Input: the approved ``partitions`` of kind ``analog`` or ``digital`` and the routed tracks and arcs. Without
such a partition, or without copper, the rule is not applicable. A partition's *region* is the one PART-AD
judges it by (``region_mm``, else the hulls of the members' courtyard clusters; read through PART-AD), except
on a partition whose ``ground_policy`` is ``split_at_boundary``: there it is the outline the ground pour
splits along (``region_mm``, else the convex hull of the members' courtyards; read through GND-POLICY).

A *crossing* is a place where a net's track or arc centreline passes from inside the region to outside it
(every layer projected, as PART-AD measures). Copper that only touches the outline, or runs along it and
returns to the same side, does not cross. A stretch along the outline that joins an inside and an outside run
is one crossing. A run of copper on one side that touches the outline at both ends and is shorter than
``min_excursion_mm`` (0.5 mm, heuristic) is treated as lying on the outline: a track that clips a corner of
the region or wanders a few micrometres across a drawn edge makes no crossing. A short stub that ends on one
side (a pad just across the outline) still crosses. Pads and pours are not followed, and two unconnected
pieces of one net that meet the outline at the same point (on different layers) count as one place. Lengths
and points are exact integers (nm).

*Windows* are where a crossing is allowed: the courtyard of each ``boundary_components`` part grown by
GND-POLICY's ``bridge_margin_mm`` (the same windows GND-POLICY gives the ground planes), and, on a partition
whose ``ground_policy`` is ``solid_partitioned``, also the bridge parts of an approved ``ground_domains``
entry that has a domain of the partition's kind. On a ``split_at_boundary`` partition the ground pour opens
only at the boundary parts, so a bridge part there opens no window; nor does it on a partition with no ground
policy. A crossing is in a window when a point where its outside copper meets the outline lies in one. The
policy is read from the approved entries only.

Judged nets, per partition, among PART-AD's routable nets (signal, power and ground nets that are not plane
nets) that have copper; a partly routed net is judged by the copper it has:

* nets with a pin on a member or a boundary part of the partition and a pin elsewhere (the nets that must
  cross), supply and ground lines included: every crossing goes through a window;
* nets whose pins are all on the partition's members and boundary parts, where the outline is drawn
  (``region_mm``) or the ground is split along it: copper that leaves and returns crosses through a window
  too. On an outline derived from clusters of parts they are not judged (the copper hops between the
  clusters);
* on an analog partition, signal nets from parts outside every partition (no pin on any partition's member)
  that the intent does not mark analog: they may not enter the analog region at all. A net counts as analog
  when any claim names it: a class, a converter pin, a guard, a sensor chain, a symmetric pair, an analog
  ground domain, or a claim that another claim contests (also claimed digital). Supply nets of such parts
  are not judged;
* on a ``split_at_boundary`` partition without ``region_mm``, PART-AD's foreign nets (no pin on the
  partition's members or boundary parts): they may not enter the split outline at all (since version 4).

Elsewhere PART-AD's foreign nets are left out: there the outline is the region PART-AD measures them in and
it reports their length inside, so no defect is reported twice. On a ``split_at_boundary`` partition without
``region_mm`` the two differ. The pour splits along one hull around all members, PART-AD measures only inside
the hull of each cluster of members, and copper that passes between two clusters is inside the first and
outside the second, so PART-AD does not see it. Every crossing of the split outline by a foreign net is
therefore a finding here, and no window excuses it. PART-AD still reports the length such a net runs inside a
cluster's hull; that is a second finding for a net that does both, and it measures another thing. When the
members form one cluster whose hull is the split outline, the two regions are the same and the foreign nets
stay PART-AD's alone.

A foreign net with a pad strictly inside the split outline (its part is placed between the clusters) has to
cross the outline to leave, however it is routed. Its ``foreign`` finding names the parts with such a pad, and
its fix is to move them out of the outline (or to make them parts of the partition), not to reroute the net;
a locked part is named as locked and gets no move. Not reported by this rule or by PART-AD (a limit): copper
of a foreign net that lies wholly inside the split outline and outside every cluster's hull, which crosses
nothing, and a part of the other kind placed there, which PART-AD's intruder check does not see.

Only a partition's own members and boundary parts make a net local to it, so a digital net that ends at a
boundary part of the digital partition alone is foreign to the analog one. Where two partitions share an
outline (they meet within 0.01 mm), a crossing there is one crossing of a net both judge: it is in a window
when it is in a window of either, and it is reported once under both ids (``ANA+DIG``). When one of the two
judges the net as foreign (a split outline) and the other by its windows, the crossing is reported once, as
the ``foreign`` one under the split partition's id: that check allows no crossing, so it is the stricter, and
the other partition's checks leave the crossing out. Findings, one per (outline, net, check), the outline
being a partition's own or one it shares:

* ``outside``: crossings outside every window; any is a finding, cost = the count;
* ``window``: crossings in the windows above ``max_crossings``; cost = count - limit;
* ``unzoned``: every crossing of a net from parts outside every partition; cost = the count;
* ``foreign``: every crossing of a split outline by a net foreign to the partition; cost = the count. The
  cost is the same whether the net passes through or ends on a part inside.

``max_crossings`` (2, heuristic: in and out once) can be set per net and per partition (key ``group``
``partitions/<id>``); the strictest value that applies wins. The points of a finding are listed in its hint. A
partition without any window that is crossed outside the windows is also listed once as an unknown
(``PART-CROSS:no_window``). PART-AD's and GND-POLICY's parameters are those of the run (ruleset, intent and
per instance), so their overrides reach this rule. Routed-only: placement moves do not move copper.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Final, Literal

from copperlint.copper.kernels import Ring, isqrt_round
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.rules.base import FixAction, Limit, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin import gnd_policy as gp
from copperlint.rules.builtin import part_ad as pa
from copperlint.rules.builtin._mixed import quiet, read_ground_domains
from copperlint.rules.builtin._prox import facts_nets
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._soft_common import pad_centres
from copperlint.rules.params import group_key, net_key, resolve_params, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID: Final = "PART-CROSS"
SHOWN_POINTS: Final = 8
"""Crossing points named in a hint; the rest are counted."""
SHARED_TOL: Final = 10_000
"""(heuristic) Crossings of one net on two partitions' outlines closer than this (nm; 0.01 mm, the step of an
outline drawn in mm with two decimals) are one crossing of a shared outline."""

Check = Literal["outside", "window", "unzoned", "foreign"]
Judge = Literal["window", "unzoned", "foreign"]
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
    "min_excursion_mm": Param(
        0.5,
        "mm",
        "(heuristic) copper that crosses the outline and comes back within less than this length of track "
        "is no crossing (a clipped corner, a track along a drawn edge); an independent parameter whose "
        "default equals PART-AD's min_net_inside_mm default (0.5 mm)",
        minimum=0.0,
    ),
}

_IN, _OUT = 1, 2


# --------------------------------------------------------------------------- crossing points


@dataclass(frozen=True, slots=True)
class Crossing:
    """One place where copper crosses an outline."""

    points: tuple[Pt, ...]
    """Its points on the outline (one, or the ends and corners of a stretch along it), sorted."""
    exits: tuple[Pt, ...]
    """The points of ``points`` where copper outside the region meets the outline, sorted."""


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


def _rounded(p: tuple[Fraction, Fraction]) -> Pt:
    return (div_round(p[0].numerator, p[0].denominator), div_round(p[1].numerator, p[1].denominator))


def crossings(segs: Sequence[pa.Seg], rings: Sequence[Ring], min_excursion: int = 0) -> list[Crossing]:
    """The crossings of the copper ``segs`` with the outline of the union of ``rings``, sorted by points.

    The segments are cut where they meet an outline edge; a piece is inside, outside or on the outline by its
    midpoint. Points joined by pieces on the outline form one place. Pieces on one side joined at points off
    the outline form a run; a run shorter than ``min_excursion`` nm that touches the outline at least twice
    (it leaves and returns) joins the places it touches, as if it lay on the outline. A place touched by an
    inside and an outside piece of the other runs is a crossing. Points are rounded half to even to nm.
    """
    if not rings or not segs:
        return []
    x0 = min(r.bbox[0] for r in rings)
    y0 = min(r.bbox[1] for r in rings)
    x1 = max(r.bbox[2] for r in rings)
    y1 = max(r.bbox[3] for r in rings)
    index: dict[tuple[Fraction, Fraction], int] = {}
    keys: list[tuple[Fraction, Fraction]] = []
    state: list[int] = []
    parent: list[int] = []

    def node(p: tuple[Fraction, Fraction], st: int | None = None) -> int:
        k = index.get(p)
        if k is None:
            k = index[p] = len(keys)
            keys.append(p)
            state.append(_state(rings, p[0], p[1]) if st is None else st)
            parent.append(k)
        return k

    def find(k: int) -> int:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def join(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    pieces: list[tuple[int, int, int, Fraction]] = []
    """(node, node, side, length): side 1 inside, -1 outside, 0 on the outline."""
    for s in sorted(set(s[:4] for s in segs)):
        a, b = (s[0], s[1]), (s[2], s[3])
        full = isqrt_round((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2)
        if max(a[0], b[0]) < x0 or min(a[0], b[0]) > x1 or max(a[1], b[1]) < y0 or min(a[1], b[1]) > y1:
            fa, fb = (Fraction(a[0]), Fraction(a[1])), (Fraction(b[0]), Fraction(b[1]))
            # wholly outside the outline's box
            pieces.append((node(fa, -1), node(fb, -1), -1, Fraction(full)))
            continue
        ts = _breaks(a, b, rings)
        prev = node(_point(a, b, ts[0]))
        for t0, t1 in zip(ts, ts[1:], strict=False):
            mx, my = _point(a, b, (t0 + t1) / 2)
            nxt = node(_point(a, b, t1))
            pieces.append((prev, nxt, _state(rings, mx, my), (t1 - t0) * full))
            prev = nxt
    for u, v, side, _ in pieces:
        if side == 0:
            join(u, v)
    # runs: pieces on one side joined at nodes off the outline
    run = list(range(len(pieces)))

    def rfind(k: int) -> int:
        while run[k] != k:
            run[k] = run[run[k]]
            k = run[k]
        return k

    first: dict[int, int] = {}
    for i, (u, v, side, _) in enumerate(pieces):
        if side == 0:
            continue
        for w in (u, v):
            if state[w] != 0:
                j = first.setdefault(w, i)
                ri, rj = rfind(i), rfind(j)
                if ri != rj:
                    run[max(ri, rj)] = min(ri, rj)
    length: dict[int, Fraction] = {}
    touches: dict[int, list[int]] = {}
    for i, (u, v, side, ln) in enumerate(pieces):
        if side == 0:
            continue
        r = rfind(i)
        length[r] = length.get(r, Fraction(0)) + ln
        for w in (u, v):
            if state[w] == 0:
                touches.setdefault(r, []).append(w)
    short = {r for r, ln in length.items() if ln < min_excursion and len(touches.get(r, ())) >= 2}
    for r in sorted(short):
        ws = touches[r]
        for w in ws[1:]:
            join(ws[0], w)
    marks = [0] * len(keys)
    for i, (u, v, side, _) in enumerate(pieces):
        if side == 0 or rfind(i) in short:
            continue
        bit = _IN if side > 0 else _OUT
        for w in (u, v):
            if state[w] == 0:
                marks[w] |= bit
    groups: dict[int, list[int]] = {}
    for k in range(len(keys)):
        if state[k] == 0:
            groups.setdefault(find(k), []).append(k)
    out: list[Crossing] = []
    for members in groups.values():
        m = 0
        for k in members:
            m |= marks[k]
        if m != _IN | _OUT:
            continue
        pts = sorted({_rounded(keys[k]) for k in members})
        exits = sorted({_rounded(keys[k]) for k in members if marks[k] & _OUT})
        out.append(Crossing(tuple(pts), tuple(exits)))
    return sorted(out, key=lambda c: (c.points, c.exits))


@dataclass(frozen=True, slots=True)
class Cut:
    """How one straight piece of copper meets an outline, cut as :func:`crossings` cuts it."""

    sides: tuple[int, ...]
    """The side of each piece from the first end to the second: 1 inside, 0 on the outline, -1 outside."""
    points: tuple[Pt, ...]
    """Every point where it meets the outline (its own ends included), rounded as crossing points are."""
    exits: tuple[Pt, ...]
    """The points of ``points`` where a piece outside the region ends."""
    enters: bool
    """A piece inside the region ends on the outline."""


def cut(a: Pt, b: Pt, rings: Sequence[Ring]) -> Cut:
    """Segment ``a b`` against the outline of the union of ``rings``, with the breaks, sides and rounding of
    :func:`crossings` (one definition): what a router needs to know of one move before it is copper. A
    crossing is outside the windows only when one of its ``exits`` is, and it needs a piece that ``enters``.
    """
    ts = _breaks(a, b, rings)
    nodes = [_point(a, b, t) for t in ts]
    on = [_state(rings, p[0], p[1]) == 0 for p in nodes]
    sides: list[int] = []
    exits: list[Pt] = []
    enters = False
    for i, (t0, t1) in enumerate(zip(ts, ts[1:], strict=False)):
        mx, my = _point(a, b, (t0 + t1) / 2)
        side = _state(rings, mx, my)
        sides.append(side)
        for k in (i, i + 1):
            if on[k] and side < 0:
                exits.append(_rounded(nodes[k]))
            enters = enters or (on[k] and side > 0)
    points = tuple(dict.fromkeys(_rounded(p) for p, o in zip(nodes, on, strict=True) if o))
    return Cut(tuple(sides), points, tuple(dict.fromkeys(exits)), enters)


def mirrored(a: Sequence[Ring], b: Sequence[Ring], q: Pt, reach: int) -> bool:
    """Whether, within ``reach`` nm of ``q``, the outlines of the two regions (each the union of its rings)
    are one straight line with the regions on opposite sides of it.

    There every point has opposite sides for the two regions, so a piece of copper that stays within
    ``reach`` of ``q`` is cut alike for both: a run :func:`crossings` folds for one region (shorter than
    ``min_excursion``, so it cannot leave the stretch when ``reach`` is at least that) it folds for the
    other, and a run that marks ``q`` for one marks it for the other from the other side. A crossing of
    ``a``'s outline at ``q`` is then a crossing of ``b``'s at the same point: two partitions that both judge
    the net report one crossing there, in a window when it is in a window of either. For a router's walls;
    the rule itself reads copper and does not call this.

    Exact (integers and fractions). Conservative: every edge of either region that comes within ``reach`` of
    ``q`` must lie on one line, so a corner, the end of the common stretch or a second hull nearby makes the
    answer no; ``q`` may be rounded (it lies within a nanometre of the line)."""
    if reach <= 0:
        return False
    lim2 = (reach + 2) * (reach + 2)
    line: tuple[int, int, int, int] | None = None
    for rings in (a, b):
        seen = False
        for ring in rings:
            if not ring.box_hits(q[0] - reach - 2, q[1] - reach - 2, q[0] + reach + 2, q[1] + reach + 2):
                continue
            for cx, cy, dx, dy in ring.edge_list():
                wx, wy = dx - cx, dy - cy
                vx, vy = q[0] - cx, q[1] - cy
                ww, vw = wx * wx + wy * wy, vx * wx + vy * wy
                if ww == 0:
                    continue
                if vw <= 0:
                    near = vx * vx + vy * vy < lim2
                elif vw >= ww:
                    near = (q[0] - dx) ** 2 + (q[1] - dy) ** 2 < lim2
                else:
                    near = (wx * vy - wy * vx) ** 2 < lim2 * ww
                if not near:
                    continue
                if line is None:
                    line = (cx, cy, wx, wy)
                lx, ly, ux, uy = line
                if (cx - lx) * uy - (cy - ly) * ux or (dx - lx) * uy - (dy - ly) * ux:
                    return False
                seen = True
        if not seen:
            return False
    if line is None:
        return False
    _lx, _ly, ux, uy = line
    # a point in each half of the disc: half the reach off ``q`` along the line's normal
    t = Fraction(reach // 2, isqrt_round(ux * ux + uy * uy) + 1)
    if t <= 0:
        return False
    sides: list[tuple[int, int]] = []
    for sign in (1, -1):
        x, y = q[0] - sign * t * uy, q[1] + sign * t * ux
        sides.append((_state(a, x, y), _state(b, x, y)))
    (a0, b0), (a1, b1) = sides
    return a0 != 0 and a0 == -a1 and b0 == -a0 and b1 == -a1


def _near(a: Crossing, b: Crossing) -> bool:
    tol2 = SHARED_TOL * SHARED_TOL
    return any((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 <= tol2 for p in a.points for q in b.points)


# --------------------------------------------------------------------------- partitions and nets


def _sibling(ctx: RuleContext, rule_id: str, intent: Mapping[str, Any]) -> RuleContext:
    """A context of ``rule_id`` with that rule's parameters as the run resolved them (ruleset and intent; from
    the intent alone when the caller gave none) and the run's per-instance values; its unknowns are that
    rule's and are dropped here."""
    values = ctx.run_params.get(rule_id)
    if values is None:
        params, _ = resolve_params(REGISTRY.get(rule_id), intent, {})
        values = {n: p.value for n, p in params.items()}
    return RuleContext(
        rule_id,
        0.0,
        ctx.fab,
        facts=ctx.facts,
        params=dict(values),
        copper=ctx.copper,
        overrides=ctx.overrides,
    )


def _same_outline(a: pa.Region | None, b: pa.Region) -> bool:
    """Whether two regions made of convex hulls have the same outline: the same hulls, vertex for vertex."""
    if a is None:
        return False

    def hulls(r: pa.Region) -> list[list[Pt]]:
        return sorted(sorted({(int(x), int(y)) for x, y in h.pts.tolist()}) for h in r.hulls)

    return hulls(a) == hulls(b)


@dataclass(frozen=True, slots=True)
class _Zone:
    pid: str
    kind: str
    rings: tuple[Ring, ...]
    windows: gp.Windows
    names: tuple[str, ...]
    """References of the parts that open the partition's windows, sorted."""


@dataclass(frozen=True, slots=True)
class _Group:
    """The crossings of one net on one outline (a partition's own, or one shared by several) for one
    check."""

    pids: tuple[str, ...]
    kinds: tuple[str, ...]
    net: str
    judge: Judge
    outside: tuple[tuple[Pt, ...], ...]
    inside: tuple[tuple[Pt, ...], ...]
    windows: tuple[str, ...]
    held: tuple[tuple[str, str, bool], ...] = ()
    """``foreign`` only: (reference, partition id, locked) of each part with a pad of the net strictly inside
    the partition's split outline, sorted. Such a net cannot be routed around the outline."""


@dataclass(frozen=True, slots=True)
class _Result:
    pairs: tuple[tuple[str, str], ...]
    """The judged (partition, net) pairs."""
    groups: tuple[_Group, ...]
    no_window: tuple[str, ...]
    """Partitions without a window that are crossed outside the windows."""


@dataclass(frozen=True, slots=True)
class Judged:
    """What the rule judges on one partition, before any copper is read (the router's crossing walls read
    the same)."""

    spec: pa.Spec
    policy: str | None
    """The partition's approved ``ground_policy``."""
    region: pa.Region | None
    """The outline crossings are measured on; ``None`` when the partition has none."""
    on_pour: bool
    """``region`` is the outline the split ground pour follows (GND-POLICY's), not PART-AD's region."""
    judges: Mapping[str, Judge]
    """The judged nets (whether or not they have copper) and their check, in net order."""


def judged_partitions(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    lay: pa.ZoneLayout,
    gctx: RuleContext,
    q: RuleContext,
) -> list[Judged]:
    """Per partition of ``lay`` (PART-AD's layout) the outline and the nets the rule judges there: the one
    definition the rule and the router's zone builder share. ``gctx`` is a GND-POLICY context (its
    parameters), ``q`` a context whose unknowns may be dropped."""
    split = gp.policy_regions(static, placement, intent, gctx)
    rel = pa.relations_of(lay)
    policies = gp.approved_policies(intent)
    kinds = facts_nets(q.facts)
    analog = rc.claimed_analog_nets(static, intent, q)
    members_all = frozenset(r for sp in lay.specs for r in sp.members)
    out: list[Judged] = []
    for sp, region in zip(lay.specs, lay.regions, strict=True):
        policy = policies.get(sp.pid)
        on_pour = policy == "split_at_boundary" and sp.pid in split and split[sp.pid][0] == policy
        # wider: the outline is the split one and not the region PART-AD measures the foreign nets in
        wider = False
        if on_pour:
            wider = sp.fixed is None and not _same_outline(region, split[sp.pid][1])
            region = split[sp.pid][1]
        drawn = sp.fixed is not None or policy == "split_at_boundary"
        judges: dict[str, Judge] = {}
        for net, r in rel[sp.pid].items():
            if r == "crossing" or (r == "own" and drawn):
                judges[net] = "window"
            elif r == "foreign" and wider:
                judges[net] = "foreign"
            elif (
                r == "none"
                and sp.kind == "analog"
                and kinds.get(net, "signal") == "signal"
                and net not in analog
                and not any(row in members_all for row in lay.net_rows[net])
            ):
                judges[net] = "unzoned"
        out.append(Judged(sp, policy, region, on_pour, judges))
    return out


def window_parts(
    static: BoardStatic, intent: Mapping[str, Any], judged: Judged, q: RuleContext
) -> tuple[int, ...]:
    """The rows of the parts whose courtyards open the crossing windows of one judged partition."""
    domains = read_ground_domains(static, intent, q, RULE_ID)
    return gp.window_rows(judged.spec.boundary, judged.spec.kind, judged.policy, domains)


def min_excursion(ctx: RuleContext) -> int:
    """``min_excursion_mm`` in nm (board level)."""
    return mm_to_nm(float(ctx.param("min_excursion_mm", PARAMS)))


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
) -> _Result | None:
    """Every judged pair and its crossings; None without an approved analog / digital partition."""
    q = quiet(ctx)
    lay = pa.zone_layout(static, placement, intent, _sibling(ctx, "PART-AD", intent))
    if not lay.specs:
        return None
    gctx = _sibling(ctx, "GND-POLICY", intent)
    margin = gp.bridge_margin(static, intent, gctx)
    excursion = min_excursion(ctx)
    copper = pa.copper_segments(routing)
    fps = static.footprints
    zones: list[_Zone] = []
    pairs: list[tuple[str, str]] = []
    found: dict[tuple[str, Judge], list[tuple[int, Crossing]]] = {}
    held: dict[tuple[int, str], list[tuple[str, str, bool]]] = {}
    centres: dict[int, tuple[Pt, ...]] = {}
    for jd in judged_partitions(static, placement, intent, lay, gctx, q):
        sp, region = jd.spec, jd.region
        if region is None:
            ctx.unknown("PART-CROSS:no_region", f"partition {sp.pid} has no region; crossings not judged")
            continue
        order = window_parts(static, intent, jd, q)
        wins = gp.window_rings(gp.courtyard_windows(fps, lay.pose, order), margin)
        zi = len(zones)
        zones.append(_Zone(sp.pid, sp.kind, region.rings, wins, tuple(sorted(fps[r].ref for r in order))))
        for net, judge in jd.judges.items():
            segs = copper.get(net)
            if not segs:
                continue
            pairs.append((sp.pid, net))
            found.setdefault((net, judge), []).extend(
                (zi, c) for c in crossings(segs, region.rings, excursion)
            )
            if judge != "foreign":
                continue
            # the net's parts with a pad strictly inside the split outline: the net has to cross to leave
            inside_rows: set[int] = set()
            for row, pad in lay.net_pads[net]:
                if row not in centres:
                    centres[row] = tuple((int(c[0]), int(c[1])) for c in pad_centres(fps[row], lay.pose[row]))
                x, y = centres[row][pad]
                if _state(region.rings, Fraction(x), Fraction(y)) > 0:
                    inside_rows.add(row)
            held[(zi, net)] = [(fps[r].ref, sp.pid, bool(placement.locked[r])) for r in sorted(inside_rows)]
    # a crossing that a partition judges as foreign is never allowed. Where another partition shares that
    # outline and judges the same net by its windows (or as unzoned), the crossing is the same place: it is
    # reported once, by the stricter check, and left out of the other
    for (net, judge), items in found.items():
        strict = found.get((net, "foreign"), []) if judge != "foreign" else []
        if strict:
            items[:] = [it for it in items if not any(it[0] != f[0] and _near(it[1], f[1]) for f in strict)]
    groups: list[_Group] = []
    crossed_outside: set[int] = set()
    for (net, judge), items in sorted(found.items()):
        # one crossing of an outline two partitions share: join the partitions' crossings that meet there
        parent = list(range(len(items)))

        def find(k: int, parent: list[int] = parent) -> int:
            while parent[k] != k:
                parent[k] = parent[parent[k]]
                k = parent[k]
            return k

        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if items[i][0] != items[j][0] and _near(items[i][1], items[j][1]):
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[max(ri, rj)] = min(ri, rj)
        sets: dict[int, list[int]] = {}
        for i in range(len(items)):
            sets.setdefault(find(i), []).append(i)
        by_outline: dict[tuple[int, ...], tuple[list[tuple[Pt, ...]], list[tuple[Pt, ...]]]] = {}
        for idx in sets.values():
            zs = tuple(sorted({items[i][0] for i in idx}))
            pts = tuple(sorted({p for i in idx for p in items[i][1].points}))
            exits = {p for i in idx for p in items[i][1].exits}
            inside = any(gp.in_windows(zones[z].windows, p) for z in zs for p in sorted(exits))
            out_l, in_l = by_outline.setdefault(zs, ([], []))
            (in_l if inside and judge == "window" else out_l).append(pts)
        for zs, (out_l, in_l) in sorted(by_outline.items()):
            if out_l and judge == "window":
                crossed_outside.update(zs)
            groups.append(
                _Group(
                    tuple(zones[z].pid for z in zs),
                    tuple(zones[z].kind for z in zs),
                    net,
                    judge,
                    tuple(sorted(out_l)),
                    tuple(sorted(in_l)),
                    tuple(sorted({n for z in zs for n in zones[z].names})),
                    tuple(sorted({h for z in zs for h in held.get((z, net), ())})),
                )
            )
    no_window = tuple(zones[z].pid for z in sorted(crossed_outside) if not zones[z].windows.rings)
    return _Result(tuple(pairs), tuple(groups), no_window)


def _held(extra: Mapping[str, Any]) -> list[tuple[str, str, bool]]:
    """(reference, partition id, locked) of the parts a ``foreign`` finding found inside the split outline."""
    return [(str(h["ref"]), str(h["partition"]), bool(h["locked"])) for h in extra.get("inside", ())]


def _names(pids: Sequence[str]) -> str:
    if len(pids) == 1:
        return f"partition {pids[0]}"
    return f"partitions {', '.join(pids[:-1])} and {pids[-1]} (a shared outline)"


# --------------------------------------------------------------------------- rule


class PartCross(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 4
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
        res = _evaluate(static, placement, routing, intent, ctx)
        if res is None:
            ctx.not_applicable("no approved analog or digital partition in the intent")
            return []
        for pid in res.no_window:
            ctx.unknown(
                "PART-CROSS:no_window",
                f"partition {pid} has no crossing window, but nets cross its outline: list the converter, "
                "the isolators and the supply filter parts they cross at as its boundary components",
            )
        ctx = with_overrides(ctx, static, intent, PARAMS)
        origin = static.origin
        out: list[Violation] = []
        for g in res.groups:
            if g.judge != "window":
                out.append(self._finding(g, g.judge, g.outside, 0, None, origin))
                continue
            if g.outside:
                out.append(self._finding(g, "outside", g.outside, 0, None, origin))
            keys = (net_key(g.net), *(group_key(f"partitions/{pid}") for pid in g.pids))
            ref = ctx.limit_for("max_crossings", PARAMS, keys)
            limit = int(float(ref.value))
            if len(g.inside) > limit:
                out.append(self._finding(g, "window", g.inside, limit, ref, origin))
        out.sort(key=lambda v: v.discriminator)
        return out

    def _finding(
        self,
        g: _Group,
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
            f"{'+'.join(g.pids)}|{g.net}|{check}",
            len(found),
            limit,
            "count",
            found[0][0],
            cost=float(len(found) - limit),
            nets=(g.net,),
            limit_ref=ref,
            extra={
                "partition": "+".join(g.pids),
                "partitions": list(g.pids),
                "kind": g.kinds[0] if len(set(g.kinds)) == 1 else "+".join(g.kinds),
                "net": g.net,
                "check": check,
                "points": points,
                "windows": list(g.windows),
                "inside": [{"ref": r, "partition": p, "locked": k} for r, p, k in g.held],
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
        res = _evaluate(static, placement, routing, intent, quiet(ctx))
        if res is None:
            return 0, 0
        fired = {(str(pid), str(v.extra["net"])) for v in violations for pid in v.extra["partitions"]}
        return len(res.pairs), len(fired & set(res.pairs))

    # -- text ---------------------------------------------------------------------------------

    def hint(self, v: Violation) -> str:
        e = v.extra
        pts = [(int(x), int(y)) for x, y in e["points"]]
        shown = ", ".join(f"({nm_to_mm(x):.2f}, {nm_to_mm(y):.2f})" for x, y in pts[:SHOWN_POINTS])
        more = f" and {len(pts) - SHOWN_POINTS} more" if len(pts) > SHOWN_POINTS else ""
        where = f"at {shown}{more}"
        pids = [str(p) for p in e["partitions"]]
        net = e["net"]
        wins = [str(w) for w in e["windows"]]
        if e["check"] == "outside":
            fix = (
                f"route it through a window at {', '.join(wins)}"
                if wins
                else f"{'the partition has no' if len(pids) == 1 else 'neither partition has a'} window: "
                "list the converter or the part the line must pass as a boundary component"
            )
            return (
                f"Net {net} crosses the outline of {_names(pids)} {v.measured} time(s) outside the crossing "
                f"windows, {where}; {fix}."
            )
        if e["check"] == "window":
            return (
                f"Net {net} crosses the outline of {_names(pids)} {v.measured} times in its windows (limit "
                f"{v.limit}), {where}; route it so that it crosses fewer times."
            )
        if e["check"] == "foreign":
            head = (
                f"Net {net} has no pin on a part of the {e['kind']} {_names(pids)}, but its copper crosses "
                f"the outline the ground is split along {v.measured} time(s) {where}"
            )
            held = _held(e)
            if not held:
                return f"{head}; route it around the partition."
            refs = sorted({r for r, _, _ in held})
            locked = sorted({r for r, _, k in held if k})
            sits = "is" if len(refs) == 1 else "are"
            note = f" ({', '.join(locked)} locked: only a person moves a locked part)" if locked else ""
            return (
                f"{head}. {', '.join(refs)} {sits} placed inside that outline and the net ends there, so no "
                f"route avoids the crossing: move {', '.join(refs)} out of the outline{note}, or make "
                f"{'it a part' if len(refs) == 1 else 'them parts'} of the partition, then route the net "
                "around the partition."
            )
        return (
            f"Net {net} comes from parts outside every partition, but its copper enters the {e['kind']} "
            f"{_names(pids)}, crossing the outline {v.measured} time(s) {where}; route it around the region, "
            "or assign its parts to a partition."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        """A reroute hint, except for a foreign net that ends on a part inside the split outline: no route
        avoids that crossing, so the actions are those of a part in the wrong region (as PART-AD gives an
        intruder): move it out unless it is locked, or change the partition."""
        held = _held(v.extra) if v.extra.get("check") == "foreign" else []
        if held:
            out: list[FixAction] = []
            for ref, pid, locked in held:
                if not locked:
                    out.append(FixAction("move_out", {"ref": ref, "region": pid}))
                out.append(FixAction("adjust_region", {"region": pid, "ref": ref}))
            return out
        change = "avoid_region" if v.extra.get("check") in ("unzoned", "foreign") else "cross_in_window"
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": change})]


REGISTRY.register(PartCross())
