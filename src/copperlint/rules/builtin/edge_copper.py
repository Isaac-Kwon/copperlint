"""EDGE-COPPER: pad copper of an ordinary part closer to the board edge than the copper to edge clearance.

KiCad's design-rule check refuses copper within its edge clearance (0.5 mm unless the project says
otherwise), and a router keeps the same distance, so a pad inside that strip is an error at the end and hard
to reach before it. The placer reads the rule and keeps free parts out of the strip. The distance is that of
the pad's exact shape to the nearest board edge or cut-out; the part's nearest pad counts.

Left out: parts whose role is in ``skip_roles`` (connectors and mechanical parts are put at the edge on
purpose), parts with an approved anchor or an edge tab, and a part with copper outside the board, which
HARD-OUTLINE reports. A part may be given its own ``clearance_mm``; 0 turns the rule off for it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from copperlint.core.geometry import pad_copper_on_board, point_to_board
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Side,
    Tier,
    Violation,
)
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.builtin._outline import OutlineIndex, round_sqrt, seg_d2
from copperlint.rules.builtin._pad_copper import Pt, Rounded, depth2, rounded_pad, segment_shape
from copperlint.rules.builtin._parts import copper_pieces, fact_roles
from copperlint.rules.builtin.hard_outline import anchor_overhangs, outside_extent
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY

FIX_MARGIN_NM = 1_000

PARAMS: Mapping[str, Param] = {
    "clearance_mm": Param(
        0.5,
        "mm",
        "KiCad's default copper to board edge clearance; set it to the project's value",
        minimum=0.0,
        keys=frozenset({"part"}),
        stricter="higher",
    ),
    "skip_roles": Param(
        "connector,mechanical",
        "none",
        "part roles the rule leaves out: most pads within 0.5 mm of the edge on 31 public boards belong to "
        "connectors and mounting holes, which are put there on purpose",
    ),
}

Box = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class _Shape:
    """One convex piece of pad copper around the footprint origin; ``box`` in nm, rounded outwards."""

    pad: int
    shape: Rounded
    box: Box


@dataclass(frozen=True, slots=True)
class _Near:
    gap: int
    """Copper to edge (nm), below the part's limit."""
    pad: int
    seg: int
    """Index of the outline segment."""


