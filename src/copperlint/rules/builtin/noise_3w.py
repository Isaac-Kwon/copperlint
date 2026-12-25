# ruff: noqa: E501
"""NOISE-3W: an aggressor and a victim do not run side by side closer than three track widths.

Crosstalk between two tracks grows with the length they run parallel and falls with the spacing between
them. For every aggressor net and every victim net the rule takes, per copper layer, the track pieces
(tracks and the chords of arcs) that run parallel (heading within 10 degrees) and overlap along their
axis, and measures how much of the aggressor's length lies closer than ``spacing_w`` times the wider of the
two track widths, centre to centre (the 3W rule). One finding per (aggressor, victim, layer) whose
parallel length below that spacing exceeds ``max_parallel_mm``; it reports the length and the smallest
spacing. Cost is ``(length - limit) / limit`` of the finding; the sum over findings is the rule's cost.

* Aggressors: nets of an intent net class of kind ``high_speed`` or ``clock``, nets with a fast-signal name
  (clock, SPI, USB, Ethernet and the like, as RET-VIA reads them) and the ``switch_nets`` of the approved
  ``regulators`` entries.
* Victims (parameter ``victims``): ``sensitive`` (default) judges the sensitive set of the switching
  regulator rules: analog nets of the mixed-signal sections, nets of a ``sensitive`` or ``analog`` class and
  each regulator's feedback and ``sensitive_nets``. ``all_signal`` judges every signal net.
* Never judged: a net against itself and the two nets of one differential pair (intent ``diff_pairs`` or
  the facts' pair candidates), which run together by design. Ground and plane nets are not victims.

Below the allowance the rule does not judge a run: a (aggressor, victim, layer) with parallel length above 0
and at most ``max_parallel_mm`` is listed as needs simulation (report ``needs_sim``) when it is within
``sim_margin_ratio`` of the allowance, or when the victim net has an approved ``net_signals`` record that
marks it sensitive and the run is at least ``sim_margin_ratio`` of the allowance. The list is information
only: no cost, nothing the solver optimises. Whether such a run is good enough is a circuit-simulation
question.

Since version 3 a ``sim_margin_ratio`` above 1 is refused as a bad parameter value; version 2 reported it as
applied with the given value while 1 was used. Findings and listed runs are otherwise unchanged.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero.

Not judged yet: tracks on different layers (broadside coupling over a thin dielectric), pours, pads, and
vias; the 3W factor does not follow the dielectric height (3H) or the stack-up.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import isqrt
from typing import Any

from copperlint.copper import CopperModel
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    FixAction,
    InstanceKey,
    KeyKind,
    Limit,
    Param,
    RuleContext,
    SimItem,
    Violation,
)
from copperlint.rules.builtin import _needs_sim as ns
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._mixed import quiet
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.builtin._return_common import net_kinds, plane_nets, scope_nets
from copperlint.rules.builtin._signal import SignalRec, net_signals
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "NOISE-3W"
_KEYS: frozenset[KeyKind] = frozenset({"net"})
ANGLE_MDEG = 10_000
"""Pieces whose headings differ by at most this are parallel (heuristic, see ``spacing_w``)."""

PARAMS: Mapping[str, Param] = {
    "spacing_w": Param(
        3.0,
        "ratio",
        "(heuristic) the 3W rule of thumb: centre-to-centre spacing of at least three widths of the wider "
        "track keeps most of the coupling away; the catalogue notes list 3W / 3H / 5W by class as partly "
        "verified, so no single source fixes the factor; raise it for a fast edge or a very small victim "
        "signal" + ns.HEURISTIC_TAIL,
        minimum=0.5,
        keys=_KEYS,
        stricter="higher",
    ),
    "max_parallel_mm": Param(
        5.0,
        "mm",
        "(heuristic) parallel run below the spacing that is still tolerated; coupled noise scales with the "
        "coupled length, and a short run past a pin or a via fan-out is not a crosstalk path; no standard "
        "gives a length, set it from the edge rate and the victim's tolerance" + ns.HEURISTIC_TAIL,
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "sim_margin_ratio": Param(
        0.2,
        "ratio",
        ns.RATIO_SOURCE,
        minimum=0.0,
        maximum=1.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "victims": Param(
        "sensitive",
        "none",
        "the set of nets judged as victims: sensitive (analog, sensitive-class, regulator feedback nets) or "
        "all_signal (every signal net)",
        choices=("sensitive", "all_signal"),
    ),
}


@dataclass(frozen=True, slots=True)
class _Hit:
    """The parallel stretch of one (aggressor, victim, layer): length below the spacing, smallest spacing."""

    length: int
    spacing: int
    at: tuple[int, int]
    pieces: int
    widths: tuple[int, int] = (0, 0)
    """Widths of the aggressor piece and the victim piece at the smallest spacing."""


def _cost(length: int, limit: int) -> float:
    return max(0, length - limit) / max(limit, 1)


def _pairs_of(intent: Mapping[str, Any], ctx: RuleContext) -> frozenset[frozenset[str]]:
    """Net pairs that belong to one differential pair: the approved ``diff_pairs`` and the facts' candidates."""
    out: set[frozenset[str]] = set()
    for e in approved(intent, "diff_pairs"):
        p, n = str(e.get("p", "")), str(e.get("n", ""))
        if p and n:
            out.add(frozenset((p, n)))
    for c in as_list(ctx.facts.get("diff_pair_candidates")):
        p, n = str(as_map(c).get("p", "")), str(as_map(c).get("n", ""))
        if p and n:
            out.add(frozenset((p, n)))
    return frozenset(out)


