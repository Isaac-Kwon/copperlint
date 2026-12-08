"""TIMING-PROXY and TIMING-PROXY-MAX: matched-group length spread, estimated from placement.

The design intent lists matched groups of nets. The length of a net is estimated from where its pads sit:

* proxy length, the longest Manhattan distance between two pads of the net (the length of a two-leg
  orthogonal route, the usual first estimate), plus the board thickness when the two pads are on opposite
  sides. The ``metric`` parameter switches to straight-line distance;
* lower bound, the longest straight-line distance (through the board for opposite sides). No route can be
  shorter than this.

An item ``A+B`` is a chain through a series part: its length is the sum of both nets.

``TIMING-PROXY`` (SOFT) reports a group whose spread (longest minus shortest proxy length) exceeds the
group's ``max_skew_mm``, or a share of the median length when the group gives none. ``TIMING-PROXY-MAX``
(HARD, a separate rule because a rule has one tier) reports a net whose lower bound already exceeds the
group's ``max_length_mm``: the pins must come closer, routing cannot fix it, and the magnitude is how much
closer. Both are exact in integer nm and respond to placement moves, so both have a real ``delta_cost``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.geometry import through_board
from copperlint.core.model import BoardStatic, Footprint, Placement, Routing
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
    Violation,
)
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved
from copperlint.rules.params import group_key, with_overrides
from copperlint.rules.registry import REGISTRY

SOFT_ID = "TIMING-PROXY"
HARD_ID = "TIMING-PROXY-MAX"
SECTION = "matched_groups"

PARAMS: Mapping[str, Param] = {
    "max_skew_mm": Param(
        -1.0,
        "mm",
        "no default: -1 means the group states no limit and skew_fraction of the median length applies; a "
        "group's own max_skew_mm (or a limits entry on the group) sets it",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
    "skew_fraction": Param(
        0.05,
        "ratio",
        "provisional default: allowed spread as a share of the median length when the group sets none",
        minimum=0.0,
    ),
    "metric": Param(
        "manhattan",
        "none",
        "provisional default: Manhattan length is the usual first estimate of a routed length",
        choices=("manhattan", "euclidean"),
    ),
}
HARD_PARAMS: Mapping[str, Param] = {
    "max_length_mm": Param(
        0.0,
        "mm",
        "no default: 0 means the group states no maximum length; a group's own max_length_mm (or a limits "
        "entry on the group) sets it",
        minimum=0.0,
        keys=frozenset({"group"}),
        stricter="lower",
    ),
}


@dataclass(frozen=True, slots=True)
class _Item:
    """One member of a group: a net or a chain of nets."""

    label: str
    nets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Group:
    id: str
    items: tuple[_Item, ...]
    skew: int | None
    max_length: int | None
    skew_ref: Limit | None = None
    length_ref: Limit | None = None


@dataclass(frozen=True)
class _Model:
    fps: tuple[Footprint, ...]
    thickness: int
    manhattan: bool
    fraction: float
    pads: Mapping[str, tuple[tuple[int, int], ...]]
    """Net name to ``(row, pad index)`` list."""
    groups: tuple[_Group, ...]
    row_groups: Mapping[int, tuple[int, ...]]
    fraction_ref: Limit


@dataclass(frozen=True, slots=True)
class _Len:
    proxy: int
    bound: int
    ends: tuple[int, int]
    """Rows of the pair that sets the proxy length (first net of the chain)."""
    at: tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Val:
    """Evaluation of one group."""

    soft: float
    spread: int
    limit: int
    longest: int
    shortest: int
    lens: tuple[_Len, ...]
    hard: tuple[tuple[int, int], ...]
    """``(item index, magnitude)`` of the items over ``max_length``."""


@dataclass(frozen=True)
class _State(RuleState):
    model: _Model
    poses: px.Poses
    values: tuple[_Val | None, ...]
    weight: float


# --------------------------------------------------------------------------- model


def _split(text: str, nets: frozenset[str]) -> tuple[str, ...]:
    if text in nets or "+" not in text:
        return (text,)
    parts = tuple(text.split("+"))
    return parts if all(p in nets for p in parts) else (text,)


def _build(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    record: bool,
    declared: Mapping[str, Param] = PARAMS,
) -> _Model:
    ctx = with_overrides(ctx, static, intent, declared)
    names = frozenset(n.name for n in static.nets)
    pads: dict[str, list[tuple[int, int]]] = {}
    for row, fp in enumerate(static.footprints):
        for i, pad in enumerate(fp.pads):
            if pad.net is not None:
                pads.setdefault(pad.net, []).append((row, i))
    groups: list[_Group] = []
    for entry in approved(intent, SECTION):
        gid = str(entry.get("id", ""))
        items: list[_Item] = []
        for raw in px.as_list(entry.get("nets")):
            label = str(raw)
            parts = _split(label, names)
            if not all(p in names for p in parts):
                if record:
                    ctx.unknown(f"{SOFT_ID}:net_missing", f"group {gid}: {label} is not a net of the board")
                continue
            if any(len(pads.get(p, ())) < 2 for p in parts):
                if record:
                    ctx.unknown(f"{SOFT_ID}:degenerate_net", f"group {gid}: {label} has fewer than 2 pads")
                continue
            items.append(_Item(label, parts))
        keys = (group_key(f"{SECTION}/{gid}"),)
        skew_ref = ctx.limit_for("max_skew_mm", declared, keys) if "max_skew_mm" in declared else None
        length_ref = ctx.limit_for("max_length_mm", declared, keys) if "max_length_mm" in declared else None
        skew = None if skew_ref is None or float(skew_ref.value) < 0 else mm_to_nm(float(skew_ref.value))
        length = (
            None if length_ref is None or float(length_ref.value) <= 0 else mm_to_nm(float(length_ref.value))
        )
        groups.append(_Group(gid, tuple(items), skew, length, skew_ref, length_ref))
    row_groups: dict[int, set[int]] = {}
    for gi, g in enumerate(groups):
        for item in g.items:
            for part in item.nets:
                for row, _ in pads[part]:
                    row_groups.setdefault(row, set()).add(gi)
    return _Model(
        static.footprints,
        static.stackup.board_thickness,
        str(ctx.param("metric", PARAMS)) == "manhattan",
        float(ctx.param("skew_fraction", PARAMS)),
        {n: tuple(p) for n, p in pads.items()},
        tuple(groups),
        {r: tuple(sorted(s)) for r, s in row_groups.items()},
        ctx.limit_for("skew_fraction", PARAMS),
    )


# --------------------------------------------------------------------------- evaluation


def _net_len(model: _Model, net: str, pose: px.PoseGetter) -> _Len:
    members = model.pads[net]
    pts = [(px.pad_centre(model.fps[r], i, pose(r)), pose(r)[3]) for r, i in members]
    best_p, best_e = -1, -1
    ends = (members[0][0], members[0][0])
    at = pts[0][0]
    for a in range(len(pts)):
        for b in range(a + 1, len(pts)):
            (pa, sa), (pb, sb) = pts[a], pts[b]
            e = through_board(pa, sa, pb, sb, model.thickness)
            if model.manhattan:
                p = abs(pa[0] - pb[0]) + abs(pa[1] - pb[1]) + (model.thickness if sa != sb else 0)
            else:
                p = e
            if p > best_p:
                best_p, ends, at = p, (members[a][0], members[b][0]), pa
            best_e = max(best_e, e)
    return _Len(best_p, best_e, ends, at)


def _item_len(model: _Model, item: _Item, pose: px.PoseGetter) -> _Len:
    parts = [_net_len(model, n, pose) for n in item.nets]
    return _Len(sum(p.proxy for p in parts), sum(p.bound for p in parts), parts[0].ends, parts[0].at)


def _median(values: Sequence[int]) -> int:
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) // 2


def _cost(measured: int, limit: int) -> float:
    return (measured - limit) / (limit if limit > 0 else 1_000_000)


def _value(model: _Model, gi: int, pose: px.PoseGetter) -> _Val | None:
    g = model.groups[gi]
    if len(g.items) < 2 and g.max_length is None:
        return None
    lens = tuple(_item_len(model, it, pose) for it in g.items)
    hard = tuple(
        (i, v.bound - g.max_length)
        for i, v in enumerate(lens)
        if g.max_length is not None and v.bound > g.max_length
    )
    if len(lens) < 2:
        return _Val(0.0, 0, 0, 0, 0, lens, hard)
    proxies = [v.proxy for v in lens]
    longest = max(range(len(proxies)), key=lambda i: (proxies[i], -i))
    shortest = min(range(len(proxies)), key=lambda i: (proxies[i], i))
    spread = proxies[longest] - proxies[shortest]
    limit = g.skew if g.skew is not None else round(pp.frac(model.fraction) * _median(proxies))
    soft = _cost(spread, limit) if spread > limit else 0.0
    return _Val(soft, spread, limit, longest, shortest, lens, hard)


def _evaluate(model: _Model, pose: px.PoseGetter) -> tuple[_Val | None, ...]:
    return tuple(_value(model, gi, pose) for gi in range(len(model.groups)))


def _ids(model: _Model, rows: Sequence[int]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    fps = sorted({model.fps[r] for r in rows}, key=lambda f: f.key)
    return tuple(f.key for f in fps), tuple(f.ref for f in fps)


class _Base:
    version = 1
    needs: frozenset[str] = frozenset()

    def _model(self, static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> _Model:
        raise NotImplementedError

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        model = self._model(static, intent, ctx)
        poses = px.Poses.of(placement)
        return _State(model, poses, _evaluate(model, poses.at), ctx.weight)

    def _after(self, state: _State, move: Move) -> dict[int, _Val | None]:
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        pose = px.overlay(state.poses, new)
        found: set[int] = set()
        for r in move.rows:
            found.update(state.model.row_groups.get(r, ()))
        return {gi: _value(state.model, gi, pose) for gi in sorted(found)}

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        after = self._after(state, move)
        new = {
            r: (x, y, rot, side)
            for r, x, y, rot, side in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        values = tuple(after[i] if i in after else v for i, v in enumerate(state.values))
        return _State(state.model, state.poses.moved(new), values, state.weight)


class TimingProxy(_Base):
    id = SOFT_ID
    tier: Tier = "SOFT"
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS

    def _model(self, static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> _Model:
        return _build(static, intent, ctx, record=True)

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        model = self._model(static, intent, ctx)
        if not model.groups:
            ctx.not_applicable("no matched groups in the intent")
            return []
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for g, val in zip(model.groups, _evaluate(model, poses.at), strict=True):
            if val is None or val.spread <= val.limit:
                continue
            lo, hi = val.lens[val.shortest], val.lens[val.longest]
            ids, refs = _ids(model, (*hi.ends, *lo.ends))
            out.append(
                Violation(
                    SOFT_ID,
                    ids,
                    refs,
                    f"group:{g.id}",
                    val.spread,
                    val.limit,
                    "mm",
                    hi.at,
                    cost=val.soft,
                    limit_ref=g.skew_ref if g.skew is not None else model.fraction_ref,
                    nets=(g.items[val.longest].label, g.items[val.shortest].label),
                    extra={
                        "group": g.id,
                        "longest": g.items[val.longest].label,
                        "shortest": g.items[val.shortest].label,
                        "longest_nm": hi.proxy,
                        "shortest_nm": lo.proxy,
                        "move": model.fps[hi.ends[1]].ref,
                        "toward": model.fps[hi.ends[0]].ref,
                    },
                )
            )
        return out

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the weighted lint cost; only the groups that contain a moved part are recomputed."""
        assert isinstance(state, _State)
        after = self._after(state, move)
        old = math.fsum(v.soft for v in (state.values[i] for i in after) if v is not None)
        new = math.fsum(v.soft for v in after.values() if v is not None)
        return Delta(0, 0, state.weight * (new - old))

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the groups with at least two usable nets."""
        model = _build(static, intent, ctx, record=False)
        return sum(1 for g in model.groups if len(g.items) >= 2), len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e.get('group')}: placement spread {px.fmt_mm(v.measured)} mm "
            f"(limit {px.fmt_mm(v.limit or 0)} mm); "
            f"{e.get('longest')} is the longest, {e.get('shortest')} the shortest. "
            f"Move {e.get('move')} toward {e.get('toward')}."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        return [FixAction("move_to", {"ref": str(e.get("move", "")), "toward": str(e.get("toward", ""))})]


class TimingProxyMax(_Base):
    id = HARD_ID
    tier: Tier = "HARD"
    default_priority: Priority | None = None
    params: Mapping[str, Param] = HARD_PARAMS

    def _model(self, static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> _Model:
        return _build(static, intent, ctx, record=False, declared=HARD_PARAMS)

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        model = self._model(static, intent, ctx)
        if not any(g.max_length is not None for g in model.groups):
            ctx.not_applicable("no matched group with a maximum length in the intent")
            return []
        poses = px.Poses.of(placement)
        out: list[Violation] = []
        for g, val in zip(model.groups, _evaluate(model, poses.at), strict=True):
            if val is None or g.max_length is None:
                continue
            for i, magnitude in val.hard:
                item, ln = g.items[i], val.lens[i]
                ids, refs = _ids(model, ln.ends)
                out.append(
                    Violation(
                        HARD_ID,
                        ids,
                        refs,
                        f"group:{g.id}|net:{item.label}",
                        ln.bound,
                        g.max_length,
                        "mm",
                        ln.at,
                        magnitude=magnitude,
                        limit_ref=g.length_ref,
                        nets=(item.label,),
                        extra={"group": g.id, "net": item.label, "move": refs[-1], "toward": refs[0]},
                    )
                )
        return out

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        """Change of the HARD count and summed magnitude; only groups with a moved part are recomputed."""
        assert isinstance(state, _State)
        after = self._after(state, move)
        was = [v for v in (state.values[i] for i in after) if v is not None]
        now = [v for v in after.values() if v is not None]
        count = sum(len(v.hard) for v in now) - sum(len(v.hard) for v in was)
        mag = sum(m for v in now for _, m in v.hard) - sum(m for v in was for _, m in v.hard)
        return Delta(count, mag, 0.0)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the nets of groups that set a maximum length."""
        model = _build(static, intent, ctx, record=False, declared=HARD_PARAMS)
        return sum(len(g.items) for g in model.groups if g.max_length is not None), len(violations)

    def hint(self, v: Violation) -> str:
        e = v.extra
        return (
            f"{e.get('net')} cannot be shorter than {px.fmt_mm(v.measured)} mm (straight line) but its "
            f"maximum is {px.fmt_mm(v.limit or 0)} mm: move {e.get('move')} or {e.get('toward')} closer."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        return [FixAction("move_to", {"ref": str(e.get("move", "")), "toward": str(e.get("toward", ""))})]


REGISTRY.register(TimingProxy())
REGISTRY.register(TimingProxyMax())
