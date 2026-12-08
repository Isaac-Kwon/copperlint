# ruff: noqa: E501
"""CLK-FANOUT: a clock that feeds several receivers is distributed as a star of equal paths, not a daisy
chain, and long lines are source-terminated.

For every approved ``clocks`` entry with a routed link from a source to each load the rule reports:

* ``skew``: the entry is ``matched`` (its loads are sampled synchronously, for example several converters)
  and the copper lengths of the links to its loads differ by more than ``max_skew_mm``. Lengths are measured
  from the source that reaches the load, so the outputs of a buffer are compared by their routes, not by the
  buffer's own output skew;
* ``daisy``: a load's copper path from the source passes through the pad of another load of the entry on the
  same net while the entry's topology is not ``daisy`` (the second receiver sees the first one's stub and
  the delay differs per receiver);
* ``series_termination``: the link is longer than ``term_mm_per_ns`` times the entry's ``rise_time_ns`` and
  has no series part. Judged only when the entry gives its rise time; without it the rule lists an unknown
  when a link is long enough for the question to matter at one nanosecond.

Source: TI SBAA520A, "Clock Signal", section 2.1 (single clock buffer): equal path lengths from the buffer to
every ADC to minimise sampling skew, 60 ps/cm propagation delay on microstrip, star with at most four ADCs and
5 cm paths; "short clock trace lengths of no more than 5cm/ns of signal rise time generally do not need a
source-termination series resistor. If this clock length is exceeded, source-terminate the clock trace with
a series resistor". ADI gives about 6 ps per mm for the same conversion. The skew limit is a heuristic: 5 ps
(0.8 mm at 6 ps/mm); set the entry's own from the converter's aperture or sampling-skew budget.

Routed-only: ``delta_cost`` is zero and the placer holds the rule.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, KeyKind, Param, Priority, RuleContext, Tier, Violation
from copperlint.rules.builtin import _clock as ck
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._prox import as_map, fmt_mm
from copperlint.rules.builtin._routing_only import RoutingOnly
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "CLK-FANOUT"
CHECKS = ("skew", "daisy", "series_termination")
MIN_UNKNOWN_RISE_MM = 50_000_000
"""Without a rise time, a link past 50 mm (the limit at one nanosecond) makes the missing input an unknown."""

_KEYS: frozenset[KeyKind] = frozenset({"group"})
PARAMS: Mapping[str, Param] = {
    "max_skew_mm": Param(
        0.8,
        "mm",
        "(heuristic) largest difference of the copper lengths from the source to the loads of a matched "
        "entry: 5 ps at 6 ps/mm (ADI rule of thumb; TI SBAA520A gives 60 ps/cm on microstrip); the "
        "converter's own sampling-skew budget replaces it",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "term_mm_per_ns": Param(
        50.0,
        "mm",
        "TI SBAA520A section 2: a clock trace of no more than 5 cm per ns of rise time needs no source "
        "termination series resistor; longer ones do",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 1_000_000 else 1_000_000)


def _daisy(model: CopperModel, static: BoardStatic, link: ck.Link, loads: Sequence[PadRef]) -> PadRef | None:
    """Another load whose pad the link's copper path passes through, on the link's source net."""
    if link.series or len(link.nets) != 1:
        return None
    graph = model.net(link.nets[0])
    path = graph.shortest_path(link.source, link.load)
    if path is None:
        return None
    on_path = set(path.nodes)
    for other in loads:
        if other == link.load or static.footprints[other.fp].pads[other.pad].net != link.nets[0]:
            continue
        mine = set(graph.nodes_of(other))
        if mine and mine <= on_path and set(graph.nodes_of(link.load)).isdisjoint(mine):
            return other
    return None


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    found: list[Violation] = []
    checked = 0
    clocks = ck.read_clocks(static, intent, ctx, RULE_ID)
    for c in clocks:
        links, why = ck.links_of_clock(model, static, c)
        for load, reason in sorted(why.items()):
            ctx.unknown(
                f"{RULE_ID}:{reason}",
                f"clocks/{c.id}: {ck.pin_name(static, load)} is not connected to a source ({reason})",
            )
        if not links:
            continue
        keys = [group_key(f"clocks/{c.id}")]
        ordered = [links[x] for x in c.loads if x in links]
        ids = tuple(sorted({static.footprints[lk.load.fp].key for lk in ordered}))
        refs = tuple(sorted({static.footprints[lk.load.fp].ref for lk in ordered}))
        if len(ordered) >= 2 and c.matched:
            checked += 1
            lim = ctx.limit_for("max_skew_mm", PARAMS, keys)
            limit = mm_to_nm(float(lim.value))
            short = min(ordered, key=lambda lk: (lk.route.length, lk.load))
            long = max(ordered, key=lambda lk: (lk.route.length, lk.load))
            spread = long.route.length - short.route.length
            if spread > limit:
                found.append(
                    Violation(
                        RULE_ID,
                        ids,
                        refs,
                        f"{c.id}|skew",
                        spread,
                        limit,
                        "mm",
                        model.pad(long.load).center,
                        cost=_cost(spread, limit),
                        nets=tuple(sorted({n for lk in ordered for n in lk.nets})),
                        pins=(ck.pin_name(static, short.load), ck.pin_name(static, long.load)),
                        extra={
                            "clock": c.id,
                            "check": "skew",
                            "shortest": ck.pin_name(static, short.load),
                            "longest": ck.pin_name(static, long.load),
                        },
                        limit_ref=lim,
                    )
                )
        if len(ordered) >= 2 and c.topology != "daisy":
            for lk in ordered:
                checked += 1
                other = _daisy(model, static, lk, c.loads)
                if other is None:
                    continue
                fp = static.footprints[lk.load.fp]
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{c.id}|{ck.pin_name(static, lk.load)}|daisy",
                        1,
                        0,
                        "count",
                        model.pad(lk.load).center,
                        cost=1.0,
                        nets=lk.nets,
                        pins=(ck.pin_name(static, lk.load), ck.pin_name(static, other)),
                        extra={
                            "clock": c.id,
                            "check": "daisy",
                            "load": ck.pin_name(static, lk.load),
                            "through": ck.pin_name(static, other),
                        },
                    )
                )
        longest = max(lk.route.length for lk in ordered)
        if c.rise_time_ns is None:
            if longest > MIN_UNKNOWN_RISE_MM:
                ctx.unknown(
                    f"{RULE_ID}:rise_time_missing",
                    f"clocks/{c.id}: a link is {fmt_mm(longest)} mm; give rise_time_ns to judge termination",
                )
            continue
        lim = ctx.limit_for("term_mm_per_ns", PARAMS, keys)
        limit = round(mm_to_nm(float(lim.value)) * c.rise_time_ns)
        for lk in ordered:
            checked += 1
            if lk.route.length > limit and not lk.series:
                fp = static.footprints[lk.load.fp]
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key,),
                        (fp.ref,),
                        f"{c.id}|{ck.pin_name(static, lk.load)}|series_termination",
                        lk.route.length,
                        limit,
                        "mm",
                        model.pad(lk.load).center,
                        cost=_cost(lk.route.length, limit),
                        nets=lk.nets,
                        pins=(ck.pin_name(static, lk.load),),
                        extra={
                            "clock": c.id,
                            "check": "series_termination",
                            "load": ck.pin_name(static, lk.load),
                            "rise_time_ns": c.rise_time_ns,
                        },
                        limit_ref=lim,
                    )
                )
    return found, checked, len(clocks)


class ClkFanout(RoutingOnly):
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
        found, _, clocks = _evaluate(static, placement, routing, intent, ctx)
        if clocks == 0:
            ctx.not_applicable("no approved clocks entry")
        return found

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        check = e.get("check")
        if check == "skew":
            return (
                f"clock {e.get('clock')}: the path to {e.get('longest')} is {fmt_mm(v.measured)} mm longer than "
                f"to {e.get('shortest')} (limit {fmt_mm(v.limit or 0)} mm): equalise the lengths from the source."
            )
        if check == "daisy":
            return (
                f"clock {e.get('clock')}: the path to {e.get('load')} runs through {e.get('through')}: "
                "branch each receiver from the source (star), or declare topology daisy."
            )
        return (
            f"clock {e.get('clock')}: the link to {e.get('load')} is {fmt_mm(v.measured)} mm at "
            f"{e.get('rise_time_ns')} ns rise time (limit {fmt_mm(v.limit or 0)} mm): add a series resistor at the source."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [
            FixAction(
                "reroute_hint",
                {"net": v.nets[0] if v.nets else "", "change": str(as_map(v.extra).get("check", ""))},
            )
        ]


REGISTRY.register(ClkFanout())