def _aggressors(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, plane: frozenset[str]
) -> list[str]:
    found: set[str] = set(scope_nets(static, intent, ctx, plane, "fast"))
    for reg in sw.read_regulators(static, intent, quiet(ctx), RULE_ID):
        found.update(reg.switch_nets)
    return sorted(found - plane)


def _victims(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, plane: frozenset[str], mode: str
) -> list[str]:
    q = quiet(ctx)
    if mode == "all_signal":
        return sorted(n for n, k in net_kinds(ctx).items() if k == "signal" and n not in plane)
    found: set[str] = set(sw.board_sensitive_nets(static, intent, q))
    for reg in sw.read_regulators(static, intent, q, RULE_ID):
        found.update(sw.sensitive_nets(static, intent, q, reg))
    kinds = net_kinds(ctx)
    return sorted(n for n in found if n not in plane and kinds.get(n) != "ground")


def _pieces(model: CopperModel, net: str) -> dict[int, list[pp.Piece]]:
    """Straight pieces of the net's tracks and arc chords per copper layer index."""
    out: dict[int, list[pp.Piece]] = {}
    routing = model.routing
    for i in model.net_tracks(net):
        t = routing.tracks[i]
        layer = model.layer_of(t.layer)
        if layer is None:
            continue
        ln = isqrt((t.end[0] - t.start[0]) ** 2 + (t.end[1] - t.start[1]) ** 2)
        if ln > 0:
            out.setdefault(layer, []).append(pp.Piece(t.start, t.end, layer, t.width, ln, 0, f"t{i}"))
    for i in model.net_arcs(net):
        a = routing.arcs[i]
        layer = model.layer_of(a.layer)
        if layer is None:
            continue
        pts = model.arc_points(i)
        for k in range(len(pts) - 1):
            ln = isqrt((pts[k + 1][0] - pts[k][0]) ** 2 + (pts[k + 1][1] - pts[k][1]) ** 2)
            if ln > 0:
                out.setdefault(layer, []).append(pp.Piece(pts[k], pts[k + 1], layer, a.width, ln, 0, f"a{i}"))
    return out


def _offset(p: pp.Piece, q: pp.Piece, t: Fraction) -> int:
    """Distance from the point ``t`` along ``p`` to the line of ``q``, nm rounded down."""
    px = p.a[0] + t * (p.b[0] - p.a[0])
    py = p.a[1] + t * (p.b[1] - p.a[1])
    dqx, dqy = q.b[0] - q.a[0], q.b[1] - q.a[1]
    cross = abs(dqx * (py - q.a[1]) - dqy * (px - q.a[0]))
    norm = isqrt(dqx * dqx + dqy * dqy)
    return int(cross / norm) if norm else 0


