"""BANK-CROSS: a bank of two-pad parts follows the pin order of the IC it serves.

A ``bank`` entry lists the source IC, one source pin per part and the parts: part k has one pad on the net
of source pin k. Two checks, one finding each:

* ``cross``: two bank nets cross in the ratsnest (source pad to bank pad, or the bank part's other pad to
  the pad it serves; the second segment only when exactly one other part is on that net). Crossing pairs
  beyond ``max_crossings`` per entry are reported, in pair order;
* ``order``: two adjacent parts sit along the bank in the opposite order to their source pins. The bank
  axis is the row of the source pins, taken from the source footprint's own pads (or the entry's ``axis``).

The bank geometry here (``read_bank``, ``row_axis``) is also what the bank generator builds. ``EntryRule``
is the incremental machinery this rule shares with EDGE-PITCH.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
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
from copperlint.rules.builtin._pattern import SECTION, pattern_entries
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

RULE_ID = "BANK-CROSS"

PARAMS: Mapping[str, Param] = {
    "max_crossings": Param(
        0,
        "count",
        "(heuristic) crossing net pairs a bank may keep before they are reported; a bank in source pin order "
        "needs none",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}

Point = tuple[int, int]


# --------------------------------------------------------------------------- bank geometry


@dataclass(frozen=True, slots=True)
class BankPart:
    index: int
    """Position in the entry's ``parts``."""
    row: int
    src_pad: int
    """Pad of the source footprint."""
    pad: int
    """Pad of the bank part on the source pin's net."""
    other: int
    net: str
    far: tuple[int, int] | None
    """``(row, pad)`` the other pad serves, when exactly one other part is on its net."""


@dataclass(frozen=True, slots=True)
class Bank:
    eid: str
    source: int
    parts: tuple[BankPart, ...]
    axis: str | None
    lim: Limit
    """``max_crossings``; filled by the rule."""

    @property
    def rows(self) -> frozenset[int]:
        return frozenset(
            [self.source, *(p.row for p in self.parts), *(p.far[0] for p in self.parts if p.far)]
        )


def read_bank(
    static: BoardStatic, intent: Mapping[str, Any], entry: Mapping[str, Any], lim: Limit
) -> tuple[Bank | None, tuple[str, ...]]:
    """The bank of an entry and what could not be read. ``None`` without a source or any usable part."""
    resolver = px.Resolver(static, intent)
    source = resolver.row_of_token(str(entry.get("source")))
    if source is None:
        return None, (f"source {entry.get('source')!r} names no part",)
    fps = static.footprints
    on_net: dict[str, list[tuple[int, int]]] = {}
    for r, fp in enumerate(fps):
        for i, pad in enumerate(fp.pads):
            if pad.net is not None:
                on_net.setdefault(pad.net, []).append((r, i))
    pins = px.as_list(entry.get("source_pins"))
    out: list[BankPart] = []
    problems: list[str] = []
    for k, (pin, token) in enumerate(zip(pins, px.as_list(entry.get("parts")), strict=False)):
        row = resolver.row_of_token(str(token))
        src = px.pad_by_token(fps[source], str(pin).partition(".")[2])
        net = None if src is None else fps[source].pads[src].net
        if row is None or src is None or net is None:
            problems.append(f"part {token!r} or source pin {pin!r} is not on the board with a net")
            continue
        pads = fps[row].pads
        found = next((i for i, pad in enumerate(pads) if pad.net == net), None)
        if len(pads) != 2 or found is None:
            problems.append(f"{fps[row].ref} is not a two-pad part on the net of source pin {pin}")
            continue
        other = 1 - found
        ends = [e for e in on_net.get(pads[other].net or "", []) if e[0] != row]
        far = min(ends) if len({e[0] for e in ends}) == 1 else None
        out.append(BankPart(k, row, src, found, other, net, far))
    if not out:
        return None, tuple(problems)
    axis = entry.get("axis")
    return (
        Bank(str(entry.get("id", "")), source, tuple(out), None if axis is None else str(axis), lim),
        tuple(problems),
    )


