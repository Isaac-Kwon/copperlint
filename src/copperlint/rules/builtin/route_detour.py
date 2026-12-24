"""ROUTE-DETOUR: a fast or medium net whose routed copper is much longer than it needs to be.

A detour costs a fast edge more than a slow one (extra length, vias and corners, a changed return path), but
no other rule reports added length on a net that has no stated limit. This one does.

Scope: fully routed signal nets of speed rank fast (3) or medium (2), as ``_signal.speed_rank`` defines it
(approved ``net_signals`` records first, then stated clock rise times, intent, names); a finding says which
source gave the rank (``rank_source``: a record, a clock, a class, a profile, a differential pair, a
converter pin, or a fast net name). Slow and quiet nets are not judged. A net whose length another entry
already owns is left out so no defect is judged twice: the nets of a differential pair, a matched group with
a length, skew or delay limit, a clock that is matched or limited, a net class with a length, delay or skew
field, and a CON-NET-LEN entry (its ``net``, or the net of its ``from`` and ``to`` pins). MEANDER-UNMATCHED
uses the same set, except that it also treats the nets of a matched group with no stated limit as owned. Nets
with more than 64 pads are skipped and noted as unknown. Class overrides of the ratios are written per net.

Problems in the approved ``net_signals`` records (a pattern that names no net, a net in two records, a
victim field without a datasheet basis) are unknowns of kind ``SIGNAL:...``. Their text names the record;
since version 2 they carry no ``ids``, which hold component ids only. Since version 3 this rule no longer
lists them: the lint run lists them once (``_signal.record_issues``), also on an unrouted board and with the
rule turned off, as the records apply to the other rules that read them either way.

Measure: planar copper only. Via and through-hole barrels are not counted (ROUTE-VIA judges vias); pad
traversals are, and zone traversals are in a two-pad hop. A net with two pads is judged for that one hop:
the shortest copper path between the pads (``copper``, planar length) against the Manhattan distance of the
pad centres (``direct``), the shortest feasible length. A net with three or more pads is judged as a whole:
one finding per net compares the planar length of its routed copper tree (the shortest of the shortest-path
trees, one per pad as root, each the union of the shortest copper paths from that pad to every other pad, so
the value does not depend on the order of the parts; dangling stubs and loop copper, which STUB judges, stay
out; a pour counts zero, as it has no routed length) with the length of the rectilinear minimum spanning
tree of the pad centres (``direct``), which no routed tree beats by more than a Steiner saving. A finding
needs ``copper * 1000 > ratio_permille * direct`` and ``copper - direct > min_excess_mm``. The ratio is
``ratio_fast_permille`` (1300) for rank 3 and ``ratio_medium_permille`` (1600) for rank 2; both are
heuristic, as is the 1 mm minimum excess.

Cost per finding is ``(1000 * copper - ratio * direct) / (1000 * max(direct, 1 mm))``.
Routed-only: placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import PadRef
from copperlint.copper.graph import NetGraph
from copperlint.copper.values import Step
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._length_owner import length_owned_nets
from copperlint.rules.builtin._mixed import pad_at, quiet
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._signal import speed_ranked
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "ROUTE-DETOUR"
MAX_PADS = 64
MM = 1_000_000
FAST, MEDIUM = 3, 2
_VERTICAL = ("via", "barrel")

PARAMS: Mapping[str, Param] = {
    "ratio_fast_permille": Param(
        1300,
        "permille",
        "(heuristic) a fast edge tolerates about a third more copper than the Manhattan distance",
        minimum=1000.0,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
    "ratio_medium_permille": Param(
        1600,
        "permille",
        "(heuristic) a medium edge tolerates a little more than half again",
        minimum=1000.0,
        keys=frozenset({"net"}),
        stricter="lower",
    ),
    "min_excess_mm": Param(
        1.0,
        "mm",
        "(heuristic) a few tenths of a millimetre of excess are pad escapes and jogs, not a detour",
        minimum=0.0,
    ),
}


@dataclass(frozen=True, slots=True)
class _Hop:
    """One judged unit: the single hop of a two-pad net, or the whole routed tree of a larger net."""

    net: str
    rank: int
    source: str
    pads: tuple[PadRef, ...]
    direct: int
    copper: int
    worst: tuple[PadRef, PadRef]
    """The pad pair with the largest planar excess (the only pair of a two-pad net)."""


def _mst(pts: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Edges (index pairs) of the rectilinear minimum spanning tree; ties go to the lower index."""
    n = len(pts)
    if n < 2:
        return []
    inf = 1 << 62
    best = [abs(p[0] - pts[0][0]) + abs(p[1] - pts[0][1]) for p in pts]
    parent = [0] * n
    used = [False] * n
    used[0] = True
    edges: list[tuple[int, int]] = []
    for _ in range(n - 1):
        j, bd = -1, inf
        for i in range(n):
            if not used[i] and best[i] < bd:
                j, bd = i, best[i]
        used[j] = True
        edges.append((min(parent[j], j), max(parent[j], j)))
        for i in range(n):
            if not used[i]:
                d = abs(pts[i][0] - pts[j][0]) + abs(pts[i][1] - pts[j][1])
                if d < best[i]:
                    best[i], parent[i] = d, j
    return sorted(edges)


