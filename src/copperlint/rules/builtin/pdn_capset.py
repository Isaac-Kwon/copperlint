# ruff: noqa: E501
"""PDN-CAPSET: the capacitors on a rail match the set a vendor asks for, not just "one per pin".

Vendors of FPGAs, SoCs, DRAM and converters publish a decoupling table: so many capacitors of one value
within a distance of the supply pins. For every approved ``decap_requirements`` entry (``ic``, ``rail``,
``items``: ``value_f``, ``min_count`` and an optional ``max_dist_mm`` each) the rule counts, per item, the
capacitors that

* have one pad on ``rail`` and another on a ground net (not ``dnp``),
* have a value within ``value_tolerance`` of ``value_f`` (a capacitor counts for the first item whose band
  holds it, so one capacitor is never counted twice), and
* with ``max_dist_mm`` (item, else entry), sit within that pad distance of the nearest pad of the IC on the
  rail (through the board for parts on opposite sides).

An item with fewer matches than ``min_count`` is one finding (``count``): measured is the number found, limit
the number required, ``far`` in ``extra`` says how many matching capacitors were left out for distance.
A capacitor whose value does not parse is an unknown, not a match.

No numbers come from this rule: counts, values and distances are the vendor's, so an entry without
``min_count`` or ``value_f`` is an unknown; the entry should cite the document (``citations``). The only
parameter, the value band (+/-20 %), is a heuristic that lets 100 nF match "0.1 uF" and a 10 % part match
its nominal value; it does not decide between decades. The placement part (distance) has an exact
``delta_cost``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
from copperlint.intent.facts import parse_capacitance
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
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin import _psu as ps
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list, as_map, facts_nets, fmt_mm
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "PDN-CAPSET"
SECTION = "decap_requirements"
_KEYS: frozenset[KeyKind] = frozenset({"group"})
PARAMS: Mapping[str, Param] = {
    "value_tolerance": Param(
        0.2,
        "ratio",
        "(heuristic) a capacitor counts for an item when its value is within this fraction of the item's value",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class _Item:
    key: str
    value_f: float
    need: int
    max_nm: int | None
    limit: Limit | None


@dataclass(frozen=True, slots=True)
class _Req:
    id: str
    row: int
    rail: str
    ic_pads: tuple[PadRef, ...]
    items: tuple[_Item, ...]
    cands: tuple[tuple[int, int, int], ...]
    """``(row, pad on the rail, item index)`` of every fitted capacitor whose value fits an item."""


def _number(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 else None


def _read(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Req]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    roles = mx.roles_of(ctx.facts)
    kinds = facts_nets(ctx.facts)
    out: list[_Req] = []
    for n, e in enumerate(approved(intent, SECTION)):
        eid = str(e.get("id", f"capset{n}"))
        row = resolve_token(static, intent, str(e.get("ic", "")))
        rail = str(e.get("rail", ""))
        if row is None or rail not in static.net_index:
            ctx.unknown(f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: ic or rail is not on the board")
            continue
        if not kinds:
            ctx.unknown(f"{RULE_ID}:facts", f"{SECTION}/{eid}: no net kinds in the facts; nothing counted")
            continue
        ic_pads = tuple(PadRef(row, i) for i, p in enumerate(static.footprints[row].pads) if p.net == rail)
        if not ic_pads:
            ctx.unknown(f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: {e.get('ic')!r} has no pad on {rail}")
            continue
        tol = float(ctx.limit_for("value_tolerance", PARAMS, [group_key(f"{SECTION}/{eid}")]).value)
        entry_max = _number(e.get("max_dist_mm"))
        items: list[_Item] = []
        for k, raw in enumerate(as_list(e.get("items"))):
            item = as_map(raw)
            value, need = _number(item.get("value_f")), item.get("min_count")
            if value is None or not isinstance(need, int) or isinstance(need, bool) or need < 1:
                ctx.unknown(
                    f"{RULE_ID}:item", f"{SECTION}/{eid}: item {k} needs value_f > 0 and min_count >= 1"
                )
                continue
            dist = _number(item.get("max_dist_mm")) or entry_max
            limit = (
                Limit(
                    "max_dist_mm",
                    dist,
                    "instance",
                    entry=f"{SECTION}/{eid}",
                    key=group_key(f"{SECTION}/{eid}"),
                    cited=bool(e.get("citations")),
                )
                if dist is not None
                else None
            )
            items.append(_Item(f"{eid}|{k}", value, need, None if dist is None else mm_to_nm(dist), limit))
        if not items:
            ctx.unknown(f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: no usable item")
            continue
        cands: list[tuple[int, int, int]] = []
        for crow, pad in ps.caps_to_ground(static, roles, kinds, rail):
            if crow == row:
                continue
            fp = static.footprints[crow]
            farads = parse_capacitance(fp.field("Value"))
            if farads is None:
                ctx.unknown(f"{RULE_ID}:value", f"{fp.ref}: value {fp.field('Value')!r} is not a capacitance")
                continue
            hit = next(
                (
                    i
                    for i, it in enumerate(items)
                    if abs(farads - Decimal(repr(it.value_f)))
                    <= Decimal(repr(tol)) * Decimal(repr(it.value_f))
                ),
                None,
            )
            if hit is not None:
                cands.append((crow, pad, hit))
        out.append(_Req(eid, row, rail, ic_pads, tuple(items), tuple(cands)))
    return out


def _count(static: BoardStatic, req: _Req, item: int, pose: pt.PoseOf) -> tuple[int, list[int]]:
    """``(counted, rows of the matching capacitors left out for distance)`` of one item."""
    it = req.items[item]
    have = 0
    far: list[int] = []
    for crow, pad, k in req.cands:
        if k != item:
            continue
        if it.max_nm is not None:
            d = min(ps.pad_dist(static, pose, PadRef(crow, pad), p) for p in req.ic_pads)
            if d > it.max_nm:
                far.append(crow)
                continue
        have += 1
    return have, far


def _terms(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[pt.GTerm]:
    out: list[pt.GTerm] = []
    for req in _read(static, intent, ctx):
        for k, it in enumerate(req.items):
            rows = (req.row, *sorted({c for c, _, i in req.cands if i == k})) if it.max_nm is not None else ()

            def measure(pose: pt.PoseOf, req: _Req = req, k: int = k) -> tuple[int, float]:
                have, _ = _count(static, req, k, pose)
                need = req.items[k].need
                return have, max(0, need - have) / need

            out.append(pt.GTerm(it.key, rows, measure))
    return out


class PdnCapset:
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
        reqs = _read(static, intent, ctx)
        if not reqs:
            ctx.not_applicable("no approved decap_requirements entry with a usable ic, rail and item")
            return []
        po = pt.PoseOf(poses(placement))
        found: list[Violation] = []
        for req in reqs:
            fp = static.footprints[req.row]
            for k, it in enumerate(req.items):
                have, far = _count(static, req, k, po)
                if have >= it.need:
                    continue
                late = [static.footprints[r] for r in far]
                at = (int(po[req.row][0]), int(po[req.row][1]))
                found.append(
                    Violation(
                        RULE_ID,
                        (fp.key, *(c.key for c in late)),
                        (fp.ref, *(c.ref for c in late)),
                        it.key,
                        have,
                        it.need,
                        "count",
                        at,
                        cost=(it.need - have) / it.need,
                        nets=(req.rail,),
                        limit_ref=it.limit,
                        extra={
                            "entry": req.id,
                            "check": "count",
                            "rail": req.rail,
                            "value_f": it.value_f,
                            "need": it.need,
                            "have": have,
                            "far": len(far),
                            "max_dist_mm": None if it.max_nm is None else fmt_mm(it.max_nm),
                        },
                    )
                )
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
        return sum(len(r.items) for r in _read(static, intent, ctx)), len(violations)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return pt.make_state(static, placement, _terms(static, intent, ctx), ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, pt.GState)
        return pt.delta(state, move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, pt.GState)
        return pt.apply(state, move)

    def hint(self, v: Violation) -> str:
        e = as_map(v.extra)
        where = f" within {e['max_dist_mm']} mm" if e.get("max_dist_mm") else ""
        left = f" ({e['far']} more too far)" if e.get("far") else ""
        return (
            f"rail {e.get('rail')}: {e.get('have')} of {e.get('need')} required "
            f"{e.get('value_f'):.3g} F capacitors{where}{left}: add or move capacitors."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return []


REGISTRY.register(PdnCapset())