def pad_at(fp: Footprint, pad: int, pose: px.Pose) -> Point:
    x, y = px.pad_centre(fp, pad, pose)
    return int(x), int(y)


def row_axis(static: BoardStatic, bank: Bank, pose: px.PoseGetter) -> Point:
    """Direction of increasing source pin order along the bank, board axes. With ``axis`` it is that board
    axis (positive); otherwise the vector from the first listed source pin to the last one."""
    if bank.axis is not None:
        return (1, 0) if bank.axis == "x" else (0, 1)
    fp, at = static.footprints[bank.source], pose(bank.source)
    a, b = pad_at(fp, bank.parts[0].src_pad, at), pad_at(fp, bank.parts[-1].src_pad, at)
    return b[0] - a[0], b[1] - a[1]


def _side_of(a: Point, b: Point, c: Point) -> int:
    v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return (v > 0) - (v < 0)


def _crosses(s: tuple[Point, Point], t: tuple[Point, Point]) -> bool:
    """Proper crossing: touching or shared endpoints do not count."""
    return _side_of(*s, t[0]) * _side_of(*s, t[1]) < 0 and _side_of(*t, s[0]) * _side_of(*t, s[1]) < 0


@dataclass(frozen=True, slots=True)
class PairFinding:
    a: int
    """Footprint rows the finding names (``b`` is the part to move)."""
    b: int
    check: str
    measured: int
    limit: int
    unit: Unit
    cost: float
    channel: int


def _findings(static: BoardStatic, bank: Bank, pose: px.PoseGetter) -> list[PairFinding]:
    fps = static.footprints
    src = pose(bank.source)
    segments: list[list[tuple[Point, Point]]] = []
    for p in bank.parts:
        here = pose(p.row)
        own = [(pad_at(fps[bank.source], p.src_pad, src), pad_at(fps[p.row], p.pad, here))]
        if p.far is not None:
            row, pad = p.far
            own.append((pad_at(fps[p.row], p.other, here), pad_at(fps[row], pad, pose(row))))
        segments.append(own)
    crossing = [
        (p, q)
        for i, p in enumerate(bank.parts)
        for j, q in enumerate(bank.parts)
        if j > i and p.net != q.net and any(_crosses(s, t) for s in segments[i] for t in segments[j])
    ]
    allowed = int(bank.lim.value)
    out = [PairFinding(p.row, q.row, "cross", 1, 0, "count", 1.0, p.index) for p, q in crossing[allowed:]]
    e = row_axis(static, bank, pose)
    for p, q in zip(bank.parts, bank.parts[1:], strict=False):
        if q.index != p.index + 1:
            continue
        a, b = pad_at(fps[bank.source], p.src_pad, src), pad_at(fps[bank.source], q.src_pad, src)
        u, v = pose(p.row), pose(q.row)
        pins = (b[0] - a[0]) * e[0] + (b[1] - a[1]) * e[1]
        parts = (v[0] - u[0]) * e[0] + (v[1] - u[1]) * e[1]
        if pins * parts < 0:
            out.append(PairFinding(p.row, q.row, "order", 1, 0, "count", 1.0, p.index))
    return out


# --------------------------------------------------------------------------- incremental rule


@dataclass(frozen=True)
class _State(RuleState):
    static: BoardStatic
    entries: tuple[Any, ...]
    row_entries: Mapping[int, tuple[int, ...]]
    poses: px.Poses
    costs: tuple[float, ...]
    weight: float


