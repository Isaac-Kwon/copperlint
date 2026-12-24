"""MS-DIG-AWAY: digital and clock copper does not run alongside the analog inputs and the reference of a
converter.

Victims are the nets of the analog and reference pins of each ``data_converters`` entry and the nets of each
``references`` entry (its output and the converter pins it feeds). Aggressors are the digital nets of the
approved intent (converter digital and clock pins, ``net_classes`` of kind clock / high_speed, digital
partitions). For every (victim, aggressor) pair on the same layer the rule adds up the length of victim
track centreline that lies closer than ``spacing_w`` track widths (centre to centre, widths of the two
tracks, the wider one counts) to the aggressor's copper. The pair is one finding when that length is more
than ``max_coupled_mm``. A short crossing at a right angle stays below the limit; parallel runs do not.

Below the allowance the rule does not judge a run: a pair with coupled length above 0 and at most the
allowance is listed as needs simulation (report ``needs_sim``) when it is within ``sim_margin_ratio`` of the
allowance, or when the victim net has an approved ``net_signals`` record that marks it sensitive and the run
is at least ``sim_margin_ratio`` of the allowance. The list is information only: no cost, nothing the solver
optimises. Whether such a run is good enough is a circuit-simulation question.

Since version 3 a needs-simulation item's ``at_mm`` is the start of the longest coupled stretch: where the
victim copper enters the aggressor band. The band has round ends, so the point can sit up to one band radius
before the aggressor's end projected onto the victim (``NOISE-3W`` gives the projection). Victim tracks of one
layer that meet at a shared end count as one stretch across that vertex. Version 2 gave the first end of the
victim segment that held it. A ``sim_margin_ratio`` above 1 is refused as a bad parameter value instead of
being reported with the given value while 1 was used.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    FixAction,
    InstanceKey,
    KeyKind,
    Param,
    Priority,
    RuleContext,
    SimItem,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _needs_sim as ns
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._mixed_copper import Seg, coupled_detail, coupled_length, net_segments
from copperlint.rules.builtin._prox import as_map, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.builtin._signal import SignalRec, net_signals
from copperlint.rules.params import net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "MS-DIG-AWAY"

_KEYS: frozenset[KeyKind] = frozenset({"net"})
PARAMS: Mapping[str, Param] = {
    "spacing_w": Param(
        3.0,
        "ratio",
        "(heuristic) centre-to-centre spacing in track widths, the 3W rule of thumb (secondary "
        "source: Altium "
        "crosstalk article, 'The goal is to minimize magnetic flux between traces'); ADI MT-031 and "
        "TI ADS131E0x "
        "(SBAS561C 12.1) say only 'route digital lines away from analog lines'" + ns.HEURISTIC_TAIL,
        minimum=1.0,
        keys=_KEYS,
        stricter="higher",
    ),
    "max_coupled_mm": Param(
        5.0,
        "mm",
        "(heuristic) analog track length allowed inside the spacing before the pair is reported"
        + ns.HEURISTIC_TAIL,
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


def pair_keys(victim: str, aggressor: str) -> tuple[InstanceKey, ...]:
    """Instance keys the limits of one (victim, aggressor) pair are resolved with, most specific first."""
    return (net_key(victim), net_key(aggressor))


def band_nm(ctx: RuleContext, keys: Sequence[InstanceKey], w_a: int, w_b: int) -> int:
    """Capsule diameter below which two segments of widths ``w_a`` and ``w_b`` count as coupled, nm."""
    k = float(ctx.limit_for("spacing_w", PARAMS, keys).value)
    return round(2 * k * max(w_a, w_b))


def _evaluate(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    sim: list[SimItem] | None = None,
) -> tuple[list[Violation], int, int]:
    """Findings, pairs checked, aggressor nets; ``sim`` (when given) collects the needs-simulation items."""
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    victims = mx.victim_nets(static, intent, ctx)
    domains = mx.net_domains(static, intent, ctx)
    aggressors = sorted(n for n in domains.digital if n not in victims)
    found: list[Violation] = []
    if not victims or not aggressors:
        return found, len(victims), len(aggressors)
    recs: dict[str, SignalRec] = net_signals(static, intent, mx.quiet(ctx)) if sim is not None else {}
    vsegs: dict[str, list[Seg]] = {n: net_segments(model, n) for n in victims}
    asegs: dict[str, list[Seg]] = {n: net_segments(model, n) for n in aggressors}
    for vn in victims:
        if not any(not s.via for s in vsegs[vn]):
            continue
        for an in aggressors:
            if not asegs[an]:
                continue
            keys = pair_keys(vn, an)
            space = ctx.limit_for("spacing_w", PARAMS, keys)
            lim_ref = ctx.limit_for("max_coupled_mm", PARAMS, keys)
            k = float(space.value)
            limit = mm_to_nm(float(lim_ref.value))

            def diameter(v: Seg, g: Seg, keys: Sequence[InstanceKey] = keys) -> int:
                return band_nm(ctx, keys, v.width, g.width)

            total, first = coupled_length(vsegs[vn], asegs[an], (0,), diameter)
            if total <= limit or first is None:
                if sim is not None and 0 < total <= limit:
                    ratio = ctx.limit_for("sim_margin_ratio", PARAMS, keys)
                    rec = recs.get(vn)
                    why = ns.reasons_of(total, limit, ns.ratio_pq(ratio.value), rec)
                    if why:
                        c = coupled_detail(vsegs[vn], asegs[an], (0,), diameter)
                        sim.append(
                            ns.item(
                                RULE_ID,
                                f"{vn}|{an}",
                                vn,
                                an,
                                [model.layers[i] for i in c.layers],
                                total,
                                limit,
                                c.gap,
                                c.widths,
                                c.at or (0, 0),
                                why,
                                rec,
                            )
                        )
                continue
            found.append(
                Violation(
                    RULE_ID,
                    (),
                    (),
                    f"{vn}|{an}",
                    total,
                    limit,
                    "mm",
                    first,
                    cost=_cost(total, limit),
                    nets=(vn, an),
                    extra={"victim": vn, "aggressor": an, "spacing_w": k, "entries": list(victims[vn])},
                    limit_ref=lim_ref,
                )
            )
    return found, len(victims) * len(aggressors), len(aggressors)


class MsDigAway(RoutingOnly):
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
        found, pairs, aggressors = _evaluate(static, placement, routing, intent, ctx)
        if pairs == 0 or aggressors == 0:
            ctx.not_applicable(
                "needs approved data_converters or references entries and at least one digital net "
                "in the intent"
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
        """Instances are the (victim, aggressor) net pairs."""
        _, pairs, _ = _evaluate(static, placement, routing, intent, ctx)
        return pairs, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        spacing = float(e.get("spacing_w", 0))
        return (
            f"{e.get('victim')} runs {fmt_mm(v.measured)} mm within {spacing:.1f} track widths "
            f"of {e.get('aggressor')} (limit {fmt_mm(v.limit or 0)} mm): "
            "move one of them apart or cross at a right angle."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = as_map(v.extra)
        return [
            FixAction("reroute_hint", {"net": str(e.get("aggressor", "")), "avoid": str(e.get("victim", ""))})
        ]


REGISTRY.register(MsDigAway())
