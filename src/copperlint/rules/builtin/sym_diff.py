"""SYM-DIFF: the two legs of a differential analog path are built alike.

An analog input pair keeps its common-mode rejection only while both legs see the same stray capacitance,
resistance and pickup. For every ``symmetric_pairs`` entry that names two nets the rule compares the legs'
copper (the same measured routes as DIFF-COUPLE) and reports four checks, one finding each:

* ``length``: the copper path lengths differ by more than the limit;
* ``layers``: the length carried on each copper layer differs (summed, halved) by more than the limit;
* ``width``: the dominant track width (the width that carries most of the length) differs;
* ``vias``: the legs use a different number of vias.

Routed-only. Placement moves do not move copper, so ``delta_cost`` is zero and the placer holds the rule at
its start value. A board without a ``symmetric_pairs`` entry naming nets is not applicable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import CopperModel
from copperlint.core.model import BoardStatic, Placement, Routing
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
from copperlint.rules.builtin import _legs
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, fmt_mm
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "SYM-DIFF"
SECTION = "symmetric_pairs"
CHECKS = ("length", "layers", "width", "vias")

_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})
_CITES = (
    "keep the differential analog input network symmetrical so that parasitics are balanced equally "
    "(Analog Devices, Schematic and Layout Guidelines for High-Speed Data Converters); "
    "maintain symmetry between positive and negative input with matched trace length to minimise phase "
    "imbalance (TI ADC32RF5x data sheet, layout example)"
)

PARAMS: Mapping[str, Param] = {
    "max_length_diff_mm": Param(
        1.0,
        "mm",
        f"(heuristic) no document gives a number; {_CITES}; set the pair's own max_length_diff_mm "
        "from the converter or amplifier data sheet",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_layer_diff_mm": Param(
        1.0,
        "mm",
        "(heuristic) largest difference of the copper length the two legs carry on one layer, summed over "
        "the layers and halved; same qualitative sources as max_length_diff_mm",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_width_diff_mm": Param(
        0.0,
        "mm",
        "legs of one pair use the same track width (the definition of a symmetric pair); the dominant width "
        "is the one that carries most of a leg's length",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


def _dominant_width(route: pp.Route) -> int:
    by: dict[int, int] = {}
    for p in route.pieces:
        by[p.width] = by.get(p.width, 0) + p.length
    if not by:
        return 0
    return max(sorted(by), key=lambda w: by[w])


def _by_layer(route: pp.Route) -> dict[int, int]:
    out: dict[int, int] = {}
    for p in route.pieces:
        out[p.layer] = out.get(p.layer, 0) + p.length
    return out


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    """Findings, checks made and the number of entries."""
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    found: list[Violation] = []
    checked = 0
    entries = [e for e in approved(intent, SECTION) if len(as_list(e.get("nets"))) == 2]
    for e in entries:
        eid = str(e.get("id", ""))
        p, n = (str(x) for x in as_list(e.get("nets")))
        legs = _legs.measure_legs(model, static, ctx, RULE_ID, f"entry {eid}", p, n)
        if legs is None:
            continue
        checked += len(CHECKS)
        keys: list[InstanceKey] = [group_key(f"{SECTION}/{eid}"), net_key(p), net_key(n)]
        found.extend(_violations(static, model, ctx, eid, p, n, legs, keys))
    return found, checked, len(entries)


def _violations(
    static: BoardStatic,
    model: CopperModel,
    ctx: RuleContext,
    eid: str,
    p: str,
    n: str,
    legs: _legs.Legs,
    keys: Sequence[InstanceKey],
) -> list[Violation]:
    ids, refs = _legs.end_parts(static, legs)
    pins = _legs.end_pins(static, legs)
    start = model.pad(legs.p.ends[0]).center
    out: list[Violation] = []

    def make(check: str, measured: int, lim: Limit, unit: str, at: tuple[int, int], **extra: Any) -> None:
        limit = mm_to_nm(float(lim.value)) if unit == "mm" else int(lim.value)
        if measured <= limit:
            return
        out.append(
            Violation(
                RULE_ID,
                ids,
                refs,
                f"{eid}|{check}",
                measured,
                limit,
                "mm" if unit == "mm" else "count",
                at,
                cost=_cost(measured, limit) if unit == "mm" else float(measured - limit),
                nets=(p, n),
                pins=pins,
                extra={"entry": eid, "p": p, "n": n, "check": check, **extra},
                limit_ref=lim,
            )
        )

    lp, ln = legs.p.route.length, legs.n.route.length
    longer, shorter = (p, n) if lp > ln else (n, p)
    make(
        "length",
        abs(lp - ln),
        ctx.limit_for("max_length_diff_mm", PARAMS, keys),
        "mm",
        model.pad(legs.p.ends[1]).center,
        longer=longer,
        shorter=shorter,
    )
    layers_p, layers_n = _by_layer(legs.p.route), _by_layer(legs.n.route)
    spread = sum(abs(layers_p.get(k, 0) - layers_n.get(k, 0)) for k in set(layers_p) | set(layers_n)) // 2
    make("layers", spread, ctx.limit_for("max_layer_diff_mm", PARAMS, keys), "mm", start)
    wp, wn = _dominant_width(legs.p.route), _dominant_width(legs.n.route)
    wide, narrow = (p, n) if wp > wn else (n, p)
    make(
        "width",
        abs(wp - wn),
        ctx.limit_for("max_width_diff_mm", PARAMS, keys),
        "mm",
        start,
        wider=wide,
        narrower=narrow,
    )
    vp, vn = legs.p.route.vias, legs.n.route.vias
    if vp != vn:
        more = legs.p if vp > vn else legs.n
        at = more.route.via_points[min(vp, vn)] if len(more.route.via_points) > min(vp, vn) else start
        out.append(
            Violation(
                RULE_ID,
                ids,
                refs,
                f"{eid}|vias",
                abs(vp - vn),
                0,
                "count",
                at,
                cost=float(abs(vp - vn)),
                nets=(p, n),
                pins=pins,
                extra={"entry": eid, "p": p, "n": n, "check": "vias", "p_vias": vp, "n_vias": vn},
            )
        )
    return out


class SymDiff:
    id = RULE_ID
    holds_routing = True  # delta_cost holds copper-dependent findings at their start value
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
        found, _, entries = _evaluate(static, placement, routing, intent, ctx)
        if entries == 0:
            ctx.not_applicable("no approved symmetric_pairs entry names two nets")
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
        """Instances are the checks (length, layers, width, vias) of every measurable entry."""
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        pair = f"{e.get('p')}/{e.get('n')}"
        check = e.get("check")
        lim = fmt_mm(v.limit or 0)
        if check == "length":
            return (
                f"{pair}: the legs differ by {fmt_mm(v.measured)} mm ({e.get('longer')} is longer, limit "
                f"{lim} mm); lengthen {e.get('shorter')} or shorten {e.get('longer')}."
            )
        if check == "layers":
            return (
                f"{pair}: the legs run on different layers for {fmt_mm(v.measured)} mm "
                f"(limit {lim} mm); route both on the same layers."
            )
        if check == "width":
            return (
                f"{pair}: {e.get('wider')} is wider than {e.get('narrower')} "
                f"by {fmt_mm(v.measured)} mm; use one width."
            )
        return (
            f"{e.get('p')} has {e.get('p_vias')} vias, {e.get('n')} has {e.get('n_vias')}; "
            "use the same number."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        return [
            FixAction(
                "reroute_hint",
                {"pair": f"{e.get('p')}/{e.get('n')}", "change": str(e.get("check", ""))},
            )
        ]


REGISTRY.register(SymDiff())
