# ruff: noqa: E501
"""HV-SPACE: copper of nets at different DC voltages keeps the IPC-2221B spacing for the voltage between them.

This is IPC-2221B functional spacing for non-safety DC domains. It is NOT safety creepage or clearance
(IEC 62368-1 / IEC 60664-1): mains, isolation barriers and anything a person can touch need those tables.

For every pair of nets with a known working voltage the rule takes the difference and looks up the smallest
spacing in IPC-2221B Table 6-1: table B1 on internal layers, B2 on external layers (uncoated), or A5 / B4
there under a conformal / polymer coating (parameter ``coating``). It then measures, per copper layer, the
smallest edge-to-edge clearance between the two nets' copper and reports each (net pair, layer) below the
requirement, with the table and band. Two pads of one footprint are not compared (the package fixes that
spacing). A net's voltage is the approved net class ``voltage_v``, else the voltage in a power net's name,
else 0 for a ground net; a net with none is not judged. A pair whose requirement is not above the fab
profile's smallest clearance is left to the ordinary clearance check.

Without routed copper only pads are measured (they move with the parts, so ``delta_cost`` is exact); with
tracks, vias or pours the copper of the nets is measured too and ``delta_cost`` holds at the start value.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, Ring
from copperlint.copper.model import _SWAP  # pyright: ignore[reportPrivateUsage]
from copperlint.core.geometry import pad_polygon_on_board
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules import ipc2221 as ipc
from copperlint.rules.base import (
    Delta,
    FixAction,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _hiz as hz
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._prox import fmt_mm
from copperlint.rules.builtin._soft_common import Pose, poses
from copperlint.rules.builtin._switcher import shapes_with_pads
from copperlint.rules.registry import REGISTRY

RULE_ID = "HV-SPACE"

PARAMS: Mapping[str, Param] = {
    "coating": Param(
        "none",
        "none",
        "surface of the external layers: none (table B2, uncoated, sea level to 3050 m), conformal (table A5) "
        "or polymer (table B4); " + ipc.CITATION,
        choices=ipc.COATINGS,
    ),
}

Tagged = list[tuple[int | None, hz.Shape]]


@dataclass(frozen=True, slots=True)
class _Pair:
    a: str
    b: str
    dv: float
    need: tuple[int, ...]
    """Required spacing per copper layer, nm (0 = the layer needs nothing above the fab minimum)."""


@dataclass(frozen=True, slots=True)
class _Plan:
    pairs: tuple[_Pair, ...]
    by_net: Mapping[str, tuple[int, ...]]
    """Net -> indices of the pairs it is in."""
    layers: tuple[str, ...]
    pads: Mapping[str, tuple[tuple[int, int], ...]]
    """Net -> ``(row, pad index)`` of its pads."""
    tables: tuple[ipc.SpacingTable, ...]
    unknown: tuple[str, ...]


def _external(n_layers: int) -> list[bool]:
    return [i in (0, n_layers - 1) for i in range(n_layers)]


def _plan(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> _Plan:
    volts = ipc.net_voltages(intent, ctx.facts)
    on_board = {n.name for n in static.nets}
    known = sorted(n for n in volts if n in on_board)
    layers = static.stackup.copper_layers
    coating = str(ctx.param("coating", PARAMS))
    ext = _external(len(layers))
    tables = tuple(ipc.table_for(e, coating) for e in ext)
    fab_nm = round(
        ctx.fab_value("min_clearance", unit="mm", default=0.0, default_source="no fab spacing") * 1e6
    )
    pairs: list[_Pair] = []
    by_net: dict[str, list[int]] = {}
    for i, a in enumerate(known):
        for b in known[i + 1 :]:
            dv = abs(volts[a] - volts[b])
            need = tuple(0 if (r := ipc.spacing_nm(t, dv)) <= fab_nm else r for t in tables)
            if not any(need):
                continue
            by_net.setdefault(a, []).append(len(pairs))
            by_net.setdefault(b, []).append(len(pairs))
            pairs.append(_Pair(a, b, dv, need))
    pads: dict[str, list[tuple[int, int]]] = {}
    for r, fp in enumerate(static.footprints):
        for j, p in enumerate(fp.pads):
            if p.net is not None and p.net in volts:
                pads.setdefault(p.net, []).append((r, j))
    top = ipc.first_band_volts()
    unknown: tuple[str, ...] = ()
    if any(abs(v) > top for v in volts.values()):
        unknown = tuple(sorted(n for n in on_board if n not in volts))
    return _Plan(
        tuple(pairs),
        {n: tuple(v) for n, v in by_net.items()},
        layers,
        {n: tuple(v) for n, v in pads.items()},
        tables,
        unknown,
    )


def _pad_layers(names: Sequence[str], side: int, layers: Sequence[str]) -> tuple[int, ...]:
    out: set[int] = set()
    for name in names:
        if name == "*.Cu":
            out.update(range(len(layers)))
        elif name.endswith(".Cu"):
            if side == 1:
                name = _SWAP.get(name, name)
            if name in layers:
                out.add(list(layers).index(name))
    return tuple(sorted(out))


def _ring(static: BoardStatic, plan: _Plan, row: int, pad: int, pose: Pose) -> tuple[Ring, tuple[int, ...]]:
    p = static.footprints[row].pads[pad]
    x, y, rot, side = pose
    return Ring(pad_polygon_on_board(p, x, y, rot, side)), _pad_layers(p.layers, side, plan.layers)


Rings = Mapping[tuple[int, int], tuple[Ring, tuple[int, ...]]]
Box = tuple[int, int, int, int]
Boxed = list[tuple[int, Ring, Box]]
"""``(row, pad copper, its bounding box)`` of pads on one layer."""


@dataclass(frozen=True, slots=True)
class _Pad:
    ring: Ring
    layers: tuple[int, ...]
    box: Box


def _placed(static: BoardStatic, plan: _Plan, row: int, pad: int, pose: Pose) -> _Pad:
    ring, on = _ring(static, plan, row, pad, pose)
    box = hz.bbox_of([ring])
    assert box is not None
    return _Pad(ring, on, box)


def _boxed(
    plan: _Plan,
    net: str,
    layer: int,
    pads: Mapping[tuple[int, int], _Pad],
    new: Mapping[tuple[int, int], _Pad],
) -> Boxed:
    out: Boxed = []
    for key in plan.pads.get(net, ()):
        p = new.get(key) or pads[key]
        if layer in p.layers:
            out.append((key[0], p.ring, p.box))
    return out


def _min_gap(mine: Boxed, other: Boxed, reach: int) -> int | None:
    """The gap of ``_closest`` alone, with the bounding boxes computed once per pad."""
    best: int | None = None
    for fa, a, sb in mine:
        x0, y0, x1, y1 = sb[0] - reach, sb[1] - reach, sb[2] + reach, sb[3] + reach
        for fb, b, tb in other:
            if tb[0] > x1 or tb[2] < x0 or tb[1] > y1 or tb[3] < y0 or fa == fb:
                continue
            g = hz.gap_below(a, b, reach if best is None else best)
            if g is not None:
                best = g
    return best


def _pad_shapes(plan: _Plan, net: str, layer: int, rings: Rings) -> Tagged:
    out: Tagged = []
    for key in plan.pads.get(net, ()):
        ring, on = rings[key]
        if layer in on:
            out.append((key[0], ring))
    return out


def _closest(
    mine: Tagged, other: Tagged, reach: int
) -> tuple[int, tuple[int, int], int | None, int | None] | None:
    """Smallest gap below ``reach`` between a shape of ``mine`` and one of ``other``, skipping two pads of
    one footprint: ``(gap, point, row of mine, row of other)``."""
    best: tuple[int, tuple[int, int], int | None, int | None] | None = None
    for fa, a in mine:
        for fb, b in other:
            if fa is not None and fa == fb:
                continue
            got = hz.min_gap([a], [b], reach)
            if got is not None and (best is None or got[0] < best[0]):
                best = (got[0], got[1], fa, fb)
    return best


def _cost(gap: int, need: int) -> float:
    return (need - gap) / need


@dataclass(frozen=True)
class _State(RuleState):
    static: BoardStatic
    plan: _Plan
    pads: Mapping[tuple[int, int], _Pad]
    by_row: Mapping[int, tuple[tuple[tuple[int, int], str], ...]]
    """Row -> ``(pad key, net)`` of its pads on a net of some pair."""
    costs: Mapping[tuple[int, int], float]
    """``(pair, layer)`` -> unweighted cost."""
    weight: float
    routed: bool


def _has_copper(routing: Routing) -> bool:
    return bool(routing.tracks or routing.arcs or routing.vias or routing.zones)


class HvSpace:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()
    holds_routing = True

    # ---- findings
    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        found, _ = self._measure(static, placement, routing, intent, ctx, True)
        return found

    def _measure(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        record: bool,
    ) -> tuple[list[Violation], int]:
        plan = _plan(static, intent, ctx)
        if plan.unknown and record:
            ctx.unknown(
                "hv_space_voltage",
                f"{len(plan.unknown)} net(s) have no known voltage and are not judged for voltage spacing",
                (),
                plan.unknown,
            )
        if not plan.pairs:
            ctx.not_applicable("no two nets with a known voltage need more than the fab minimum clearance")
            return [], 0
        pose = poses(placement)
        routed = _has_copper(routing)
        rings: dict[tuple[int, int], tuple[Ring, tuple[int, ...]]] = {}
        model: CopperModel | None = None
        if routed:
            model = pp.copper_of(ctx, static, placement, routing)
        else:
            for keys in plan.pads.values():
                for r, j in keys:
                    rings[(r, j)] = _ring(static, plan, r, j, pose[r])
        found: list[Violation] = []
        checked = 0
        for pi, pair in enumerate(plan.pairs):
            for layer, lname in enumerate(plan.layers):
                need = pair.need[layer]
                if not need:
                    continue
                if model is not None:
                    mine = shapes_with_pads(model, pair.a, layer)
                    other = shapes_with_pads(model, pair.b, layer)
                else:
                    mine = _pad_shapes(plan, pair.a, layer, rings)
                    other = _pad_shapes(plan, pair.b, layer, rings)
                if not mine or not other:
                    continue
                checked += 1
                got = _closest(mine, other, need)
                if got is None:
                    continue
                gap, at, ra, rb = got
                rows = sorted({r for r in (ra, rb) if r is not None}, key=lambda r: static.footprints[r].key)
                table = plan.tables[layer]
                band = ipc.band_of(table, pair.dv)
                found.append(
                    Violation(
                        RULE_ID,
                        tuple(static.footprints[r].key for r in rows),
                        tuple(static.footprints[r].ref for r in rows),
                        f"{pair.a}|{pair.b}|{lname}",
                        gap,
                        need,
                        "mm",
                        at,
                        cost=_cost(gap, need),
                        nets=(pair.a, pair.b),
                        extra={
                            "layer": lname,
                            "delta_v": pair.dv,
                            "table": table.name,
                            "band": ipc.band_label(table, band),
                            "pair": pi,
                        },
                    )
                )
        return found, checked

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        _, checked = self._measure(static, placement, routing, intent, ctx, False)
        return checked, len(violations)

    # ---- incremental cost
    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        plan = _plan(static, intent, ctx)
        pose = poses(placement)
        routed = _has_copper(routing)
        pads: dict[tuple[int, int], _Pad] = {}
        by_row: dict[int, list[tuple[tuple[int, int], str]]] = {}
        costs: dict[tuple[int, int], float] = {}
        if not routed:
            for net, keys in plan.pads.items():
                for r, j in keys:
                    pads[(r, j)] = _placed(static, plan, r, j, pose[r])
                    if net in plan.by_net:
                        by_row.setdefault(r, []).append(((r, j), net))
            for pi, pair in enumerate(plan.pairs):
                for layer in range(len(plan.layers)):
                    need = pair.need[layer]
                    gap = None
                    if need:
                        mine = _boxed(plan, pair.a, layer, pads, {})
                        gap = _min_gap(mine, _boxed(plan, pair.b, layer, pads, {}), need)
                    costs[(pi, layer)] = 0.0 if gap is None else _cost(gap, need)
        frozen = {r: tuple(v) for r, v in by_row.items()}
        return _State(static, plan, pads, frozen, costs, ctx.weight, routed)

    def _after(
        self, state: _State, move: Move
    ) -> tuple[dict[tuple[int, int], _Pad], dict[tuple[int, int], float]]:
        """The moved pads and the costs that are, or were, above zero and may differ after ``move``."""
        plan = state.plan
        new: dict[tuple[int, int], _Pad] = {}
        moved: dict[str, list[tuple[int, int]]] = {}
        for k, r in enumerate(move.rows):
            pose = (move.x[k], move.y[k], move.rot[k], move.side[k])
            for key, net in state.by_row.get(r, ()):
                new[key] = _placed(state.static, plan, key[0], key[1], pose)
                moved.setdefault(net, []).append(key)
        touched = {pi for net in moved for pi in plan.by_net[net]}
        out: dict[tuple[int, int], float] = {}
        for pi in sorted(touched):
            pair = plan.pairs[pi]
            for layer, need in enumerate(pair.need):
                if not need:
                    continue
                if state.costs[(pi, layer)]:
                    mine = _boxed(plan, pair.a, layer, state.pads, new)
                    gap = _min_gap(mine, _boxed(plan, pair.b, layer, state.pads, new), need)
                    out[(pi, layer)] = 0.0 if gap is None else _cost(gap, need)
                    continue
                # nothing was too close before, so only a pair with a moved pad can be now
                gap = None
                for net, opposite in ((pair.a, pair.b), (pair.b, pair.a)):
                    near = [
                        (key[0], new[key].ring, new[key].box)
                        for key in moved.get(net, ())
                        if layer in new[key].layers
                    ]
                    if near:
                        got = _min_gap(near, _boxed(plan, opposite, layer, state.pads, new), need)
                        if got is not None and (gap is None or got < gap):
                            gap = got
                if gap is not None:
                    out[(pi, layer)] = _cost(gap, need)
        return new, out

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        if state.routed:
            return Delta()
        _, after = self._after(state, move)
        old = math.fsum(state.costs[k] for k in after)
        new = math.fsum(after.values())
        return Delta(0, 0, state.weight * (new - old))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        if state.routed:
            return state
        new, after = self._after(state, move)
        pads = {**state.pads, **new}
        costs = {**state.costs, **after}
        return _State(state.static, state.plan, pads, state.by_row, costs, state.weight, False)

    # ---- advice
    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{v.nets[0]} and {v.nets[1]} differ by {e.get('delta_v'):g} V and are {fmt_mm(v.measured)} mm apart "
            f"on {e.get('layer')}; IPC-2221B table {e.get('table')} ({e.get('band')}) asks "
            f"{fmt_mm(v.limit or 0)} mm. Move them apart, reroute, or set the net class clearance. "
            "This is functional spacing, not safety creepage or clearance."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("reroute_hint", {"net": v.nets[0], "change": "clearance"})]


REGISTRY.register(HvSpace())
