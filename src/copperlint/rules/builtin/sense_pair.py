"""SENSE-PAIR: the two sense lines of a current shunt run as one coupled pair to the amplifier.

For every ``sensor_chains`` entry of kind ``shunt`` the rule measures the copper of the two sense nets from
the shunt to the amplifier (when the entry names both parts, exactly between those two; else between the two
parts the longer net spans), as DIFF-COUPLE measures a differential pair, and reports three checks:

* ``uncoupled``: copper of one line that does not run alongside the other, outside the escape zones at the
  ends, longer than the limit (any pickup then differs between the lines);
* ``skew``: the two copper path lengths differ by more than the limit;
* ``vias``: the two lines together use more vias than the limit (default none).

Where the sense line starts on the shunt pad is KELVIN's question; where the filter parts sit is a
``filters`` entry's (PROX-CRIT). Routed-only: ``delta_cost`` is zero and the placer holds the rule at its
start value.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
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
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.builtin.diff_couple import all_uncoupled as _all
from copperlint.rules.params import group_key, net_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "SENSE-PAIR"
SECTION = "sensor_chains"
CHECKS = ("uncoupled", "skew", "vias")

_KEYS: frozenset[KeyKind] = frozenset({"group", "net"})
_CITES = (
    "the sense traces must be treated as a differential signal pair and routed tightly together with a "
    "direct path to the input pins (TI current-sense amplifier layout guidance); the traces must be one "
    "continuous piece of copper from the sense resistor pad to the amplifier input pad, ideally on one "
    "layer with minimal vias (TI LMP8480 data sheet, Layout Guidelines)"
)

PARAMS: Mapping[str, Param] = {
    "max_uncoupled_mm": Param(
        2.0,
        "mm",
        f"(heuristic) no document gives a number; {_CITES}",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_skew_mm": Param(
        1.0,
        "mm",
        "(heuristic) largest difference of the two sense lines' copper length; same qualitative sources as "
        "max_uncoupled_mm",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_vias": Param(
        0,
        "count",
        "(heuristic) vias in the two sense lines together; the sources ask for minimal vias on one layer",
        minimum=0,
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
        1.5, "mm", "provisional default: fan-out at either end pad is not judged", minimum=0.0
    ),
    "exempt_pad_box": Param(
        False,
        "bool",
        "a sense line inside the bounding box of the shunt's own pads is not judged as uncoupled: the pad "
        "separation of a large shunt (a 2512 body is about 6 mm between its pads) forces the taps apart "
        "there; off by default so the lines are measured from the pad edge as before (a choice, not a "
        "number)",
        keys=_KEYS,
    ),
    "gap_search_mm": Param(
        1.0,
        "mm",
        "provisional default: parallel pieces further apart than this do not enter the pair's median gap",
        minimum=0.0,
    ),
}


class _Empty(RuleState):
    """Routed-only rules keep no placement state."""


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _between(static: BoardStatic, intent: Mapping[str, Any], e: Mapping[str, Any]) -> tuple[int, int] | None:
    """The shunt and amplifier rows when the entry names both: the legs run between those two parts, whatever
    else the sense nets reach (the load side of a shunt net, a connector)."""
    if e.get("shunt") is None or e.get("amp") is None:
        return None
    res = px.Resolver(static, intent)
    a, b = res.row_of_token(str(e["shunt"])), res.row_of_token(str(e["amp"]))
    return None if a is None or b is None or a == b else (a, b)


def _shunt_row(static: BoardStatic, intent: Mapping[str, Any], e: Mapping[str, Any]) -> int | None:
    if e.get("shunt") is None:
        return None
    return px.Resolver(static, intent).row_of_token(str(e["shunt"]))


def _box_escape(
    model: Any, static: BoardStatic, shunt_row: int, route: pp.Route, start_on_shunt: bool
) -> int:
    """Route distance (nm) from the shunt end until the line leaves the bounding box of the shunt's pads."""
    boxes = [model.pad(PadRef(shunt_row, i)).ring.bbox for i in range(len(static.footprints[shunt_row].pads))]
    if not boxes:
        return 0
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)

    def inside(pt: tuple[int, int]) -> bool:
        return x0 <= pt[0] <= x1 and y0 <= pt[1] <= y1

    pieces = route.pieces if start_on_shunt else tuple(reversed(route.pieces))
    run = 0
    for pc in pieces:
        if not (inside(pc.a) and inside(pc.b)):
            break
        run += pc.length
    return run