def _shape(pad: int, r: Rounded) -> _Shape:
    xs, ys = [p[0] for p in r.core], [p[1] for p in r.core]
    box = (
        (min(xs) - r.r2) // 2,
        (min(ys) - r.r2) // 2,
        -((-max(xs) - r.r2) // 2),
        -((-max(ys) - r.r2) // 2),
    )
    return _Shape(pad, r, box)


@dataclass(frozen=True)
class _Cfg:
    cache: ShapeCache
    idx: OutlineIndex
    segs: tuple[Rounded, ...]
    limits: tuple[int, ...]
    """Clearance (nm) per row; 0 when the row is not checked."""
    refs: tuple[Limit, ...]
    weight: float
    shapes: dict[tuple[int, int, int], tuple[_Shape, ...]] = field(default_factory=lambda: {})
    """Copper pieces per ``(row, rot, side)``, built on first use. Memoisation only."""

    def copper(self, row: int, rot: int, side: int) -> tuple[_Shape, ...]:
        key = (row, rot, side)
        hit = self.shapes.get(key)
        if hit is None:
            out: list[_Shape] = []
            for k, pad in enumerate(self.cache.static.footprints[row].pads):
                if pad.kind is PadKind.NPTH or not self.cache.pads(row, 0, 0, rot, side)[k][0]:
                    continue
                r = rounded_pad(pad, rot, side)
                if r is not None:
                    out.append(_shape(k, r))
                    continue
                for poly in pad_copper_on_board(pad, 0, 0, rot, side):  # a custom pad: its sides
                    ring = [(2 * int(x), 2 * int(y)) for x, y in poly.pts.tolist()]
                    out += [
                        _shape(k, segment_shape(a, b)) for a, b in zip(ring, ring[1:] + ring[:1], strict=True)
                    ]
            hit = self.shapes[key] = tuple(out)
        return hit


@dataclass(frozen=True)
class _State(RuleState):
    cfg: _Cfg
    near: tuple[_Near | None, ...]


def _nearest(cfg: _Cfg, row: int, x: int, y: int, rot: int, side: int) -> _Near | None:
    """The part's pad nearest to an edge when it is closer than the limit and no copper is outside."""
    limit = cfg.limits[row]
    shapes = cfg.copper(row, rot, side) if limit > 0 else ()
    if not shapes:
        return None
    idx = cfg.idx
    whole = (
        min(s.box[0] for s in shapes) + x,
        min(s.box[1] for s in shapes) + y,
        max(s.box[2] for s in shapes) + x,
        max(s.box[3] for s in shapes) + y,
    )
    if not idx.near_edges(whole, limit):
        return None
    best: _Near | None = None
    for s in shapes:
        x0, y0, x1, y1 = s.box[0] + x, s.box[1] + y, s.box[2] + x, s.box[3] + y
        hits = np.flatnonzero(  # pyright: ignore[reportUnknownMemberType]
            (idx.sx1 >= x0 - limit)
            & (idx.sx0 <= x1 + limit)
            & (idx.sy1 >= y0 - limit)
            & (idx.sy0 <= y1 + limit)
        ).tolist()
        for k in hits:
            gap = max(0, div_round(-depth2(cfg.segs[k], s.shape, 2 * x, 2 * y), 2))
            if gap < limit and (best is None or gap < best.gap):
                best = _Near(gap, s.pad, k)
    if best is not None and outside_extent(idx, copper_pieces(cfg.cache, row, x, y, rot, side)) > 0:
        return None  # HARD-OUTLINE reports it
    return best


def _cost(near: _Near | None, limit: int) -> float:
    return 0.0 if near is None else (limit - near.gap) / limit


class EdgeCopper:
    id = "EDGE-COPPER"
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        ctx = with_overrides(ctx, static, intent, PARAMS)
        refs = tuple(ctx.limit_for("clearance_mm", PARAMS, (part_key(fp),)) for fp in static.footprints)
        skip = {r.strip() for r in str(ctx.param("skip_roles", PARAMS)).split(",") if r.strip()}
        roles = fact_roles(ctx.facts)
        anchored = anchor_overhangs(static, intent)
        slot = ctx.facts.get("slot_outline") is True  # a group built beside the board: no board edge
        limits = tuple(
            0
            if slot or fp.edge_tab is not None or i in anchored or roles.get(fp.key) in skip
            else mm_to_nm(float(refs[i].value))
            for i, fp in enumerate(static.footprints)
        )
        idx = OutlineIndex(placement.outline)
        ends = zip(idx.ax.tolist(), idx.ay.tolist(), idx.bx.tolist(), idx.by.tolist(), strict=True)
        segs = tuple(segment_shape((2 * ax, 2 * ay), (2 * bx, 2 * by)) for ax, ay, bx, by in ends)
        cfg = _Cfg(ShapeCache(static), idx, segs, limits, refs, ctx.weight)
        poses = zip(
            placement.x.tolist(),
            placement.y.tolist(),
            placement.rot.tolist(),
            placement.side.tolist(),
            strict=True,
        )
        return _State(cfg, tuple(_nearest(cfg, i, *pose) for i, pose in enumerate(poses)))

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        out: list[Violation] = []
        for i, fp in enumerate(static.footprints):
            near = st.near[i]
            if near is None:
                continue
            limit = st.cfg.limits[i]
            pose = (int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i]))
            pad = fp.pads[near.pad]
            at = point_to_board(pad.at, *pose)
            sides = st.cfg.cache.pads(i, 0, 0, 0, pose[3])[near.pad][0]
            side: Side = "both" if len(sides) == 2 else ("bottom" if 1 in sides else "top")
            locked = bool(placement.locked[i])
            out.append(
                Violation(
                    self.id,
                    (fp.key,),
                    (fp.ref,),
                    "pad",
                    near.gap,
                    limit,
                    "mm",
                    at,
                    cost=_cost(near, limit),
                    side=side,
                    nets=() if pad.net is None else (pad.net,),
                    pins=(f"{fp.ref}.{pad.number}",),
                    extra={
                        "ref": fp.ref,
                        "pin": f"{fp.ref}.{pad.number}",
                        "locked": locked,
                        "shift": None if locked else self._shift(st.cfg, i, pose, near, at),
                    },
                    limit_ref=st.cfg.refs[i],
                )
            )
        return out

    @staticmethod
    def _shift(cfg: _Cfg, row: int, pose: tuple[int, int, int, int], near: _Near, at: Pt) -> Pt | None:
        """The move away from the nearest edge that restores the clearance, if it does."""
        a = (int(cfg.idx.ax[near.seg]), int(cfg.idx.ay[near.seg]))
        b = (int(cfg.idx.bx[near.seg]), int(cfg.idx.by[near.seg]))
        d2, q = seg_d2(at, a, b)
        norm = round_sqrt(d2)
        if norm == 0:
            return None
        length = cfg.limits[row] - near.gap + FIX_MARGIN_NM
        fx, fy = (at[0] - q[0]) * length / norm, (at[1] - q[1]) * length / norm
        dx, dy = div_round(fx.numerator, fx.denominator), div_round(fy.numerator, fy.denominator)
        moved = (pose[0] + dx, pose[1] + dy, pose[2], pose[3])
        clear = _nearest(cfg, row, *moved) is None
        inside = outside_extent(cfg.idx, copper_pieces(cfg.cache, row, *moved)) == 0
        return (dx, dy) if clear and inside else None

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the checked parts that have a pad with copper."""
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        checked = sum(
            1
            for fp, limit in zip(static.footprints, st.cfg.limits, strict=True)
            if limit > 0 and any(p.kind is not PadKind.NPTH for p in fp.pads)
        )
        return checked, len(violations)

    def _new(self, st: _State, move: Move) -> list[_Near | None]:
        return [
            _nearest(st.cfg, r, x, y, rot, sd)
            for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        ]

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        limits = state.cfg.limits
        soft = 0.0
        for r, new in zip(move.rows, self._new(state, move), strict=True):
            soft += _cost(new, limits[r]) - _cost(state.near[r], limits[r])
        return Delta(0, 0, state.cfg.weight * soft)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        near = list(state.near)
        for r, new in zip(move.rows, self._new(state, move), strict=True):
            near[r] = new
        return _State(state.cfg, tuple(near))

    def hint(self, v: Violation) -> str:
        text = (
            f"{v.extra['pin']} copper is {nm_to_mm(v.measured):g} mm from the board edge; "
            f"{nm_to_mm(v.limit or 0):g} mm wanted."
        )
        return text + (" (locked)" if v.extra.get("locked") else "")

    def fix_actions(self, v: Violation) -> list[FixAction]:
        shift = v.extra.get("shift")
        if shift is None:
            return []
        dx, dy = shift
        return [
            FixAction("move_inward", {"ref": v.extra["ref"], "dx_mm": nm_to_mm(dx), "dy_mm": nm_to_mm(dy)})
        ]


REGISTRY.register(EdgeCopper())