def _centre_limit(factor: Fraction, w: int) -> int:
    limit = (factor.numerator * w) // factor.denominator
    if (factor.numerator * w) % factor.denominator == 0:
        limit -= 1  # closer than, not at: a spacing of exactly three widths passes
    return limit


def pair_keys(victim: str, aggressor: str) -> tuple[InstanceKey, ...]:
    """Instance keys the limits of one (victim, aggressor) pair are resolved with, most specific first."""
    return (net_key(victim), net_key(aggressor))


def band_nm(ctx: RuleContext, keys: Sequence[InstanceKey], w_a: int, w_b: int) -> int:
    """Centre-to-centre distance below which (strict) two pieces of widths ``w_a`` and ``w_b`` count as
    coupled, nm."""
    factor = pp.frac(float(ctx.limit_for("spacing_w", PARAMS, keys).value))
    return _centre_limit(factor, max(w_a, w_b))


def _measure(
    a_pieces: list[pp.Piece],
    v_pieces: list[pp.Piece],
    band: Callable[[int, int], int],
    sin: int,
) -> _Hit | None:
    """Parallel length of the aggressor pieces that lies closer than ``band`` (the spacing_w band) to a
    victim piece, with the smallest centre spacing there. Overlaps of one aggressor piece with several
    victim pieces are merged, so no length counts twice."""
    total = Fraction(0)
    best: int | None = None
    best_widths = (0, 0)
    where: tuple[int, int] | None = None
    longest = Fraction(0)
    count = 0
    for p in a_pieces:
        spans: list[tuple[Fraction, Fraction]] = []
        for q in v_pieces:
            limit = band(p.width, q.width)
            gap_max = limit - (p.width + q.width) // 2
            if gap_max < 0:
                continue
            iv = pp.coupled_interval(p, q, gap_max, sin)
            if iv is None:
                continue
            spans.append(iv)
            for t in iv:
                d = _offset(p, q, t)
                if best is None or d < best:
                    best = d
                    best_widths = (p.width, q.width)
        if not spans:
            continue
        count += 1
        spans.sort()
        cur_lo, cur_hi = spans[0]
        merged: list[tuple[Fraction, Fraction]] = []
        for lo, hi in spans[1:]:
            if lo <= cur_hi:
                cur_hi = max(cur_hi, hi)
            else:
                merged.append((cur_lo, cur_hi))
                cur_lo, cur_hi = lo, hi
        merged.append((cur_lo, cur_hi))
        for lo, hi in merged:
            ln = (hi - lo) * p.length
            total += ln
            if ln > longest:
                longest = ln
                where = (
                    p.a[0] + round(lo * (p.b[0] - p.a[0])),
                    p.a[1] + round(lo * (p.b[1] - p.a[1])),
                )
    if where is None or best is None:
        return None
    return _Hit(round(total), best, where, count, best_widths)