class EntryRule:
    """A SOFT rule over the approved entries of one pattern kind: each entry's findings depend on the poses of
    its own rows only, so a move recomputes the entries that hold a moved part."""

    id: str
    kind: ClassVar[str]
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P3
    params: Mapping[str, Param]
    needs: frozenset[str] = frozenset()

    def read(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        ctx: RuleContext,
    ) -> Any:
        raise NotImplementedError

    def findings(self, static: BoardStatic, entry: Any, pose: px.PoseGetter) -> list[PairFinding]:
        raise NotImplementedError

    def checks(self, entry: Any) -> int:
        raise NotImplementedError

    def _build(self, static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> tuple[Any, ...]:
        entries = pattern_entries(static, intent, (self.kind,))
        if not entries:
            ctx.not_applicable(f"no approved {SECTION} entry of kind {self.kind}")
        ctx = with_overrides(ctx, static, intent, self.params)
        return tuple(e for raw in entries if (e := self.read(static, intent, raw, ctx)) is not None)

    def _cost(self, static: BoardStatic, entry: Any, pose: px.PoseGetter) -> float:
        return math.fsum(f.cost for f in self.findings(static, entry, pose))

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        entries = self._build(static, intent, ctx)
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for entry in entries:
            for f in self.findings(static, entry, poses.at):
                fa, fb = static.footprints[f.a], static.footprints[f.b]
                at = poses.at(f.b)
                out.append(
                    Violation(
                        self.id,
                        (fa.key, fb.key),
                        (fa.ref, fb.ref),
                        f"{entry.eid}|{f.channel}|{fa.key}|{fb.key}|{f.check}",
                        f.measured,
                        f.limit,
                        f.unit,
                        (at[0], at[1]),
                        cost=f.cost,
                        side=px.pair_side(poses.side[f.a], at[3]),
                        extra={"entry": entry.eid, "check": f.check},
                        limit_ref=self.limit_of(entry, f.check),
                    )
                )
        return out

    def limit_of(self, entry: Any, check: str) -> Limit | None:
        return None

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
        rows: dict[int, list[int]] = {}
        for i, entry in enumerate(entries):
            for r in sorted(entry.rows):
                rows.setdefault(r, []).append(i)
        return _State(
            static,
            entries,
            {r: tuple(v) for r, v in rows.items()},
            poses,
            tuple(self._cost(static, e, poses.at) for e in entries),
            ctx.weight,
        )

    def _after(self, state: _State, move: Move) -> tuple[dict[int, px.Pose], dict[int, float]]:
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        pose = px.overlay(state.poses, new)
        found: set[int] = set()
        for r in move.rows:
            found.update(state.row_entries.get(r, ()))
        return new, {i: self._cost(state.static, state.entries[i], pose) for i in sorted(found)}

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        _, after = self._after(state, move)
        return Delta(0, 0, state.weight * math.fsum(c - state.costs[i] for i, c in after.items()))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        new, after = self._after(state, move)
        costs = tuple(after.get(i, c) for i, c in enumerate(state.costs))
        return _State(
            state.static, state.entries, state.row_entries, state.poses.moved(new), costs, state.weight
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
        return sum(self.checks(e) for e in self._build(static, intent, ctx)), len(violations)

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("apply_pattern", {"entry": str(v.extra.get("entry"))})]


class BankCross(EntryRule):
    id = RULE_ID
    kind = "bank"
    params: Mapping[str, Param] = PARAMS
    invariants = frozenset({"translation", "rotation90", "rename", "local"})

    def read(
        self,
        static: BoardStatic,
        intent: Mapping[str, Any],
        entry: Mapping[str, Any],
        ctx: RuleContext,
    ) -> Bank | None:
        eid = str(entry.get("id", ""))
        lim = ctx.limit_for("max_crossings", PARAMS, (group_key(f"{SECTION}/{eid}"),))
        bank, problems = read_bank(static, intent, entry, lim)
        for text in problems:
            ctx.unknown(f"{RULE_ID}:input_missing", f"{SECTION}/{eid}: {text}")
        return bank

    def findings(self, static: BoardStatic, entry: Bank, pose: px.PoseGetter) -> list[PairFinding]:
        return _findings(static, entry, pose)

    def limit_of(self, entry: Bank, check: str) -> Limit | None:
        return entry.lim if check == "cross" else None

    def checks(self, entry: Bank) -> int:
        """Every pair of nets and every adjacent pair of parts."""
        n = len(entry.parts)
        return n * (n - 1) // 2 + max(n - 1, 0)

    def hint(self, v: Violation) -> str:
        a, b = v.refs
        if v.extra.get("check") == "order":
            return f"{a} and {b} are in the opposite order to their source pins; swap them along the bank."
        return f"The connections of {a} and {b} cross; order the bank like the source pins."


REGISTRY.register(BankCross())
