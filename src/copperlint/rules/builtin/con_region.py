"""CON-REGION: parts keep out of, or stay inside, a region a planner draws.

An entry lists the parts (``components``, or ``["*"]`` for every part except ``relative_to``, mechanical and
do-not-populate parts), a ``mode`` (``keep_out`` or ``keep_in``) and a polygon in mm. The polygon is in KiCad
board coordinates (``frame: board``, the default) or in the footprint frame of ``relative_to``
(``frame: part``): it then moves and turns with that part, so an antenna keep-out follows its module.

Every part is tested with its courtyard (``basis: courtyard``, the default; the box around its pads when it
has none) or with its pad boxes (``basis: pads``). For ``keep_out`` the depth is how far the part reaches into
the region (the shortest way out), for ``keep_in`` how far it lies outside it. A part is one finding when its
depth is more than ``tol_mm`` (default 0); the cost is ``1 + depth / L0`` with ``L0`` the size constant of the
board's parts. Placement-stage and exact: a move only changes the items of the moved parts, and of every
part of the entry when the moved part is ``relative_to``.

Use the named rule instead for parts of an approved partition kept in its region (PART-AD), or board rule
areas (HARD-KEEPOUT); the intent linter reports those entries as duplicates.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import numpy as np

from copperlint.core.geometry import outline_of, outside_distance, pad_box_on_board, penetration, to_board
from copperlint.core.model import BoardStatic, Placement, Polygon, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import FixAction, Param, RuleContext, Violation
from copperlint.rules.builtin._con import (
    ConRule,
    Entry,
    FieldError,
    Item,
    PoseOf,
    Val,
    choice,
    component_rows,
    mm,
    mm_field,
    part_row,
    sides_of,
    skip,
    usable_entries,
)
from copperlint.rules.builtin._extent import cover
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._soft_common import courtyard_l0, poses
from copperlint.rules.registry import REGISTRY

RULE_ID = "CON-REGION"

PARAMS: Mapping[str, Param] = {
    "tol_mm": Param(
        0.0,
        "mm",
        "provisional default: no intrusion is accepted; an entry's own tol_mm wins",
        minimum=0.0,
    ),
}


@dataclass(frozen=True, slots=True)
class RegionItem(Item):
    part: int
    rel: int | None
    mode: str
    poly: Polygon
    """Region in board-local nm (frame board) or in the footprint frame of ``rel`` (frame part)."""
    basis: str
    tol_nm: int


@dataclass(frozen=True, slots=True)
class _Aux:
    l0: int


def region_at(it: RegionItem, pose: PoseOf) -> Polygon:
    if it.rel is None:
        return it.poly
    x, y, rot, side = pose(it.rel)
    return Polygon(to_board(it.poly.pts, x, y, rot, side))


def part_polygons(static: BoardStatic, it: RegionItem, pose: PoseOf) -> tuple[Polygon, ...]:
    fp = static.footprints[it.part]
    x, y, rot, side = pose(it.part)
    if it.basis == "pads":
        return tuple(pad_box_on_board(p, x, y, rot, side) for p in fp.pads)
    return cover(fp, (x, y, rot, side))


def depth_of(it: RegionItem, polys: Sequence[Polygon], region: Polygon) -> int:
    if it.mode == "keep_out":
        return max((penetration(p, region) for p in polys), default=0)
    outline = outline_of(region)
    return max((outside_distance(p, outline) for p in polys), default=0)


def _polygon(entry: Entry, origin: tuple[int, int], frame: str) -> Polygon:
    raw = as_list(entry.data.get("polygon_mm"))
    if len(raw) < 3:
        raise FieldError("polygon_mm needs at least 3 points")
    pts: list[tuple[int, int]] = []
    for item in raw:
        p = cast("list[Any]", item) if isinstance(item, list) else []
        if len(p) != 2 or any(isinstance(c, bool) or not isinstance(c, (int, float)) for c in p):
            raise FieldError("polygon_mm points must be [x, y] in mm")
        x, y = mm_to_nm(p[0]), mm_to_nm(p[1])
        pts.append((x - origin[0], y - origin[1]) if frame == "board" else (x, y))
    poly = Polygon(np.array(pts, dtype=np.int64))
    twice = sum(
        pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
        for i in range(len(pts))
    )
    if twice == 0:
        raise FieldError("polygon_mm has no area")
    return poly


class ConRegion(ConRule):
    id = RULE_ID
    unit = "mm"
    params: Mapping[str, Param] = PARAMS

    def build(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        record: bool,
    ) -> tuple[list[Any], Any]:
        default_tol = mm_to_nm(float(ctx.param("tol_mm", PARAMS)))
        pose = poses(placement)
        out: list[Any] = []
        for entry in usable_entries(RULE_ID, static, intent, ctx, record):
            try:
                mode = choice(entry, "mode", ("keep_in", "keep_out"))
                frame = choice(entry, "frame", ("board", "part"), "board")
                basis = choice(entry, "basis", ("courtyard", "pads"), "courtyard")
                tol = mm_field(entry, "tol_mm")
                tol = default_tol if tol is None else tol
                poly = _polygon(entry, static.origin, frame)
                rel: int | None = None
                if frame == "part":
                    rel = part_row(static, intent, entry.data.get("relative_to"), "relative_to")
                parts = component_rows(
                    static,
                    intent,
                    ctx,
                    entry,
                    frozenset() if rel is None else frozenset((rel,)),
                    record=record,
                    rule_id=RULE_ID,
                )
            except FieldError as exc:
                skip(RULE_ID, entry, ctx, record, str(exc))
                continue
            for row in parts:
                it = RegionItem(
                    entry, (row,) if rel is None else (row, rel), row, rel, mode, poly, basis, tol
                )
                if record and not part_polygons(static, it, pose.__getitem__):
                    ctx.unknown(
                        "courtyard_missing",
                        f"{entry.ref}: {static.footprints[row].ref} has no courtyard and no pads",
                        (static.footprints[row].ref,),
                        (static.footprints[row].key,),
                    )
                out.append(it)
        return out, _Aux(courtyard_l0(static, placement.outline))

    def measure(self, static: BoardStatic, aux: Any, item: Any, pose: PoseOf) -> Val:
        it: RegionItem = item
        polys = part_polygons(static, it, pose)
        if not polys:
            return Val(0, 0.0)
        depth = depth_of(it, polys, region_at(it, pose))
        if depth > it.tol_nm:
            return Val(depth, 1.0 + depth / max(aux.l0, 1))
        return Val(depth, 0.0)

    def violation(
        self, static: BoardStatic, placement: Placement, aux: Any, item: Any, val: Val, pose: PoseOf
    ) -> Violation:
        it: RegionItem = item
        fp = static.footprints[it.part]
        polys = part_polygons(static, it, pose)
        region = region_at(it, pose)
        lo = np.min([p.pts.min(axis=0) for p in polys], axis=0)
        hi = np.max([p.pts.max(axis=0) for p in polys], axis=0)
        rlo, rhi = region.pts.min(axis=0), region.pts.max(axis=0)
        px0, py0, px1, py1 = int(lo[0]), int(lo[1]), int(hi[0]), int(hi[1])
        rx0, ry0, rx1, ry1 = int(rlo[0]), int(rlo[1]), int(rhi[0]), int(rhi[1])
        if it.mode == "keep_out":
            ways = [
                (px1 - rx0, -(px1 - rx0), 0),
                (rx1 - px0, rx1 - px0, 0),
                (py1 - ry0, 0, -(py1 - ry0)),
                (ry1 - py0, 0, ry1 - py0),
            ]
            _, dx, dy = min(ways, key=lambda w: w[0])
        else:
            dx = max(0, rx0 - px0) - max(0, px1 - rx1)
            dy = max(0, ry0 - py0) - max(0, py1 - ry1)
        rel = static.footprints[it.rel].ref if it.rel is not None else ""
        return Violation(
            RULE_ID,
            (fp.key,),
            (fp.ref,),
            f"{it.entry.id}/{fp.key}",
            val.measured,
            it.tol_nm,
            "mm",
            ((px0 + px1) // 2, (py0 + py1) // 2),
            cost=val.cost,
            side=sides_of(it.rows[:1], pose),
            extra={
                "entry": it.entry.ref,
                "mode": it.mode,
                "relative_to": rel,
                "dx": dx,
                "dy": dy,
                "locked": bool(placement.locked[it.part]),
            },
            limit_ref=it.entry.limit("tol_mm", mm(it.tol_nm)),
        )

    def hint(self, v: Violation) -> str:
        e = v.extra
        where = f" (it follows {e['relative_to']})" if e.get("relative_to") else ""
        if e.get("mode") == "keep_out":
            return (
                f"{v.refs[0]} reaches {mm(v.measured):.3f} mm into the keep-out of {e.get('entry')}{where}."
            )
        return f"{v.refs[0]} lies {mm(v.measured):.3f} mm outside the keep-in of {e.get('entry')}{where}."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        if e.get("locked"):
            return []
        tool = "move_out" if e.get("mode") == "keep_out" else "move_inward"
        return [
            FixAction(
                tool,
                {"ref": v.refs[0], "dx_mm": int(e.get("dx", 0)) / 1e6, "dy_mm": int(e.get("dy", 0)) / 1e6},
            )
        ]


REGISTRY.register(ConRegion())