class Noise3W(sw.RoutedRule):
    id = RULE_ID
    version = 3
    params: Mapping[str, Param] = PARAMS
    not_applicable_reason = "no aggressor net (a high_speed or clock net class, a clock or fast-signal name, a regulator switch node) or no victim net (analog nets, a sensitive net class, regulator feedback nets)"

    def needs_simulation(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[SimItem]:
        out: list[SimItem] = []
        self.evaluate(static, placement, routing, intent, ctx, out)
        return out

    def evaluate(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        sim: list[SimItem] | None = None,
    ) -> tuple[list[Violation], int, int]:
        model = pp.copper_of(ctx, static, placement, routing)
        ctx = with_overrides(ctx, static, intent, PARAMS)
        plane = plane_nets(ctx, static)
        aggs = _aggressors(static, intent, ctx, plane)
        vics = _victims(static, intent, ctx, plane, str(ctx.param("victims", PARAMS)))
        if not aggs or not vics:
            return [], 0, 0
        mates = _pairs_of(intent, ctx)
        recs: dict[str, SignalRec] = net_signals(static, intent, quiet(ctx)) if sim is not None else {}
        sin = pp.sin_q30(ANGLE_MDEG)
        pieces: dict[str, dict[int, list[pp.Piece]]] = {}

        def of(net: str) -> dict[int, list[pp.Piece]]:
            if net not in pieces:
                pieces[net] = _pieces(model, net)
            return pieces[net]

        found: list[Violation] = []
        checked = 0
        done: set[frozenset[str]] = set()
        for agg in aggs:
            for vic in vics:
                pair = frozenset((agg, vic))
                if agg == vic or pair in mates or pair in done:
                    continue
                done.add(pair)
                a_layers, v_layers = of(agg), of(vic)
                keys: list[InstanceKey] = list(pair_keys(vic, agg))
                w_ref = ctx.limit_for("spacing_w", PARAMS, keys)
                l_ref = ctx.limit_for("max_parallel_mm", PARAMS, keys)
                limit = mm_to_nm(float(l_ref.value))
                factor = pp.frac(float(w_ref.value))
                memo: dict[tuple[int, int], int] = {}

                def pair_band(
                    wa: int, wb: int, keys: list[InstanceKey] = keys, memo: dict[tuple[int, int], int] = memo
                ) -> int:
                    if (wa, wb) not in memo:
                        memo[(wa, wb)] = band_nm(ctx, keys, wa, wb)
                    return memo[(wa, wb)]

                for layer in sorted(set(a_layers) & set(v_layers)):
                    checked += 1
                    hit = _measure(a_layers[layer], v_layers[layer], pair_band, sin)
                    if hit is not None and hit.length <= limit:
                        if sim is not None:
                            ratio = ctx.limit_for("sim_margin_ratio", PARAMS, keys)
                            rec = recs.get(vic)
                            why = ns.reasons_of(hit.length, limit, ns.ratio_pq(ratio.value), rec)
                            if why:
                                gap = max(0, hit.spacing - (hit.widths[0] + hit.widths[1]) // 2)
                                lname = model.layers[layer]
                                sim.append(
                                    ns.item(
                                        RULE_ID,
                                        f"{agg}|{vic}|{lname}",
                                        vic,
                                        agg,
                                        [lname],
                                        hit.length,
                                        limit,
                                        gap,
                                        (hit.widths[1], hit.widths[0]),
                                        hit.at,
                                        why,
                                        rec,
                                    )
                                )
                        continue
                    if hit is None:
                        continue
                    found.append(_violation(model, agg, vic, layer, hit, limit, factor, l_ref, w_ref))
        found.sort(key=lambda v: v.discriminator)
        return found, checked, 1

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e.get('aggressor')} runs {fmt_mm(v.measured)} mm beside {e.get('victim')} on {e.get('layer')} "
            f"at {fmt_mm(int(e.get('spacing', 0)))} mm centre to centre, under {e.get('spacing_w'):g} track widths "
            f"(allowed {fmt_mm(v.limit or 0)} mm); spread the two nets apart or reroute one of them."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction("reroute_hint", {"net": str(v.extra.get("victim", "")), "change": "spacing"}),
        ]


def _violation(
    model: CopperModel,
    agg: str,
    vic: str,
    layer: int,
    hit: _Hit,
    limit: int,
    factor: Fraction,
    l_ref: Limit,
    w_ref: Limit,
) -> Violation:
    lname = model.layers[layer]
    last = len(model.layers) - 1
    return Violation(
        RULE_ID,
        (),
        (),
        f"{agg}|{vic}|{lname}",
        hit.length,
        limit,
        "mm",
        hit.at,
        cost=_cost(hit.length, limit),
        side="top" if layer == 0 else "bottom" if layer == last else None,  # type: ignore[arg-type]
        nets=(agg, vic),
        extra={
            "aggressor": agg,
            "victim": vic,
            "layer": lname,
            "spacing": hit.spacing,
            "spacing_w": float(factor),
            "pieces": hit.pieces,
        },
        limit_ref=l_ref if l_ref.layer != "default" or w_ref.layer == "default" else w_ref,
    )


REGISTRY.register(Noise3W())
