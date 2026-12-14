"""FLOW: the stages of a signal path progress in one direction.

A ``flow`` entry of ``layout_patterns`` lists stages in signal order (its own ``stages``, or those of an
approved ``analog_channels`` entry) and a ``direction``. One check per stage after the first:
``backtrack``, the centroid of the stage lies behind the centroid of the stage before it, along the
direction, by more than ``backtrack_tol_mm`` (measured: the backwards distance).

Placement-dependent: ``delta_cost`` is exact. The reading of an entry is also what the flow generator uses.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin.chain_hop import AXES, EntryState
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.rules.tokens import resolve_token

RULE_ID = "FLOW"

PARAMS: Mapping[str, Param] = {
    "backtrack_tol_mm": Param(
        0.0,
        "mm",
        "(heuristic) how far a stage may lie behind the stage before it along the signal direction",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


def flow_stages(
    static: BoardStatic, intent: Mapping[str, Any], entry: Mapping[str, Any]
) -> tuple[tuple[tuple[int, ...], ...] | None, str]:
    """Footprint rows of every stage in signal order; ``None`` and why when they cannot be read."""
    tokens: list[list[str]]
    cid = entry.get("analog_channel")
    if cid is None:
        tokens = [[str(t) for t in px.as_list(s)] for s in px.as_list(entry.get("stages"))]
    else:
        found = [c for c in approved(intent, "analog_channels") if c.get("id") == cid]
        if not found:
            return None, f"no approved analog_channels entry {cid}"
        tokens = []
        for raw in px.as_list(found[0].get("stages")):
            stage = px.as_map(raw)
            if stage.get("role") == "converter":
                tokens.append([str(stage.get("pin")).partition(".")[0]])
            else:
                tokens.append([str(t) for t in px.as_list(stage.get("parts"))])
    out: list[tuple[int, ...]] = []
    for n, stage_tokens in enumerate(tokens):
        rows: list[int] = []
        for t in stage_tokens:
            row = resolve_token(static, intent, t)
            if row is None:
                return None, f"stage {n}: {t!r} names no part"
            rows.append(row)
        if not rows:
            return None, f"stage {n} has no parts"
        out.append(tuple(rows))
    if len(out) < 2:
        return None, "fewer than two stages"
    return tuple(out), ""


@dataclass(frozen=True, slots=True)
class _Item:
    eid: str
    stages: tuple[tuple[int, ...], ...]
    direction: str
    tol: Limit


def _progress(item: _Item, pose: px.PoseGetter, stage: int) -> int:
    """Position of the stage centroid along the direction."""
    poses = [pose(r) for r in item.stages[stage]]
    x = div_round(sum(p[0] for p in poses), len(poses))
    y = div_round(sum(p[1] for p in poses), len(poses))
    dx, dy = AXES[item.direction]
    return x * dx + y * dy


def _findings(item: _Item, pose: px.PoseGetter) -> list[tuple[int, int, float]]:
    """``(stage, backwards distance, cost)`` of every stage that lies behind the one before it."""
    tol = mm_to_nm(float(item.tol.value))
    at = [_progress(item, pose, s) for s in range(len(item.stages))]
    out: list[tuple[int, int, float]] = []
    for s in range(1, len(at)):
        back = at[s - 1] - at[s]
        if back > tol:
            out.append((s, back, (back - tol) / max(tol, 1_000_000)))
    return out


def _build(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> tuple[_Item, ...] | None:
    """The usable flows; ``None`` when there is no approved flow entry at all."""
    entries = pat.pattern_entries(static, intent, ("flow",))
    if not entries:
        return None
    ctx = with_overrides(ctx, static, intent, PARAMS)
    out: list[_Item] = []
    for e in entries:
        eid = str(e.get("id", ""))
        stages, why = flow_stages(static, intent, e)
        if stages is None:
            ctx.unknown(f"{RULE_ID}:stage", f"{pat.SECTION}/{eid}: {why}")
            continue
        tol = ctx.limit_for("backtrack_tol_mm", PARAMS, (group_key(f"{pat.SECTION}/{eid}"),))
        out.append(_Item(eid, stages, str(e.get("direction")), tol))
    return tuple(out)


class Flow:
    id = RULE_ID
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()
    invariants = frozenset({"translation", "rename", "local"})

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        items = _build(static, intent, ctx)
        if items is None:
            ctx.not_applicable("no approved layout_patterns entry of kind flow")
            return []
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for item in items:
            for stage, back, cost in _findings(item, poses.at):
                rows = (*item.stages[stage], *item.stages[stage - 1])
                fps = [static.footprints[r] for r in rows]
                first = item.stages[stage][0]
                p = poses.at(first)
                sides = {poses.side[r] for r in rows}
                out.append(
                    Violation(
                        RULE_ID,
                        tuple(f.key for f in fps),
                        tuple(f.ref for f in fps),
                        f"{item.eid}|{stage}|{static.footprints[first].key}|backtrack",
                        back,
                        mm_to_nm(float(item.tol.value)),
                        "mm",
                        (p[0], p[1]),
                        cost=cost,
                        side=px.pair_side(min(sides), max(sides)),
                        extra={"entry": item.eid, "stage": stage, "direction": item.direction},
                        limit_ref=item.tol,
                    )
                )
        return out

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        items = _build(static, intent, ctx) or ()

        def cost_of(i: int, pose: px.PoseGetter) -> float:
            return math.fsum(cost for _, _, cost in _findings(items[i], pose))

        rows = [[r for stage in it.stages for r in stage] for it in items]
        return EntryState.of(rows, cost_of, px.Poses.of(placement), ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, EntryState)
        return state.delta(move)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, EntryState)
        return state.applied(move)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the steps from one stage to the next."""
        return sum(len(i.stages) - 1 for i in _build(static, intent, ctx) or ()), len(violations)

    def hint(self, v: Violation) -> str:
        stage = int(v.extra.get("stage", 0))
        return (
            f"Stage {stage + 1} of {v.extra.get('entry')} ({v.refs[0]}) lies {px.fmt_mm(v.measured)} mm "
            f"behind stage {stage} against the {v.extra.get('direction')} signal direction."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("apply_pattern", {"entry": str(v.extra.get("entry"))})]


REGISTRY.register(Flow())
