"""SYM-PLACE: matched parts of the two legs of an analog pair sit alike.

Each ``symmetric_pairs`` entry lists pairs of parts (the RC on both legs, the two arms of a resistor
ratio). The entry's ``relation`` says how the second part of a pair follows the first: ``translate`` (same
rotation, shifted), ``mirror_x`` (mirrored about a vertical axis) or ``mirror_y`` (about a horizontal one).
Per pair three checks, one finding each:

* ``side``: the two parts are on different board sides (count 1);
* ``rotation``: the rotation does not follow the relation (measured: the angle error, millidegrees);
* ``offset``: the pair does not repeat the pose relation the entry's first pair sets. For ``translate`` the
  shift between the two parts is compared with the first pair's shift; for a mirror the pair's mid-point
  must lie on the first pair's axis and the two parts on one line across the axis. Measured: the error.

Placement-dependent: a move recomputes the entries that hold a moved part, so the sum of deltas equals the
full evaluation exactly.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm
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
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "SYM-PLACE"
SECTION = "symmetric_pairs"
FULL_TURN = 360_000

PARAMS: Mapping[str, Param] = {
    "max_offset_mm": Param(
        0.2,
        "mm",
        "(heuristic) largest deviation of a pair from the pose relation the entry's first pair sets; no "
        "document gives a number, the qualitative source is that a matched pair keeps both legs' parasitics "
        "balanced (Analog Devices, Schematic and Layout Guidelines for High-Speed Data Converters)",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "rot_tol_deg": Param(
        0.0,
        "deg",
        "matched parts follow the rotation relation exactly (the definition of a mirrored pair)",
        minimum=0.0,
    ),
}


@dataclass(frozen=True, slots=True)
class _Entry:
    eid: str
    relation: str
    pairs: tuple[tuple[int, int], ...]
    lim: Limit
    tol: int
    """Rotation tolerance, millidegrees."""

    @property
    def limit(self) -> int:
        return mm_to_nm(float(self.lim.value))


@dataclass(frozen=True, slots=True)
class _Finding:
    pair: int
    check: str
    measured: int
    cost: float


@dataclass(frozen=True)
class _State(RuleState):
    entries: tuple[_Entry, ...]
    row_entries: Mapping[int, tuple[int, ...]]
    poses: px.Poses
    costs: tuple[float, ...]
    weight: float


def _build(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> tuple[_Entry, ...]:
    ctx = with_overrides(ctx, static, intent, PARAMS)
    resolver = px.Resolver(static, intent)
    tol = round(float(ctx.param("rot_tol_deg", PARAMS)) * 1000)
    out: list[_Entry] = []
    for e in approved(intent, SECTION):
        raw = px.as_list(e.get("parts"))
        if not raw:
            continue
        eid = str(e.get("id", ""))
        pairs: list[tuple[int, int]] = []
        for item in raw:
            toks = px.as_list(item)
            rows = [resolver.row_of_token(str(t)) for t in toks]
            if len(rows) != 2 or rows[0] is None or rows[1] is None or rows[0] == rows[1]:
                ctx.unknown(
                    "other", f"symmetric_pairs entry {eid}: a part pair does not resolve to two parts"
                )
                continue
            pairs.append((rows[0], rows[1]))
        if not pairs:
            continue
        lim = ctx.limit_for("max_offset_mm", PARAMS, (group_key(f"{SECTION}/{eid}"),))
        out.append(_Entry(eid, str(e.get("relation", "translate")), tuple(pairs), lim, tol))
    return tuple(out)


def _rot_error(entry: _Entry, ra: int, rb: int) -> int:
    want = {"translate": ra, "mirror_x": FULL_TURN // 2 - ra, "mirror_y": -ra}[entry.relation]
    d = (rb - want) % FULL_TURN
    return min(d, FULL_TURN - d)


def _offset_error(entry: _Entry, pose: px.PoseGetter, i: int) -> int:
    (a0, b0), (a, b) = entry.pairs[0], entry.pairs[i]
    pa0, pb0, pa, pb = pose(a0), pose(b0), pose(a), pose(b)
    if entry.relation == "translate":
        return px.hypot_round((pb[0] - pa[0]) - (pb0[0] - pa0[0]), (pb[1] - pa[1]) - (pb0[1] - pa0[1]))
    if entry.relation == "mirror_x":
        # the axis is x = mid of the first pair (doubled to stay integer); both parts on one horizontal line
        mid = (pa[0] + pb[0]) - (pa0[0] + pb0[0])
        return px.hypot_round(mid // 2 if mid % 2 == 0 else (mid + 1) // 2, pa[1] - pb[1])
    mid = (pa[1] + pb[1]) - (pa0[1] + pb0[1])
    return px.hypot_round(pa[0] - pb[0], mid // 2 if mid % 2 == 0 else (mid + 1) // 2)


def _findings(entry: _Entry, pose: px.PoseGetter) -> list[_Finding]:
    out: list[_Finding] = []
    for i, (a, b) in enumerate(entry.pairs):
        pa, pb = pose(a), pose(b)
        if pa[3] != pb[3]:
            out.append(_Finding(i, "side", 1, 1.0))
            continue
        err = _rot_error(entry, pa[2], pb[2])
        if err > entry.tol:
            out.append(_Finding(i, "rotation", err, err / 90_000))
        if i > 0 or entry.relation != "translate":
            off = _offset_error(entry, pose, i)
            if off > entry.limit:
                out.append(_Finding(i, "offset", off, (off - entry.limit) / max(entry.limit, 1_000_000)))
    return out


def _cost(entry: _Entry, pose: px.PoseGetter) -> float:
    return math.fsum(f.cost for f in _findings(entry, pose))


class SymPlace:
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
        entries = _build(static, intent, ctx)
        if not entries:
            ctx.not_applicable("no approved symmetric_pairs entry lists part pairs")
            return []
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for entry in entries:
            for f in _findings(entry, poses.at):
                a, b = entry.pairs[f.pair]
                fa, fb = static.footprints[a], static.footprints[b]
                pa = poses.at(a)
                limit = {"side": 0, "rotation": entry.tol, "offset": entry.limit}[f.check]
                unit: Unit = {"side": "count", "rotation": "deg", "offset": "mm"}[f.check]  # type: ignore[assignment]
                out.append(
                    Violation(
                        RULE_ID,
                        (fa.key, fb.key),
                        (fa.ref, fb.ref),
                        f"{entry.eid}|{fa.key}|{fb.key}|{f.check}",
                        f.measured,
                        limit,
                        unit,
                        (pa[0], pa[1]),
                        cost=f.cost,
                        side=px.pair_side(pa[3], poses.side[b]),
                        extra={"entry": entry.eid, "check": f.check, "relation": entry.relation},
                        limit_ref=entry.lim if f.check == "offset" else None,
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
        entries = _build(static, intent, ctx)
        poses = px.Poses.of(placement)
        rows: dict[int, set[int]] = {}
        for i, en in enumerate(entries):
            for a, b in en.pairs:
                rows.setdefault(a, set()).add(i)
                rows.setdefault(b, set()).add(i)
        return _State(
            entries,
            {r: tuple(sorted(s)) for r, s in rows.items()},
            poses,
            tuple(_cost(en, poses.at) for en in entries),
            ctx.weight,
        )

    def _after(self, state: _State, move: Move) -> dict[int, float]:
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        pose = px.overlay(state.poses, new)
        found: set[int] = set()
        for r in move.rows:
            found.update(state.row_entries.get(r, ()))
        return {i: _cost(state.entries[i], pose) for i in sorted(found)}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        after = self._after(state, move)
        return Delta(0, 0, state.weight * math.fsum(c - state.costs[i] for i, c in after.items()))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        after = self._after(state, move)
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        costs = tuple(after.get(i, c) for i, c in enumerate(state.costs))
        return _State(state.entries, state.row_entries, state.poses.moved(new), costs, state.weight)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the checks (side, rotation, offset) of every part pair."""
        return 3 * sum(len(e.pairs) for e in _build(static, intent, ctx)), len(violations)

    def hint(self, v: Violation) -> str:
        a, b = v.refs
        check = v.extra.get("check")
        if check == "side":
            return f"{a} and {b} are matched parts; put them on the same board side."
        if check == "rotation":
            return (
                f"{a} and {b} are matched parts; give {b} the rotation that follows {a} "
                f"({v.extra.get('relation')})."
            )
        return (
            f"{a}/{b} do not repeat the pose relation of the entry's first pair: off by "
            f"{px.fmt_mm(v.measured)} mm (limit {px.fmt_mm(v.limit or 0)} mm)."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        _, b = v.refs
        if v.extra.get("check") == "side":
            return [FixAction("flip", {"ref": b})]
        return (
            [FixAction("rotate", {"ref": b})]
            if v.extra.get("check") == "rotation"
            else [FixAction("nudge", {"ref": b})]
        )


REGISTRY.register(SymPlace())
