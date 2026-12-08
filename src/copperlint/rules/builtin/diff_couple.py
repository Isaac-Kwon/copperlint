"""DIFF-COUPLE: differential pairs stay coupled, matched in length and symmetric in vias.

Per pair (from the design intent, else the facts' name candidates) the rule checks the pair against its own
routing: the pair's gap is the length-weighted median edge gap of its parallel pieces (or the intent's), not
an impedance target. Three checks, one finding each:

* ``uncoupled``: copper of one net that does not run alongside the other, outside the escape zones at the
  ends, longer than the limit;
* ``skew``: the two copper path lengths differ by more than the limit;
* ``via_asym``: the nets use a different number of vias.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "DIFF-COUPLE"
MAX_PADS = 16

_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})

PARAMS: Mapping[str, Param] = {
    "max_skew_mm": Param(
        3.5,
        "mm",
        "provisional default from the public corpus (9 measured pairs: median 1.2, 85th percentile 3.3, "
        "max 3.5 mm); tight interface limits belong in the intent pair (max_skew_mm), a hand-routed 0.15 mm "
        "would flag every corpus pair",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_uncoupled_mm": Param(
        4.0,
        "mm",
        "provisional default from the public corpus (7 measured pairs: median 3.1, 85th percentile 3.5, "
        "max 4.8 mm); the intent pair can set its own (max_uncoupled_mm)",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "gap_tol": Param(
        0.5,
        "ratio",
        "provisional default: edge gap up to (1 + tol) times the pair's own gap still counts as coupled",
        minimum=0.0,
    ),
    "angle_tol_deg": Param(
        1.0, "deg", "provisional default: pieces closer to parallel than this are parallel", minimum=0.0
    ),
    "escape_mm": Param(
        1.5,
        "mm",
        "provisional default: fan-out at either end pad is not judged",
        minimum=0.0,
    ),
    "gap_search_mm": Param(
        1.0,
        "mm",
        "provisional default: parallel pieces further apart than this do not enter the pair's median gap",
        minimum=0.0,
    ),
}

CHECKS = ("uncoupled", "skew", "via_asym")


@dataclass(frozen=True, slots=True)
class _Pair:
    key: str
    p: str
    n: str
    gap: int | None
    skew: int
    uncoupled: int
    source: str
    skew_ref: Limit
    unc_ref: Limit


@dataclass(frozen=True, slots=True)
class _End:
    """One side of a pair: the route between its end pads."""

    route: pp.Route
    ends: tuple[PadRef, PadRef]
    span: int = 0
    """Copper distance between the end pads."""


@dataclass(frozen=True, slots=True)
class _Measure:
    pair: _Pair
    p: _End
    n: _End
    gap: int | None
    gap_max: int
    unc_p: pp.Uncoupled
    unc_n: pp.Uncoupled


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


# --------------------------------------------------------------------------- pairs


def _split(item: str, nets: frozenset[str]) -> list[str]:
    """``"A+B"`` is a chain when every part is a net and the whole text is not a net itself; a net whose name
    contains ``+`` is kept whole (``"Net-(R1-Pad1)+/IN2+"`` is the nets ``Net-(R1-Pad1)`` and ``/IN2+``)."""
    if item in nets or "+" not in item:
        return [item]
    tokens = item.split("+")

    def cover(i: int) -> list[str] | None:
        """Nets joining the tokens from ``i`` on (a net name may contain ``+``: ``/IN2+``); longest first."""
        if i == len(tokens):
            return []
        for j in range(len(tokens), i, -1):
            cand = "+".join(tokens[i:j])
            if cand in nets:
                rest = cover(j)
                if rest is not None:
                    return [cand, *rest]
        return None

    parts = cover(0)
    return parts if parts is not None and len(parts) > 1 else [item]


def _pairs(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Pair]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[_Pair] = []
    seen: set[frozenset[str]] = set()

    def make(key: str, p: str, n: str, gap: int | None, source: str, entry_id: str | None) -> _Pair:
        keys: list[InstanceKey] = [] if entry_id is None else [group_key(f"diff_pairs/{entry_id}")]
        keys += [net_key(p), net_key(n)]
        skew = ctx.limit_for("max_skew_mm", PARAMS, keys)
        unc = ctx.limit_for("max_uncoupled_mm", PARAMS, keys)
        return _Pair(
            key, p, n, gap, mm_to_nm(float(skew.value)), mm_to_nm(float(unc.value)), source, skew, unc
        )

    for entry in approved(intent, "diff_pairs"):
        p, n = str(entry.get("p", "")), str(entry.get("n", ""))
        if not p or not n:
            continue
        gap = entry.get("gap_mm")
        eid = entry.get("id")
        out.append(
            make(
                str(eid if eid is not None else f"{p}/{n}"),
                p,
                n,
                mm_to_nm(gap) if isinstance(gap, (int, float)) else None,
                "intent",
                str(eid) if eid is not None else None,
            )
        )
        seen.add(frozenset((p, n)))
    for cand in as_list(ctx.facts.get("diff_pair_candidates")):
        c = as_map(cand)
        p, n = str(c.get("p", "")), str(c.get("n", ""))
        if p and n and frozenset((p, n)) not in seen:
            out.append(make(f"{p}/{n}", p, n, None, "facts", None))
            seen.add(frozenset((p, n)))
    return out


# --------------------------------------------------------------------------- measurement


def _part_set(model: CopperModel, nets: Sequence[str]) -> frozenset[int]:
    return frozenset(r.fp for n in nets for r in model.net_pads(n))


def _single(model: CopperModel, net: str, between: tuple[int, int] | None = None) -> _End | str:
    pads = model.net_pads(net)
    if len({r.fp for r in pads}) < 2:
        return "single_pad"
    if len(pads) > MAX_PADS:
        return "many_pads"
    graph = model.net(net)
    if not graph.is_fully_routed():
        return "unrouted"
    path = pp.diameter(graph, pads, between)
    if path is None:
        return "unrouted" if between is None else "ends_mismatch"
    return _End(pp.route_of(path), (path.src, path.dst), path.length)


def _chained(model: CopperModel, nets: Sequence[str], between: tuple[int, int] | None = None) -> _End | str:
    """Two nets joined by a series part: the far pad of one to the far pad of the other through the part.
    ``between`` limits the far pads to two given footprint rows."""
    if len(nets) != 2:
        return "chain_unsupported"
    a, b = nets
    shared = sorted(_part_set(model, [a]) & _part_set(model, [b]))
    if len(shared) != 1:
        return "chain_ambiguous"
    legs: list[tuple[PadRef, PadRef, pp.Route]] = []
    for net, forward in ((a, True), (b, False)):
        pads = model.net_pads(net)
        near = sorted(r for r in pads if r.fp == shared[0])
        far = [r for r in pads if r.fp != shared[0] and (between is None or r.fp in between)]
        if not near or not far or len(pads) > MAX_PADS:
            return "chain_ambiguous"
        graph = model.net(net)
        if not graph.is_fully_routed():
            return "unrouted"
        dist = graph.distances_from(near[0])
        reach = [
            (min(dist[n] for n in graph.nodes_of(r) if n in dist), r) for r in far if _reached(graph, dist, r)
        ]
        if not reach:
            return "unrouted"
        tip = max(reach, key=lambda t: (t[0], t[1]))[1]
        path = graph.shortest_path(tip, near[0]) if forward else graph.shortest_path(near[0], tip)
        if path is None:
            return "unrouted"
        legs.append((tip, near[0], pp.route_of(path)))
    first = legs[0][2]
    route = pp.chain(first, legs[1][2])
    return _End(route, (legs[0][0], legs[1][0]), route.length)


def _reached(graph: Any, dist: Mapping[int, int], pad: PadRef) -> bool:
    return any(n in dist for n in graph.nodes_of(pad))


def _end(
    model: CopperModel, item: str, nets: frozenset[str], between: tuple[int, int] | None = None
) -> _End | str:
    parts = _split(item, nets)
    return _single(model, parts[0], between) if len(parts) == 1 else _chained(model, parts, between)


def _both_ends(model: CopperModel, pair: _Pair, nets: frozenset[str]) -> tuple[_End | str, _End | str]:
    """End pads of both nets. Both end on the two parts that the longer net spans, so a series part or a
    protection diode on one net only does not make the ends differ."""
    ep, en = _end(model, pair.p, nets), _end(model, pair.n, nets)
    if isinstance(ep, str) or isinstance(en, str):
        return ep, en
    fps_p = tuple(sorted(r.fp for r in ep.ends))
    fps_n = tuple(sorted(r.fp for r in en.ends))
    if fps_p == fps_n:
        return ep, en
    if len(_split(pair.p, nets)) > 1 or len(_split(pair.n, nets)) > 1:
        return ep, en
    ref = fps_p if (-ep.span, fps_p) <= (-en.span, fps_n) else fps_n
    both = (ref[0], ref[1])
    return (
        ep if fps_p == ref else _end(model, pair.p, nets, both),
        en if fps_n == ref else _end(model, pair.n, nets, both),
    )


def _measure(model: CopperModel, pair: _Pair, nets: frozenset[str], ctx: RuleContext) -> _Measure | None:
    for item in (pair.p, pair.n):
        if not all(part in nets for part in _split(item, nets)):
            ctx.unknown(f"{RULE_ID}:net_missing", f"{item} of pair {pair.key} is not a net of the board")
            return None
    parts_p = [x for x in _split(pair.p, nets)]
    parts_n = [x for x in _split(pair.n, nets)]
    if pair.source == "facts" and _part_set(model, parts_p) != _part_set(model, parts_n):
        ctx.unknown(f"{RULE_ID}:parts_differ", f"{pair.key}: the two nets do not meet the same parts")
        return None
    ep, en = _both_ends(model, pair, nets)
    for why, e in (("p", ep), ("n", en)):
        if isinstance(e, str):
            ctx.unknown(f"{RULE_ID}:{e}", f"{pair.key}: net {why} cannot be measured ({e})")
            return None
    assert not isinstance(ep, str) and not isinstance(en, str)
    if {r.fp for r in ep.ends} != {r.fp for r in en.ends}:
        ctx.unknown(f"{RULE_ID}:ends_mismatch", f"{pair.key}: the two nets end on different parts")
        return None
    gap_tol = pp.frac(float(ctx.param("gap_tol", PARAMS)))
    sin = pp.sin_q30(round(float(ctx.param("angle_tol_deg", PARAMS)) * 1000))
    escape = mm_to_nm(float(ctx.param("escape_mm", PARAMS)))
    search = mm_to_nm(float(ctx.param("gap_search_mm", PARAMS)))
    gap = (
        pair.gap
        if pair.gap is not None
        else pp.weighted_median(pp.parallel_gaps(ep.route, en.route, sin, search))
    )
    # No parallel pieces at all: nothing runs alongside the other net, a gap of -1 reaches nothing.
    gap_max = int(gap * (1 + gap_tol)) if gap is not None else -1
    gap_max = max(gap_max, 0) if gap is not None else -1
    unc_p = (
        pp.uncoupled(ep.route, en.route, gap_max, escape, sin) if gap is not None else _all(ep.route, escape)
    )
    unc_n = (
        pp.uncoupled(en.route, ep.route, gap_max, escape, sin) if gap is not None else _all(en.route, escape)
    )
    return _Measure(pair, ep, en, gap, gap_max, unc_p, unc_n)


def _all(
    route: pp.Route, escape: int, escape_start: int | None = None, escape_end: int | None = None
) -> pp.Uncoupled:
    """Nothing is coupled: every piece outside the escape zones counts (``escape_start`` / ``escape_end``
    replace ``escape`` at one end)."""
    e0 = escape if escape_start is None else escape_start
    e1 = escape if escape_end is None else escape_end
    total = 0
    best = 0
    at: pp.Pt | None = None
    for p in route.pieces:
        lo = max(0, e0 - p.start)
        hi = min(p.length, route.length - e1 - p.start)
        if hi <= lo or p.length <= 0:
            continue
        total += hi - lo
        if hi - lo > best:
            best = hi - lo
            at = (p.a[0] + (p.b[0] - p.a[0]) * lo // p.length, p.a[1] + (p.b[1] - p.a[1]) * lo // p.length)
    return pp.Uncoupled(total, at, best)


def _cost(measured: int, limit: int) -> float:
    """Unweighted excess over the limit, relative to it; a zero limit is measured per mm."""
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    """Findings, the number of checks made (three per measurable pair) and the number of pairs."""
    model = pp.copper_of(ctx, static, placement, routing)
    nets = frozenset(n.name for n in static.nets)
    found: list[Violation] = []
    checked = 0
    pairs = _pairs(static, intent, ctx)
    for pair in pairs:
        m = _measure(model, pair, nets, ctx)
        if m is None:
            continue
        checked += len(CHECKS)
        found.extend(_violations(static, model, m))
    return found, checked, len(pairs)


def _fp_ids(static: BoardStatic, m: _Measure) -> tuple[tuple[str, ...], tuple[str, ...]]:
    fps: list[Footprint] = sorted({static.footprints[r.fp] for r in m.p.ends}, key=lambda f: f.key)
    return tuple(f.key for f in fps), tuple(f.ref for f in fps)


def _violations(static: BoardStatic, model: CopperModel, m: _Measure) -> list[Violation]:
    pair = m.pair
    ids, refs = _fp_ids(static, m)
    nets = (pair.p, pair.n)
    pins = tuple(
        f"{static.footprints[r.fp].ref}.{static.footprints[r.fp].pads[r.pad].number}" for r in m.p.ends
    )
    out: list[Violation] = []
    base = {"p": pair.p, "n": pair.n}

    limit_u = pair.uncoupled
    worse, tag = (m.unc_p, pair.p) if m.unc_p.length >= m.unc_n.length else (m.unc_n, pair.n)
    if worse.length > limit_u:
        start = model.pad(m.p.ends[0]).center
        out.append(
            Violation(
                RULE_ID,
                ids,
                refs,
                f"{pair.p}/{pair.n}|uncoupled",
                worse.length,
                limit_u,
                "mm",
                worse.at or start,
                cost=_cost(worse.length, limit_u),
                nets=nets,
                pins=pins,
                extra={**base, "check": "uncoupled", "net": tag, "longest": worse.longest},
                limit_ref=pair.unc_ref,
            )
        )

    limit_s = pair.skew
    lp, ln = m.p.route.length, m.n.route.length
    skew = abs(lp - ln)
    if skew > limit_s:
        longer, shorter = (pair.p, pair.n) if lp > ln else (pair.n, pair.p)
        out.append(
            Violation(
                RULE_ID,
                ids,
                refs,
                f"{pair.p}/{pair.n}|skew",
                skew,
                limit_s,
                "mm",
                model.pad(m.p.ends[1]).center,
                cost=_cost(skew, limit_s),
                nets=nets,
                pins=pins,
                extra={**base, "check": "skew", "longer": longer, "shorter": shorter},
                limit_ref=pair.skew_ref,
            )
        )

    vp, vn = m.p.route.vias, m.n.route.vias
    if vp != vn:
        more, fewer = (m.p, m.n) if vp > vn else (m.n, m.p)
        out.append(
            Violation(
                RULE_ID,
                ids,
                refs,
                f"{pair.p}/{pair.n}|via_asym",
                abs(vp - vn),
                0,
                "count",
                more.route.via_points[len(fewer.route.via_points)]
                if len(more.route.via_points) > len(fewer.route.via_points)
                else model.pad(m.p.ends[0]).center,
                cost=float(abs(vp - vn)),
                nets=nets,
                pins=pins,
                extra={**base, "check": "via_asym", "p_vias": vp, "n_vias": vn},
            )
        )
    return out


# --------------------------------------------------------------------------- rule


class DiffCouple:
    id = RULE_ID
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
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
        found, _, pairs = _evaluate(static, placement, routing, intent, ctx)
        if pairs == 0:
            ctx.not_applicable("no differential pairs in the intent or the facts")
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
        """Instances are the checks (uncoupled, skew, via_asym) of every measurable pair."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        pair = f"{e.get('p', '')}/{e.get('n', '')}"
        check = e.get("check")
        if check == "uncoupled":
            return (
                f"{pair} runs uncoupled for {fmt_mm(v.measured)} mm "
                f"(limit {fmt_mm(v.limit or 0)} mm); route the two nets side by side."
            )
        if check == "skew":
            return (
                f"{pair} skew is {fmt_mm(v.measured)} mm ({e.get('longer')} is longer, limit "
                f"{fmt_mm(v.limit or 0)} mm); add a {fmt_mm(v.measured)} mm serpentine to {e.get('shorter')} "
                "near the mismatch."
            )
        return (
            f"{e.get('p')} has {e.get('p_vias')} vias, {e.get('n')} has {e.get('n_vias')}; "
            "use the same number."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        pair = f"{e.get('p', '')}/{e.get('n', '')}"
        check = str(e.get("check", ""))
        if check == "skew":
            return [
                FixAction(
                    "add_tuning",
                    {"net": str(e.get("shorter", "")), "pair": pair, "length_nm": v.measured},
                )
            ]
        if check == "via_asym":
            fewer = (
                str(e.get("p", ""))
                if int(e.get("p_vias", 0)) < int(e.get("n_vias", 0))
                else str(e.get("n", ""))
            )
            return [FixAction("add_via", {"net": fewer, "pair": pair})]
        return [FixAction("reroute_hint", {"pair": pair, "change": check})]


# Shared with the analog pair rules (SYM-DIFF, SENSE-PAIR), which measure two legs the same way.
End = _End


def end_between(
    model: CopperModel, p: str, n: str, nets: frozenset[str], between: tuple[int, int]
) -> tuple[_End | str, _End | str]:
    """End pads of two nets, both measured between the same two footprint rows."""
    return _end(model, p, nets, between), _end(model, n, nets, between)


split_chain = _split
both_ends = _both_ends
all_uncoupled = _all

REGISTRY.register(DiffCouple())