def _evaluate(
    static: BoardStatic, placement: Placement, routing: Routing, intent: Mapping[str, Any], ctx: RuleContext
) -> tuple[list[Violation], int, int]:
    model = pp.copper_of(ctx, static, placement, routing)
    ctx = with_overrides(ctx, static, intent, PARAMS)
    entries = [e for e in approved(intent, SECTION) if e.get("kind") == "shunt"]
    found: list[Violation] = []
    checked = 0
    gap_tol = pp.frac(float(ctx.param("gap_tol", PARAMS)))
    sin = pp.sin_q30(round(float(ctx.param("angle_tol_deg", PARAMS)) * 1000))
    escape = mm_to_nm(float(ctx.param("escape_mm", PARAMS)))
    search = mm_to_nm(float(ctx.param("gap_search_mm", PARAMS)))
    for e in entries:
        eid = str(e.get("id", ""))
        p, n = str(e.get("p", "")), str(e.get("n", ""))
        legs = _legs.measure_legs(
            model, static, ctx, RULE_ID, f"entry {eid}", p, n, _between(static, intent, e)
        )
        if legs is None:
            continue
        checked += len(CHECKS)
        keys = [group_key(f"{SECTION}/{eid}"), net_key(p), net_key(n)]
        gap_mm = e.get("gap_mm")
        gap = (
            mm_to_nm(float(gap_mm))
            if isinstance(gap_mm, (int, float))
            else pp.weighted_median(pp.parallel_gaps(legs.p.route, legs.n.route, sin, search))
        )
        gap_max = max(int(gap * (1 + gap_tol)), 0) if gap is not None else -1
        esc_s: dict[str, tuple[int, int]] = {p: (escape, escape), n: (escape, escape)}
        shunt_row = _shunt_row(static, intent, e)
        if shunt_row is not None and bool(ctx.limit_for("exempt_pad_box", PARAMS, keys).value):
            for name, leg in ((p, legs.p), (n, legs.n)):
                on_shunt = leg.ends[0].fp == shunt_row
                if not on_shunt and leg.ends[1].fp != shunt_row:
                    continue
                box = _box_escape(model, static, shunt_row, leg.route, on_shunt)
                esc_s[name] = (max(escape, box), escape) if on_shunt else (escape, max(escape, box))
        unc_p = (
            pp.uncoupled(legs.p.route, legs.n.route, gap_max, escape, sin, *esc_s[p])
            if gap is not None
            else _all(legs.p.route, escape, *esc_s[p])
        )
        unc_n = (
            pp.uncoupled(legs.n.route, legs.p.route, gap_max, escape, sin, *esc_s[n])
            if gap is not None
            else _all(legs.n.route, escape, *esc_s[n])
        )
        ids, refs = _legs.end_parts(static, legs)
        pins = _legs.end_pins(static, legs)
        start = model.pad(legs.p.ends[0]).center
        base = {"entry": eid, "p": p, "n": n}

        def add(
            check: str,
            measured: int,
            lim: Limit,
            unit: str,
            at: tuple[int, int],
            extra: Mapping[str, Any],
            ids: tuple[str, ...] = ids,
            refs: tuple[str, ...] = refs,
            pins: tuple[str, ...] = pins,
            p: str = p,
            n: str = n,
            eid: str = eid,
            base: Mapping[str, Any] = base,
        ) -> None:
            limit = mm_to_nm(float(lim.value)) if unit == "mm" else int(lim.value)
            if measured <= limit:
                return
            found.append(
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
                    extra={**base, "check": check, **extra},
                    limit_ref=lim,
                )
            )

        worse, tag = (unc_p, p) if unc_p.length >= unc_n.length else (unc_n, n)
        add(
            "uncoupled",
            worse.length,
            ctx.limit_for("max_uncoupled_mm", PARAMS, keys),
            "mm",
            worse.at or start,
            {"net": tag, "longest": worse.longest},
        )
        lp, ln = legs.p.route.length, legs.n.route.length
        longer, shorter = (p, n) if lp > ln else (n, p)
        add(
            "skew",
            abs(lp - ln),
            ctx.limit_for("max_skew_mm", PARAMS, keys),
            "mm",
            model.pad(legs.p.ends[1]).center,
            {"longer": longer, "shorter": shorter},
        )
        vias = legs.p.route.vias + legs.n.route.vias
        points = legs.p.route.via_points + legs.n.route.via_points
        add(
            "vias",
            vias,
            ctx.limit_for("max_vias", PARAMS, keys),
            "count",
            points[0] if points else start,
            {"p_vias": legs.p.route.vias, "n_vias": legs.n.route.vias},
        )
    return found, checked, len(entries)


class SensePair:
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
            ctx.not_applicable("no approved sensor_chains entry of kind shunt")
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
        _, checked, _ = _evaluate(static, placement, routing, intent, ctx)
        return checked, len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        pair = f"{e.get('p')}/{e.get('n')}"
        check = e.get("check")
        if check == "uncoupled":
            return (
                f"{pair} sense lines run apart for {fmt_mm(v.measured)} mm "
                f"(limit {fmt_mm(v.limit or 0)} mm); "
                "route the two lines side by side from the shunt to the amplifier."
            )
        if check == "skew":
            return f"{pair} sense lines differ by {fmt_mm(v.measured)} mm; route them to the same length."
        return f"{pair} sense lines use {v.measured} vias (limit {v.limit}); keep them on one layer."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        return [
            FixAction(
                "reroute_hint", {"pair": f"{e.get('p')}/{e.get('n')}", "change": str(e.get("check", ""))}
            )
        ]


REGISTRY.register(SensePair())
