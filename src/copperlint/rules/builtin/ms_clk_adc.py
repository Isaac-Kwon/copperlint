# ruff: noqa: E501
"""MS-CLK-ADC: the sample clock of a converter is routed short, without vias, away from the analog inputs
and other digital copper, and from one source.

For every approved ``clocks`` entry of kind ``sample`` (declared, or one with a converter clock pin among
its loads), and every load of it, the rule measures the copper link from the source pin
(directly, or through one series resistor) to the load and reports:

* ``length``: the link is longer than ``max_length_mm``;
* ``vias``: the link has more than ``max_vias`` vias;
* ``analog_near``: the clock copper runs within ``min_gap_mm`` (edge to edge, same layer) of a net the intent
  marks analog, for more than ``max_coupled_mm`` (one finding per clock net and analog net);
* ``digital_near``: the same against a digital net of the intent that is not part of the clock;
* ``multiple_sources``: two sources of the intent reach the load's net (a sample clock has one source).

Below ``max_coupled_mm`` the ``analog_near`` check does not judge a run: a clock link and analog net with
coupled length above 0 and at most the allowance is listed as needs simulation (report ``needs_sim``) when it
is within ``sim_margin_ratio`` of the allowance, or when the analog net has an approved ``net_signals``
record that marks it sensitive and the run is at least ``sim_margin_ratio`` of the allowance. The list is
information only: no cost, nothing the solver optimises. The link length and via checks are not coupling and
are never listed.

Since version 3 a needs-simulation item's ``at_mm`` is the start of the longest coupled stretch: where the
clock copper enters the analog net's band. The band has round ends, so the point can sit up to one band radius
before the analog track's end projected onto the clock copper (``NOISE-3W`` gives the projection). Clock tracks
of one layer that meet at a shared end count as one stretch across that vertex. Version 2 gave the first end
of the clock segment that held it. A ``sim_margin_ratio`` above 1 is refused as a bad parameter value instead of being reported with the given
value while 1 was used.

Routed-only: copper does not move with a part, so ``delta_cost`` is zero and the placer holds the rule.
Sources of the qualitative guidance: TI ADC364x data sheet (SBAS886A, layout guidelines: "Traces should be as
short as possible and vias should be avoided where possible"), TI ADC342x / ADC34J2x data sheets (sampling
clock on a side perpendicular to the analog inputs "to minimize coupling between them"), ADI MT-007 (the
clock's jitter adds to the aperture jitter and limits SNR). No source gives a length, via or gap number: all
four numbers are heuristics, set per clock entry from the converter data sheet.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    FixAction,
    InstanceKey,
    KeyKind,
    Limit,
    Param,
    Priority,
    RuleContext,
    SimItem,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _clock as ck
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _needs_sim as ns
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._mixed_copper import Seg, coupled_detail, coupled_length, net_segments
from copperlint.rules.builtin._prox import as_map, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._signal import SignalRec, net_signals
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "MS-CLK-ADC"
CHECKS = ("length", "vias", "analog_near", "digital_near", "multiple_sources")

_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})
PARAMS: Mapping[str, Param] = {
    "max_length_mm": Param(
        25.0,
        "mm",
        "(heuristic) copper length from the clock source to the converter clock pin; the data sheets say "
        "'as short as possible' (TI SBAS886A layout guidelines) and give no number; set the converter's own",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_vias": Param(
        0,
        "count",
        "(heuristic) vias on the clock link; TI SBAS886A: 'vias should be avoided where possible'",
        minimum=0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_gap_mm": Param(
        0.5,
        "mm",
        "(heuristic) edge gap the clock keeps from analog and other digital copper on its layer; TI "
        "ADC3421 / ADC34J2x put the clock pin perpendicular to the analog inputs for the same reason, "
        "without a number" + ns.HEURISTIC_TAIL,
        minimum=0.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "max_coupled_mm": Param(
        1.0,
        "mm",
        "(heuristic) clock length allowed inside the gap before the pair is reported (a pin fan-out or a "
        "short crossing)" + ns.HEURISTIC_TAIL,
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
}


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 1_000_000 else 1_000_000)


def link_keys(clock: str, load_net: str) -> tuple[InstanceKey, ...]:
    """Instance keys the limits of one clock link are resolved with: the clock entry, then the load net.
    Every check of the link (length, vias, the gap to each other net) uses them."""
    return (group_key(f"clocks/{clock}"), net_key(load_net))


def band_nm(ctx: RuleContext, keys: Sequence[InstanceKey], w_a: int, w_b: int) -> int:
    """Capsule diameter below which two segments of widths ``w_a`` and ``w_b`` count as coupled, nm: the edge
    gap ``min_gap_mm`` as a centreline distance."""
    gap = mm_to_nm(float(ctx.limit_for("min_gap_mm", PARAMS, keys).value))
    return 2 * gap + w_a + w_b


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    sim: list[SimItem] | None = None,
) -> tuple[list[Violation], int, int]:
    """Findings, checks made, sample clocks judged; ``sim`` (when given) collects the needs-simulation items."""
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    clocks = [c for c in ck.read_clocks(static, intent, ctx, RULE_ID) if c.kind == "sample"]
    analog = rc.analog_nets(static, intent, ctx)
    digital = mx.net_domains(static, intent, ctx).digital
    claims: dict[str, set[PadRef]] = {}
    for c in clocks:
        for load in c.loads:
            net = static.footprints[load.fp].pads[load.pad].net
            if net is not None:
                claims.setdefault(net, set()).update(c.sources)
    recs: dict[str, SignalRec] = net_signals(static, intent, mx.quiet(ctx)) if sim is not None else {}
    found: list[Violation] = []
    checked = 0
    judged = 0
    for c in clocks:
        links, why = ck.links_of_clock(model, static, c)
        for load, reason in sorted(why.items()):
            ctx.unknown(
                f"{RULE_ID}:{reason}",
                f"clocks/{c.id}: {ck.pin_name(static, load)} is not connected to a source ({reason})",
            )
        for load in c.loads:
            link = links.get(load)
            if link is None:
                continue
            judged += 1
            found.extend(_link_findings(static, model, ctx, c, link, analog, digital, claims, sim, recs))
            checked += len(CHECKS)
    return found, checked, len(clocks)


def _link_findings(
    static: BoardStatic,
    model: Any,
    ctx: RuleContext,
    c: ck.Clock,
    link: ck.Link,
    analog: frozenset[str],
    digital: frozenset[str],
    claims: Mapping[str, set[PadRef]],
    sim: list[SimItem] | None = None,
    recs: Mapping[str, SignalRec] | None = None,
) -> list[Violation]:
    load_net = link.nets[-1]
    keys = list(link_keys(c.id, load_net))
    pin = ck.pin_name(static, link.load)
    ids = (static.footprints[link.load.fp].key,)
    refs = (static.footprints[link.load.fp].ref,)
    at = model.pad(link.load).center
    out: list[Violation] = []

    def add(
        check: str, measured: int, limit: int, unit: str, lim: Limit | None, extra: dict[str, Any]
    ) -> None:
        out.append(
            Violation(
                RULE_ID,
                ids,
                refs,
                f"{c.id}|{pin}|{check}" + (f"|{extra['other']}" if "other" in extra else ""),
                measured,
                limit,
                "mm" if unit == "mm" else "count",
                at,
                cost=_cost(measured, limit) if unit == "mm" else float(measured - limit),
                nets=link.nets + ((extra["other"],) if "other" in extra else ()),
                pins=(pin,),
                extra={"clock": c.id, "check": check, "pin": pin, **extra},
                limit_ref=lim,
            )
        )

    ll = ctx.limit_for("max_length_mm", PARAMS, keys)
    limit = mm_to_nm(float(ll.value))
    if link.route.length > limit:
        add("length", link.route.length, limit, "mm", ll, {})
    lv = ctx.limit_for("max_vias", PARAMS, keys)
    if link.route.vias > int(lv.value):
        add("vias", link.route.vias, int(lv.value), "count", lv, {})
    gap_ref = ctx.limit_for("min_gap_mm", PARAMS, keys)
    lim_ref = ctx.limit_for("max_coupled_mm", PARAMS, keys)
    coupled_limit = mm_to_nm(float(lim_ref.value))
    own = set(link.nets)
    clock_segs: list[Seg] = [s for n in link.nets for s in net_segments(model, n)]

    def diameter(v: Seg, g: Seg) -> int:
        return band_nm(ctx, keys, v.width, g.width)

    for check, nets in (("analog_near", analog), ("digital_near", digital)):
        for other in sorted(n for n in nets if n not in own):
            segs = net_segments(model, other)
            if not segs:
                continue
            total, first = coupled_length(clock_segs, segs, (0,), diameter)
            if sim is not None and check == "analog_near" and 0 < total <= coupled_limit:
                ratio = ctx.limit_for("sim_margin_ratio", PARAMS, keys)
                rec = (recs or {}).get(other)
                why = ns.reasons_of(total, coupled_limit, ns.ratio_pq(ratio.value), rec)
                if why:
                    d = coupled_detail(clock_segs, segs, (0,), diameter)
                    sim.append(
                        ns.item(
                            RULE_ID,
                            f"{c.id}|{pin}|{check}|{other}",
                            other,
                            load_net,
                            [model.layers[i] for i in d.layers],
                            total,
                            coupled_limit,
                            d.gap,
                            (d.widths[1], d.widths[0]),
                            d.at or at,
                            why,
                            rec,
                            f"clocks/{c.id}|{pin}",
                        )
                    )
            if total > coupled_limit:
                out.append(
                    Violation(
                        RULE_ID,
                        ids,
                        refs,
                        f"{c.id}|{pin}|{check}|{other}",
                        total,
                        coupled_limit,
                        "mm",
                        first or at,
                        cost=_cost(total, coupled_limit),
                        nets=(*link.nets, other),
                        pins=(pin,),
                        extra={
                            "clock": c.id,
                            "check": check,
                            "pin": pin,
                            "other": other,
                            "gap_mm": float(gap_ref.value),
                        },
                        limit_ref=lim_ref,
                    )
                )
    srcs = claims.get(load_net, set())
    if len(srcs) > 1:
        names = sorted(ck.pin_name(static, s) for s in srcs)
        add("multiple_sources", len(srcs), 1, "count", None, {"sources": names})
    return out


class MsClkAdc(RoutingOnly):
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 3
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
        found, _, clocks = _evaluate(static, placement, routing, intent, ctx)
        if clocks == 0:
            ctx.not_applicable(
                "no approved clocks entry of kind sample (an entry with a converter clock pin)"
            )
        return found

    def needs_simulation(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[SimItem]:
        out: list[SimItem] = []
        _evaluate(static, placement, routing, intent, ctx, out)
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
        """Instances are the checks of every measurable (clock, converter clock pin) link."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        pin, check = e.get("pin"), e.get("check")
        if check == "length":
            return (
                f"sample clock to {pin} is {fmt_mm(v.measured)} mm of copper (limit {fmt_mm(v.limit or 0)} mm): "
                "move the source nearer the converter or shorten the route."
            )
        if check == "vias":
            return f"sample clock to {pin} uses {v.measured} vias (limit {v.limit}): route it on one layer."
        if check == "multiple_sources":
            return f"{pin} is reached by several clock sources ({', '.join(e.get('sources', []))}): keep one."
        kind = "analog" if check == "analog_near" else "digital"
        return (
            f"sample clock to {pin} runs {fmt_mm(v.measured)} mm within {e.get('gap_mm')} mm of {kind} net "
            f"{e.get('other')} (limit {fmt_mm(v.limit or 0)} mm): move one of them apart."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        if e.get("check") in ("analog_near", "digital_near"):
            return [FixAction("reroute_hint", {"net": str(v.nets[0]), "avoid": str(e.get("other", ""))})]
        return [FixAction("reroute_hint", {"net": str(v.nets[0]), "change": str(e.get("check", ""))})]


REGISTRY.register(MsClkAdc())
