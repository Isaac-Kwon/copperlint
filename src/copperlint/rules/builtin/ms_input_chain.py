# ruff: noqa: E501
"""MS-INPUT-CHAIN: an analog input chain is built in order and compact, from the connector to the converter.

An approved ``analog_channels`` entry lists ``stages`` in signal order: ``connector``, ``series_r``,
``protection``, ``filter``, ``driver``, ``converter`` (a stage is a list of ``parts``; the converter stage is
its input ``pin``). Distances are the smallest pad-centre distance between the signal pads of two stages
(ground and power pads are left out), through the board for parts on opposite sides. Two checks:

* ``distance``: a filter or driver stage farther from the converter pin than ``max_filter_mm``; a stage
  farther from the previous one than ``max_stage_mm``, judged only when the channel (or a limit) gives that
  number, since a chain may keep its protection at the connector and its filter at the converter;
* ``order``: a stage is nearer the connector than the stage before it, by more than ``order_tol_mm``: the
  parts sit in the wrong order along the way in (a clamp or filter between the connector and the series
  resistor it should follow, a driver before the filter).

The order check follows the intent's order, so it does not decide what the right circuit is (series resistor
before or after the clamp is the designer's choice, see ADI MT-069 on input overvoltage protection and
MT-070 on RFI filtering); it asks that the layout keeps it. ESD-FIRST's ordered-line check works on one net;
a chain spans several nets joined by series parts, so the distances here are placement distances.

Placement-dependent: ``delta_cost`` is exact. All three limits are heuristics (no document gives a number).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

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
from copperlint.rules.builtin import _pose_terms as pt
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import (
    as_list,
    as_map,
    excess_cost,
    facts_nets,
    fmt_mm,
    pad_centre,
    pad_distance,
)
from copperlint.rules.builtin._routed import pad_ref_of_pin
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "MS-INPUT-CHAIN"
_KEYS: frozenset[KeyKind] = frozenset({"group"})
PARAMS: Mapping[str, Param] = {
    "max_stage_mm": Param(
        15.0,
        "mm",
        "largest distance of a stage from the previous stage of the chain; required input, not judged without it",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "max_filter_mm": Param(
        5.0,
        "mm",
        "(heuristic) largest distance of a filter or driver stage from the converter input pin",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "order_tol_mm": Param(
        1.0,
        "mm",
        "(heuristic) a stage may be this much nearer the connector than the stage before it",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
}

Cell = tuple[int, int]
"""``(footprint row, pad index)``."""


@dataclass(frozen=True, slots=True)
class _Stage:
    role: str
    cells: tuple[Cell, ...]
    rows: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _Item:
    key: str
    kind: str
    """``distance`` or ``order``."""
    a: int
    b: int
    limit: int
    limit_ref: Limit
    stages: tuple[_Stage, ...]
    channel: str


def _dist(static: BoardStatic, pose: pt.PoseOf, a: _Stage, b: _Stage) -> int:
    t = static.stackup.board_thickness
    best = -1
    for ra, pa in a.cells:
        qa = pose[ra]
        ca = pad_centre(static.footprints[ra], pa, qa)
        for rb, pb in b.cells:
            qb = pose[rb]
            d = pad_distance(ca, qa[3], pad_centre(static.footprints[rb], pb, qb), qb[3], t)
            if best < 0 or d < best:
                best = d
    return best


def _measure(static: BoardStatic, it: _Item, pose: pt.PoseOf) -> tuple[int, float]:
    if it.kind == "distance":
        d = _dist(static, pose, it.stages[it.a], it.stages[it.b])
        return d, excess_cost(d, it.limit) if it.limit > 0 else 0.0
    d_prev = _dist(static, pose, it.stages[0], it.stages[it.a])
    d_next = _dist(static, pose, it.stages[0], it.stages[it.b])
    over = max(0, d_prev - d_next - it.limit)
    ref = max(1, mm_to_nm(1.0))
    return over, over / ref


def _read_stages(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    kinds: Mapping[str, str],
    e: Mapping[str, Any],
    eid: str,
) -> list[_Stage] | None:
    out: list[_Stage] = []
    for n, raw in enumerate(as_list(e.get("stages"))):
        s = as_map(raw)
        role = str(s.get("role"))
        cells: list[Cell] = []
        rows: list[int] = []
        if role == "converter":
            ref, why = pad_ref_of_pin(static, intent, str(s.get("pin")))
            if ref is None:
                ctx.unknown(f"{RULE_ID}:pin_missing", f"analog_channels/{eid} stage {n}: {why}")
                return None
            cells, rows = [(ref.fp, ref.pad)], [ref.fp]
        else:
            for tok in as_list(s.get("parts")):
                row = resolve_token(static, intent, str(tok))
                if row is None:
                    ctx.unknown(f"{RULE_ID}:token", f"analog_channels/{eid} stage {n}: {tok!r} names no part")
                    return None
                rows.append(row)
                fp = static.footprints[row]
                sig = [
                    (row, i)
                    for i, p in enumerate(fp.pads)
                    if p.net is not None and kinds.get(p.net, "signal") not in ("ground", "power")
                ]
                cells.extend(sig or [(row, i) for i, p in enumerate(fp.pads) if p.net is not None])
        if not cells:
            ctx.unknown(f"{RULE_ID}:empty_stage", f"analog_channels/{eid} stage {n} ({role}) has no pads")
            return None
        out.append(_Stage(role, tuple(cells), tuple(sorted(set(rows)))))
    return out if len(out) >= 2 else None


def _items(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[_Item]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    kinds = facts_nets(ctx.facts)
    out: list[_Item] = []
    for n, e in enumerate(approved(intent, "analog_channels")):
        eid = str(e.get("id", f"channel{n}"))
        stages = _read_stages(static, intent, ctx, kinds, e, eid)
        if stages is None:
            continue
        keys = [group_key(f"analog_channels/{eid}")]
        l_stage = ctx.limit_for("max_stage_mm", PARAMS, keys)
        l_filter = ctx.limit_for("max_filter_mm", PARAMS, keys)
        l_tol = ctx.limit_for("order_tol_mm", PARAMS, keys)
        st = tuple(stages)
        last = len(st) - 1
        for k in range(last):
            near_converter = k + 1 == last and st[k].role in ("filter", "driver")
            lim = l_filter if near_converter else l_stage
            if not near_converter and lim.layer == "default":
                continue  # the gap between two stages is the owner's number: a stage may sit at either end
            out.append(
                _Item(f"{eid}|distance|{k}", "distance", k, k + 1, mm_to_nm(float(lim.value)), lim, st, eid)
            )
        for k in range(1, last):
            # a filter or driver stage at the converter pin may sit on either side of it, within its own limit
            at_pin = k + 1 == last and st[k].role in ("filter", "driver")
            tol = max(float(l_tol.value), float(l_filter.value)) if at_pin else float(l_tol.value)
            out.append(_Item(f"{eid}|order|{k}", "order", k, k + 1, mm_to_nm(tol), l_tol, st, eid))
    return out


def _violation(static: BoardStatic, it: _Item, pose: pt.PoseOf, measured: int, cost: float) -> Violation:
    a, b = it.stages[it.a], it.stages[it.b]
    rows = sorted({*a.rows, *b.rows})
    fps = [static.footprints[r] for r in rows]
    ra, pa = a.cells[0]
    x, y, _, _ = pose[ra]
    return Violation(
        RULE_ID,
        tuple(f.key for f in fps),
        tuple(f.ref for f in fps),
        it.key,
        measured,
        it.limit if it.kind == "distance" else 0,
        "mm",
        pad_centre(static.footprints[ra], pa, pose[ra]) if static.footprints[ra].pads else (x, y),
        cost=cost,
        extra={"channel": it.channel, "check": it.kind, "from": a.role, "to": b.role},
        limit_ref=it.limit_ref,
    )


def _terms(static: BoardStatic, items: list[_Item]) -> list[pt.GTerm]:
    out: list[pt.GTerm] = []
    for it in items:
        rows = tuple(sorted({r for s in (it.stages[0], it.stages[it.a], it.stages[it.b]) for r in s.rows}))

        def measure(pose: pt.PoseOf, it: _Item = it) -> tuple[int, float]:
            return _measure(static, it, pose)

        out.append(pt.GTerm(it.key, rows, measure))
    return out


class MsInputChain:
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
            ctx.not_applicable("no approved analog_channels entry with two resolvable stages")
            return []
        from copperlint.rules.builtin._soft_common import poses

        po = pt.PoseOf(poses(placement))
        out: list[Violation] = []
        for it in items:
            measured, cost = _measure(static, it, po)
            fires = measured > it.limit if it.kind == "distance" else measured > 0
            if fires:
                out.append(_violation(static, it, po, measured, cost))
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
        e = as_map(v.extra)
        if e.get("check") == "distance":
            return (
                f"channel {e.get('channel')}: the {e.get('to')} stage is {fmt_mm(v.measured)} mm from the "
                f"{e.get('from')} stage (limit {fmt_mm(v.limit or 0)} mm): move it next to the previous stage."
            )
        return (
            f"channel {e.get('channel')}: the {e.get('to')} stage sits {fmt_mm(v.measured)} mm nearer the "
            f"connector than the {e.get('from')} stage: swap them to follow the signal order."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if len(v.refs) >= 2:
            return [
                FixAction("place_adjacent", {"ref": v.refs[-1], "target_ref": v.refs[0], "target_pin": ""})
            ]
        return []


REGISTRY.register(MsInputChain())
