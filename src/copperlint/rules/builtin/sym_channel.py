"""SYM-CHANNEL: the channels of an array or mirror are copies of the reference channel.

Per channel other than the reference and per member present in both, at most these findings:

* ``side``: the part is on another board side than its reference part (count 1; the other checks are moot);
* ``rotation``: the rotation is not the one the channel's lead gives it (measured: the angle error);
* ``pose``: the position differs from the expected one by more than the limit (measured: the distance).

The lead of a translated channel is the frame the others are judged in, so it has no rotation or position
finding; the lead of a mirrored copy still has to carry the mirrored rotation.

This module also holds ``TableRule``, the mechanics shared by the rules over channel tables: a move
recomputes the entries that hold a moved part, so the sum of deltas equals the full evaluation.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import FULL_TURN_MDEG, mm_to_nm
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
    Unit,
    Violation,
)
from copperlint.rules.builtin import _pattern as pat
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY


@dataclass(frozen=True, slots=True)
class Entry:
    table: pat.ChannelTable
    limits: Mapping[str, Limit]
    axis: tuple[int, int] | None = None
    """``(coordinate, sign)`` of the channel order of an array without a lattice."""

    @property
    def eid(self) -> str:
        return self.table.eid

    def nm(self, name: str) -> int:
        return mm_to_nm(float(self.limits[name].value))

    def mdeg(self, name: str) -> int:
        return round(float(self.limits[name].value) * 1000)


@dataclass(frozen=True, slots=True)
class Found:
    rows: tuple[int, ...]
    """The judged part first, then the parts its expectation comes from."""
    channel: int
    check: str
    measured: int
    limit: int
    unit: Unit
    cost: float
    param: str | None = None


def over_length(rows: tuple[int, ...], k: int, check: str, err: int, limit: int, param: str | None) -> Found:
    """A length finding, costed by the excess relative to ``max(limit, 1 mm)``."""
    return Found(rows, k, check, err, limit, "mm", (err - limit) / max(limit, 1_000_000), param)


def rot_error(want: int, got: int) -> int:
    d = (got - want) % FULL_TURN_MDEG
    return min(d, FULL_TURN_MDEG - d)


def distinct(*rows: int) -> tuple[int, ...]:
    return tuple(dict.fromkeys(rows))


def table_entries(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext
) -> Iterator[tuple[Mapping[str, Any], pat.ChannelTable]]:
    """Approved, current ``array`` / ``mirror`` entries with their tables; unresolved tokens are reported."""
    for raw in pat.pattern_entries(static, intent, pat.TABLE_KINDS):
        table, unresolved = pat.channel_table(static, intent, raw)
        for token in unresolved:
            ctx.unknown("other", f"layout_patterns entry {raw.get('id')}: {token} names no part")
        if table is not None:
            yield raw, table


def entry_limits(ctx: RuleContext, eid: str, params: Mapping[str, Param]) -> dict[str, Limit]:
    key = (group_key(f"{pat.SECTION}/{eid}"),)
    return {name: ctx.limit_for(name, params, key) for name in params}


@dataclass(frozen=True)
class _State(RuleState):
    entries: tuple[Entry, ...]
    row_entries: Mapping[int, tuple[int, ...]]
    poses: px.Poses
    costs: tuple[float, ...]
    weight: float
    cache: ShapeCache


def _new_poses(move: Move) -> dict[int, px.Pose]:
    return {
        r: (x, y, rot, side)
        for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
    }


class TableRule:
    """A SOFT placement rule that judges each channel-table entry on its own."""

    id: str
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param] = {}
    needs: frozenset[str] = frozenset()
    reason = "no approved layout_patterns entry of kind array or mirror"

    # ---- per rule
    def entry(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        raw: Mapping[str, Any],
        table: pat.ChannelTable,
        ctx: RuleContext,
    ) -> Entry | None:
        """What the rule needs of one entry; ``None``: the rule does not judge it."""
        return Entry(table, entry_limits(ctx, table.eid, self.params))

    def findings(self, entry: Entry, pose: px.PoseGetter, cache: ShapeCache) -> list[Found]:
        raise NotImplementedError

    def checked(self, entry: Entry) -> int:
        raise NotImplementedError

    def hint(self, v: Violation) -> str:
        raise NotImplementedError

    # ---- shared
    def _build(self, static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> tuple[Entry, ...]:
        if self.params:
            ctx = with_overrides(ctx, static, intent, self.params)
        out = [self.entry(static, intent, raw, t, ctx) for raw, t in table_entries(static, intent, ctx)]
        return tuple(e for e in out if e is not None)

    def _cost(self, entry: Entry, pose: px.PoseGetter, cache: ShapeCache) -> float:
        return math.fsum(f.cost for f in self.findings(entry, pose, cache))

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        entries = self._build(static, intent, ctx)
        if not entries:
            ctx.not_applicable(self.reason)
            return []
        poses = px.Poses.of(placement)
        cache = ShapeCache(static)
        fps = static.footprints
        out: list[Violation] = []
        for entry in entries:
            table = entry.table
            generated = table.kind == "mirror" or table.lattice is not None
            for f in self.findings(entry, poses.at, cache):
                first = f.rows[0]
                channel = entry.table.channel_ids[f.channel]
                x, y, _, side = poses.at(first)
                out.append(
                    Violation(
                        self.id,
                        tuple(fps[r].key for r in f.rows),
                        tuple(fps[r].ref for r in f.rows),
                        f"{entry.eid}|{channel}|{fps[first].key}|{f.check}",
                        f.measured,
                        f.limit,
                        f.unit,
                        (x, y),
                        cost=f.cost,
                        side=px.pair_side(side, side),
                        extra={
                            "entry": entry.eid,
                            "channel": channel,
                            "check": f.check,
                            # the generator never moves the reference channel and never flips a part
                            "generated": generated and f.channel != table.reference and f.check != "side",
                        },
                        limit_ref=entry.limits[f.param] if f.param else None,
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
        entries = self._build(static, intent, ctx)
        poses = px.Poses.of(placement)
        cache = ShapeCache(static)
        rows: dict[int, set[int]] = {}
        for i, entry in enumerate(entries):
            for channel in entry.table.rows:
                for r in channel:
                    if r is not None:
                        rows.setdefault(r, set()).add(i)
        return _State(
            entries,
            {r: tuple(sorted(s)) for r, s in rows.items()},
            poses,
            tuple(self._cost(e, poses.at, cache) for e in entries),
            ctx.weight,
            cache,
        )

    def _after(self, state: _State, move: Move) -> dict[int, float]:
        pose = px.overlay(state.poses, _new_poses(move))
        found = {i for r in move.rows for i in state.row_entries.get(r, ())}
        return {i: self._cost(state.entries[i], pose, state.cache) for i in sorted(found)}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        after = self._after(state, move)
        return Delta(0, 0, state.weight * math.fsum(c - state.costs[i] for i, c in after.items()))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        after = self._after(state, move)
        return _State(
            state.entries,
            state.row_entries,
            state.poses.moved(_new_poses(move)),
            tuple(after.get(i, c) for i, c in enumerate(state.costs)),
            state.weight,
            state.cache,
        )

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        return sum(self.checked(e) for e in self._build(static, intent, ctx)), len(violations)

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if v.extra.get("generated"):
            entry, channel = str(v.extra.get("entry")), str(v.extra.get("channel"))
            args = {"entry": entry, "channels": [channel]}
            return [FixAction("apply_pattern", args)]
        return [FixAction("flip" if v.extra.get("check") == "side" else "nudge", {"ref": v.refs[0]})]


PARAMS: Mapping[str, Param] = {
    "max_pose_mm": Param(
        0.1,
        "mm",
        "(heuristic) largest distance of a channel member from the pose the reference channel gives it",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "rot_tol_deg": Param(
        0.0,
        "deg",
        "(heuristic) channel copies keep the reference rotation exactly",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


class SymChannel(TableRule):
    id = "SYM-CHANNEL"
    params: Mapping[str, Param] = PARAMS
    invariants = frozenset({"translation", "rotation90", "rename", "local"})

    def findings(self, entry: Entry, pose: px.PoseGetter, cache: ShapeCache) -> list[Found]:
        table = entry.table
        limit, tol = entry.nm("max_pose_mm"), entry.mdeg("rot_tol_deg")
        ref_lead = table.lead_row(table.reference)
        out: list[Found] = []
        for k in range(len(table.rows)):
            lead = table.lead_row(k)
            if k == table.reference or lead is None or ref_lead is None:
                continue
            want = pat.expected_poses(table, pose, k)
            for j, row in table.members(k):
                source = table.rows[table.reference][j]
                if source is None or row not in want:
                    continue
                rows = distinct(row, source, lead, ref_lead)
                x, y, rot, side = pose(row)
                if side != pose(source)[3]:
                    out.append(Found(rows, k, "side", 1, 0, "count", 1.0))
                    continue
                wx, wy, wrot = want[row]
                err = rot_error(wrot, rot)
                if err > tol:
                    out.append(Found(rows, k, "rotation", err, tol, "deg", err / 90_000, "rot_tol_deg"))
                off = px.hypot_round(x - wx, y - wy)
                if off > limit:
                    out.append(over_length(rows, k, "pose", off, limit, "max_pose_mm"))
        return out

    def checked(self, entry: Entry) -> int:
        table = entry.table
        source = table.rows[table.reference]
        others = (k for k in range(len(table.rows)) if k != table.reference)
        return 3 * sum(1 for k in others for j, _ in table.members(k) if source[j] is not None)

    def hint(self, v: Violation) -> str:
        ref, source = v.refs[0], v.refs[min(1, len(v.refs) - 1)]
        channel, check = v.extra.get("channel"), v.extra.get("check")
        if check == "side":
            return f"{ref} (channel {channel}) copies {source}; put it on the same board side."
        if check == "rotation":
            return f"{ref} (channel {channel}) does not have the rotation that copies {source}."
        return (
            f"{ref} (channel {channel}) is {px.fmt_mm(v.measured)} mm from where {source} puts it "
            f"(limit {px.fmt_mm(v.limit or 0)} mm)."
        )


REGISTRY.register(SymChannel())