def _planar(steps: Iterable[Step]) -> int:
    """Planar length of path steps: vertical barrels (vias, through-hole pad barrels) are left out."""
    return sum(st.length for st in steps if st.kind not in _VERTICAL)


def _pad_key(static: BoardStatic, r: PadRef) -> tuple[str, str, int]:
    """Order of pads that does not depend on the order of the footprints in the file."""
    fp = static.footprints[r.fp]
    return fp.ref, fp.pads[r.pad].number, r.pad


def _manhattan(a: tuple[int, int], b: tuple[int, int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _judge(
    graph: NetGraph, pads: list[PadRef], pts: list[tuple[int, int]], net: str, rank: int, source: str
) -> _Hop | None:
    """The hop of a two-pad net, or the tree of a net with more pads; ``None`` when a pad is unreachable."""
    if len(pads) == 2:
        path = graph.shortest_path(pads[0], pads[1])
        if path is None:
            return None
        return _Hop(
            net,
            rank,
            source,
            tuple(pads),
            _manhattan(pts[0], pts[1]),
            _planar(path.steps),
            (pads[0], pads[1]),
        )
    best: tuple[int, tuple[PadRef, PadRef]] | None = None
    for i, root in enumerate(pads):
        rest = [j for j in range(len(pads)) if j != i]
        paths = graph.paths_from(root, [pads[j] for j in rest])
        union: dict[tuple[int, int, str], int] = {}
        worst, worst_excess = (root, pads[rest[0]]), -1
        for j, path in zip(rest, paths, strict=True):
            if path is None:
                return None
            for st in path.steps:
                if st.kind not in _VERTICAL and st.kind != "zone":  # a pour has no routed length
                    union[(min(st.a, st.b), max(st.a, st.b), st.kind)] = st.length
            excess = sum(st.length for st in path.steps if st.kind not in (*_VERTICAL, "zone")) - _manhattan(
                pts[i], pts[j]
            )
            if excess > worst_excess:
                worst, worst_excess = (root, pads[j]), excess
        total = sum(union.values())
        if best is None or total < best[0]:
            best = (total, worst)
    assert best is not None
    direct = sum(_manhattan(pts[i], pts[j]) for i, j in _mst(pts))
    return _Hop(net, rank, source, tuple(pads), direct, best[0], best[1])


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    *,
    record: bool,
) -> tuple[list[_Hop], list[str]]:
    """Every judged unit of every judged net, and the judged net names."""
    model = pp.copper_of(ctx, static, placement, routing)
    names = {n.name for n in static.nets}
    q = ctx if record else quiet(ctx)
    ranked = speed_ranked(static, intent, q)
    owned = length_owned_nets(static, intent, ctx, RULE_ID)
    hops: list[_Hop] = []
    judged: list[str] = []
    for net in sorted(names):
        rank, source = ranked.get(net, (1, "name"))
        if rank not in (FAST, MEDIUM) or net in owned:
            continue
        pads = sorted(model.net_pads(net), key=lambda r: _pad_key(static, r))
        if len({r.fp for r in pads}) < 2:
            continue
        if len(pads) > MAX_PADS:
            q.unknown(
                "ROUTE-DETOUR:net_too_large",
                f"{net} has {len(pads)} pads, more than {MAX_PADS}: not judged",
                refs=(net,),
            )
            continue
        graph = model.net(net)
        if not graph.is_fully_routed():
            continue
        judged.append(net)
        hop = _judge(graph, pads, [pad_at(static, placement, r) for r in pads], net, rank, source)
        if hop is not None:
            hops.append(hop)
    return hops, judged


def _label(static: BoardStatic, r: PadRef) -> str:
    """``REF.number``; ``REF.number~index`` when the footprint has another pad of that number."""
    fp = static.footprints[r.fp]
    number = fp.pads[r.pad].number
    twin = sum(1 for p in fp.pads if p.number == number) > 1
    return f"{fp.ref}.{number}" + (f"~{r.pad}" if twin else "")


class RouteDetour(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 3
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
        if not (routing.tracks or routing.arcs):
            ctx.not_applicable("unrouted board: no tracks")
            return []
        ctx = with_overrides(ctx, static, intent, PARAMS)
        hops, judged = _evaluate(static, placement, routing, intent, ctx, record=True)
        if not judged:
            ctx.not_applicable("no fully routed fast or medium net outside the length intent")
        min_excess = mm_to_nm(float(ctx.param("min_excess_mm", PARAMS)))
        out: list[Violation] = []
        for h in hops:
            name = "ratio_fast_permille" if h.rank == FAST else "ratio_medium_permille"
            limit_ref = ctx.limit_for(name, PARAMS, (net_key(h.net),))
            ratio = int(float(limit_ref.value))
            if h.copper * 1000 <= ratio * h.direct or h.copper - h.direct <= min_excess:
                continue
            allowed = h.direct * ratio // 1000
            ends = sorted(_label(static, r) for r in h.pads)
            pa, pb = pad_at(static, placement, h.worst[0]), pad_at(static, placement, h.worst[1])
            pins = tuple(
                sorted(
                    f"{static.footprints[r.fp].ref}.{static.footprints[r.fp].pads[r.pad].number}"
                    for r in h.pads
                )
            )
            tree = len(h.pads) > 2
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"{h.net}|tree" if tree else f"{h.net}|{ends[0]}|{ends[1]}",
                    h.copper,
                    allowed,
                    "mm",
                    ((pa[0] + pb[0]) // 2, (pa[1] + pb[1]) // 2),
                    cost=(1000 * h.copper - ratio * h.direct) / (1000 * max(h.direct, MM)),
                    nets=(h.net,),
                    pins=pins,
                    extra={
                        "net": h.net,
                        "tier": "fast" if h.rank == FAST else "medium",
                        "rank_source": h.source,
                        "scope": "tree" if tree else "hop",
                        "direct_nm": h.direct,
                        "ratio_permille": ratio,
                        "worst_pair": " to ".join(sorted(_label(static, r) for r in h.worst)),
                    },
                    limit_ref=limit_ref,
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
        """Instances are the judged units (a two-pad hop, the tree of a larger net); a finding is one."""
        hops, _ = _evaluate(static, placement, routing, intent, ctx, record=False)
        return len(hops), len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        what = (
            f"net {e.get('net')} ({len(v.pins)} pads)"
            if e.get("scope") == "tree"
            else f"{v.pins[0]} to {v.pins[1]} on net {e.get('net')}"
        )
        worst = f" (worst near {e.get('worst_pair')})" if e.get("scope") == "tree" else ""
        return (
            f"{what}, {e.get('tier')} by {e.get('rank_source')}, runs {fmt_mm(v.measured)} mm of planar "
            f"copper for {fmt_mm(int(e.get('direct_nm', 0)))} mm of "
            f"{'spanning tree' if e.get('scope') == 'tree' else 'Manhattan distance'} (limit "
            f"{fmt_mm(v.limit or 0)} mm); route it more directly{worst}."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": "shorten"})]


REGISTRY.register(RouteDetour())
