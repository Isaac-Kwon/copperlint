"""ROUTE-DETOUR: a fast or medium net whose routed copper is much longer than it needs to be.

A detour costs a fast edge more than a slow one (extra length, vias and corners, a changed return path), but
no other rule reports added length on a net that has no stated limit. This one does.

Scope: fully routed signal nets of speed rank fast (3) or medium (2), as ``_signal.speed_rank`` defines it
(approved ``net_signals`` records first, then stated clock rise times, intent, names). Slow and quiet nets
are not judged. Nets that already have a length owner are left out so no defect is judged twice: a
differential pair, a matched group with ``max_length_mm``, a ``clocks`` entry with ``max_length_mm`` and a
CON-NET-LEN entry naming the net.

Measure: the pad centres of a net are joined by their rectilinear minimum spanning tree (the placement
estimate of CON-NET-LEN). For every tree edge the shortest copper path between its two pads (``copper``) is
compared with the Manhattan distance of the two pad centres (``direct``), the shortest feasible length.
One finding per (net, pad pair) where ``copper * 1000 > ratio_permille * direct`` and
``copper - direct > min_excess_mm``. The ratio is ``ratio_fast_permille`` (1300) for rank 3 and
``ratio_medium_permille`` (1600) for rank 2; both are heuristic, as is the 1 mm minimum excess.

Cost per finding is ``(copper - ratio * direct) / max(direct, 1 mm)``, floored at zero.
Routed-only: placement moves do not move copper, so ``delta_cost`` is zero.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._clock import read_clocks
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._mixed import pad_at, quiet
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._signal import speed_rank
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "ROUTE-DETOUR"
MAX_PADS = 64
MM = 1_000_000
FAST, MEDIUM = 3, 2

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
    net: str
    rank: int
    a: PadRef
    b: PadRef
    direct: int
    copper: int


def _length_owned(
    static: BoardStatic, intent: Mapping[str, Any], names: set[str], ctx: RuleContext
) -> set[str]:
    """Nets that a differential pair, a limited matched group, a limited clock or a CON-NET-LEN entry owns."""
    out: set[str] = set()

    def add(item: object) -> None:
        text = str(item)
        out.update(n for n in ([text] if text in names else text.split("+")) if n in names)

    for e in approved(intent, "diff_pairs"):
        add(e.get("p"))
        add(e.get("n"))
    for e in approved(intent, "matched_groups"):
        if e.get("max_length_mm") is not None:
            for item in as_list(e.get("nets")):
                add(item)
    for e in approved(intent, "constraints"):
        if e.get("kind") == "CON-NET-LEN" and e.get("net") is not None:
            add(e.get("net"))
    limited = {str(e.get("id")) for e in approved(intent, "clocks") if e.get("max_length_mm") is not None}
    if limited:
        for clk in read_clocks(static, intent, quiet(ctx), RULE_ID):
            if clk.id in limited:
                for r in (*clk.sources, *clk.loads):
                    n = static.footprints[r.fp].pads[r.pad].net
                    if n is not None:
                        out.add(n)
    return out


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


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    *,
    record: bool,
) -> tuple[list[_Hop], list[str]]:
    """Every tree edge of every judged net, and the judged net names."""
    model = pp.copper_of(ctx, static, placement, routing)
    names = {n.name for n in static.nets}
    rank = speed_rank(static, intent, ctx if record else quiet(ctx))
    owned = _length_owned(static, intent, names, ctx)
    hops: list[_Hop] = []
    judged: list[str] = []
    for net in sorted(names):
        if rank.get(net, 1) not in (FAST, MEDIUM) or net in owned:
            continue
        pads = sorted(model.net_pads(net), key=lambda r: (r.fp, r.pad))
        if len({r.fp for r in pads}) < 2 or len(pads) > MAX_PADS:
            continue
        graph = model.net(net)
        if not graph.is_fully_routed():
            continue
        judged.append(net)
        pts = [pad_at(static, placement, r) for r in pads]
        for i, j in _mst(pts):
            copper = graph.pad_distance(pads[i], pads[j])
            if copper is None:
                continue
            direct = abs(pts[i][0] - pts[j][0]) + abs(pts[i][1] - pts[j][1])
            hops.append(_Hop(net, rank[net], pads[i], pads[j], direct, copper))
    return hops, judged


class RouteDetour(RoutingOnly):
    id = RULE_ID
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
            fp_a, fp_b = static.footprints[h.a.fp], static.footprints[h.b.fp]
            pa, pb = pad_at(static, placement, h.a), pad_at(static, placement, h.b)
            ends = sorted([(fp_a.ref, fp_a.pads[h.a.pad].number), (fp_b.ref, fp_b.pads[h.b.pad].number)])
            out.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"{h.net}|{ends[0][0]}.{ends[0][1]}|{ends[1][0]}.{ends[1][1]}",
                    h.copper,
                    allowed,
                    "mm",
                    ((pa[0] + pb[0]) // 2, (pa[1] + pb[1]) // 2),
                    cost=max(0.0, (h.copper - ratio * h.direct / 1000) / max(h.direct, MM)),
                    nets=(h.net,),
                    pins=tuple(f"{r}.{p}" for r, p in ends),
                    extra={
                        "net": h.net,
                        "tier": "fast" if h.rank == FAST else "medium",
                        "direct_nm": h.direct,
                        "ratio_permille": ratio,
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
        """Instances are the tree edges of the judged nets; a finding is one of them."""
        hops, _ = _evaluate(static, placement, routing, intent, ctx, record=False)
        return len(hops), len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{v.pins[0]} to {v.pins[1]} on {e.get('tier')} net {e.get('net')} runs "
            f"{fmt_mm(v.measured)} mm of "
            f"copper for {fmt_mm(int(e.get('direct_nm', 0)))} mm of Manhattan distance (limit "
            f"{fmt_mm(v.limit or 0)} mm); route it more directly."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": str(v.extra.get("net", "")), "change": "shorten"})]


REGISTRY.register(RouteDetour())
