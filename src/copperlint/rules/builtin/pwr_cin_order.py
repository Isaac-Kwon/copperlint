# ruff: noqa: E501
"""PWR-CIN-ORDER: the smallest input capacitor of a switching regulator sits nearest the input pin.

The input capacitors of a regulator share the input net. The small, fast ceramic one carries the switching
edges and must be the shortest path to the IC's input pin; the larger ones (bulk) can sit further out. For
every approved ``regulators`` entry with an ``input_net`` and at least two ``input_caps`` whose values are
readable, the rule measures, for each capacitor, the distance from its input-net pad to the nearest IC pad on
the input net, and compares it with every capacitor that is at least ``min_value_ratio`` times larger. A
capacitor farther from the pin than such a larger one by more than ``order_tol_mm`` is a finding (its
``extra`` names the larger capacitor it should be nearer than).

Capacitors within ``min_value_ratio`` of each other are not ordered (10 uF and 22 uF are one class). A
capacitor whose value cannot be read is listed as an unknown and left out. Placement-dependent:
``delta_cost`` is exact.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.intent.facts import parse_capacitance
from copperlint.rules.base import (
    Delta,
    FixAction,
    InstanceKey,
    KeyKind,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin import _switcher as sw
from copperlint.rules.builtin._prox import fmt_mm, pad_centre
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.params import group_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "PWR-CIN-ORDER"
_KEYS: frozenset[KeyKind] = frozenset({"part", "group"})
_NM = 1_000_000

PARAMS: Mapping[str, Param] = {
    "order_tol_mm": Param(
        0.5,
        "mm",
        "(heuristic) how much farther from the input pin a smaller capacitor may sit than a larger one before "
        "the order counts as wrong; vendor layout notes put the small ceramic input capacitor closest to the "
        "VIN and ground pins without a number (not checked against a primary source)",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_value_ratio": Param(
        3.0,
        "ratio",
        "(heuristic) two capacitors are ordered only when the larger is at least this many times the smaller "
        "(values within a decade step, such as 10 uF and 22 uF, count as one class)",
        minimum=1.0,
    ),
}


@dataclass(frozen=True, slots=True)
class _Cap:
    row: int
    pads: tuple[int, ...]
    value: Decimal


@dataclass(frozen=True, slots=True)
class _Item:
    entry: str
    ic: int
    ic_pads: tuple[int, ...]
    net: str
    small: _Cap
    larger: tuple[_Cap, ...]
    tol: int
    ratio: Decimal
    limit_ref: Any
    keys: tuple[InstanceKey, ...]


def _dist(static: BoardStatic, ic: int, ic_pads: Sequence[int], cap: _Cap, pose: pt.PoseOf) -> int:
    best: int | None = None
    ifp, cfp = static.footprints[ic], static.footprints[cap.row]
    for a in ic_pads:
        pa = pad_centre(ifp, a, pose[ic])
        for b in cap.pads:
            pb = pad_centre(cfp, b, pose[cap.row])
            d = math.isqrt((pa[0] - pb[0]) ** 2 + (pa[1] - pb[1]) ** 2)
            if best is None or d < best:
                best = d
    return best if best is not None else 0


def _measure(static: BoardStatic, it: _Item, pose: pt.PoseOf) -> tuple[int, int, int]:
    """``(worst excess, row index into it.larger, distance of the small cap)``; excess is small minus larger."""
    d_small = _dist(static, it.ic, it.ic_pads, it.small, pose)
    worst, which = -(10**18), 0
    for k, big in enumerate(it.larger):
        ex = d_small - _dist(static, it.ic, it.ic_pads, big, pose)
        if ex > worst:
            worst, which = ex, k
    return worst, which, d_small


def _cost(excess: int, tol: int) -> float:
    if excess <= tol:
        return 0.0
    return (excess - tol) / tol if tol > 0 else 1.0


def _items(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Item]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    ratio = Decimal(repr(float(ctx.param("min_value_ratio", PARAMS))))
    out: list[_Item] = []
    for reg in sw.read_regulators(static, intent, ctx, RULE_ID):
        if reg.input_net is None or len(reg.input_caps) < 2:
            continue
        ic = static.footprints[reg.ic]
        ic_pads = tuple(i for i, p in enumerate(ic.pads) if p.net == reg.input_net and p.number)
        if not ic_pads:
            ctx.unknown(
                f"{RULE_ID}:no_input_pin", f"regulators/{reg.id}: {ic.ref} has no pad on {reg.input_net}"
            )
            continue
        caps: list[_Cap] = []
        for r in reg.input_caps:
            fp = static.footprints[r]
            pads = tuple(i for i, p in enumerate(fp.pads) if p.net == reg.input_net and p.number)
            val = parse_capacitance(fp.field("Value"))
            if not pads or val is None or val <= 0:
                ctx.unknown(
                    f"{RULE_ID}:cap_value",
                    f"regulators/{reg.id}: {fp.ref} has no pad on {reg.input_net} or no readable value",
                    (fp.ref,),
                    (fp.key,),
                )
                continue
            caps.append(_Cap(r, pads, val))
        keys = (part_key(ic), group_key(f"{sw.SECTION}/{reg.id}"))
        lim = ctx.limit_for("order_tol_mm", PARAMS, keys)
        tol = round(float(lim.value) * _NM)
        for c in sorted(caps, key=lambda c: (c.value, static.footprints[c.row].ref)):
            larger = tuple(
                b for b in sorted(caps, key=lambda b: (b.value, b.row)) if b.value >= c.value * ratio
            )
            if larger:
                out.append(_Item(reg.id, reg.ic, ic_pads, reg.input_net, c, larger, tol, ratio, lim, keys))
    return out


def _terms(static: BoardStatic, items: list[_Item]) -> list[pt.GTerm]:
    out: list[pt.GTerm] = []
    for it in items:

        def measure(pose: pt.PoseOf, it: _Item = it) -> tuple[int, float]:
            ex, _, _ = _measure(static, it, pose)
            return (max(ex, 0), _cost(ex, it.tol))

        rows = (it.ic, it.small.row, *(b.row for b in it.larger))
        out.append(pt.GTerm(f"{it.entry}|{static.footprints[it.small.row].ref}", rows, measure))
    return out


class PwrCinOrder:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        items = _items(static, intent, ctx)
        if not items:
            ctx.not_applicable(
                "needs an approved regulators entry with an input net and two readable input capacitors"
            )
            return []
        po = pt.PoseOf(poses(placement))
        out: list[Violation] = []
        for it in items:
            ex, which, d_small = _measure(static, it, po)
            if ex <= it.tol:
                continue
            small = static.footprints[it.small.row]
            big = static.footprints[it.larger[which].row]
            ic = static.footprints[it.ic]
            x, y, _, side = po[it.small.row]
            out.append(
                Violation(
                    RULE_ID,
                    (small.key, big.key, ic.key),
                    (small.ref, big.ref, ic.ref),
                    f"{it.entry}|{small.ref}",
                    ex,
                    it.tol,
                    "mm",
                    (x, y),
                    cost=_cost(ex, it.tol),
                    side="bottom" if side else "top",
                    nets=(it.net,),
                    extra={
                        "entry": it.entry,
                        "cap": small.ref,
                        "larger": big.ref,
                        "ic": ic.ref,
                        "ic_pin": static.footprints[it.ic].pads[it.ic_pads[0]].number,
                        "small_uf": float(it.small.value * 1_000_000),
                        "larger_uf": float(it.larger[which].value * 1_000_000),
                        "distance_nm": d_small,
                    },
                    limit_ref=it.limit_ref,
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
        return len(_items(static, intent, ctx)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return pt.make_state(static, placement, _terms(static, _items(static, intent, ctx)), ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, pt.GState)
        return pt.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, pt.GState)
        return pt.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"input capacitor {e.get('cap')} ({e.get('small_uf'):g} uF) sits {fmt_mm(v.measured)} mm farther from "
            f"{e.get('ic')} pin {e.get('ic_pin')} than {e.get('larger')} ({e.get('larger_uf'):g} uF) "
            f"(tolerance {fmt_mm(v.limit or 0)} mm); the smallest input capacitor goes nearest the pin."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        return [
            FixAction(
                "place_adjacent",
                {
                    "ref": str(e.get("cap", "")),
                    "target_ref": str(e.get("ic", "")),
                    "target_pin": str(e.get("ic_pin", "")),
                },
            )
        ]


REGISTRY.register(PwrCinOrder())
