"""Approved design intent as shapes for the board view. Pure: no I/O.

Groups are the convex hull of their members, anchors a diamond at the anchored position plus the outline
edge they belong to, partitions, height zones, keepouts and CON-REGION constraints their polygons. Only
approved entries are drawn; a token that names no single part is left out. Points are board-local nm and
become KiCad board millimetres in :func:`to_wire`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import numpy as np

from copperlint.core.geometry import to_board
from copperlint.core.model import BoardStatic, Placement, Point, Polygon
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.intent.evidence import stale_parts
from copperlint.rules.builtin._extent import cover, hull_points
from copperlint.rules.builtin._intent import approved, as_map, resolve_token

__all__ = ["Shape", "intent_shapes", "to_wire"]

PIN_HALF_NM = 600_000
"""Half diagonal of the anchor diamond."""


@dataclass(frozen=True, slots=True, order=True)
class Shape:
    kind: str
    """``anchor``, ``group``, ``keepout``, ``partition`` or ``region``."""
    entry: str
    """Reference text of the intent entry."""
    points: tuple[Point, ...]
    closed: bool = True
    """``False`` for the edge mark of an anchor (a line)."""


def _list(x: object) -> list[object]:
    return cast("list[object]", x) if isinstance(x, list) else []


def _number(x: object) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _ring(raw: object) -> list[Point]:
    """``[[x, y], ...]`` in mm as nm points; empty when it is not a polygon."""
    out: list[Point] = []
    for item in _list(raw):
        pair = _list(item)
        if len(pair) != 2:
            return []
        x, y = _number(pair[0]), _number(pair[1])
        if x is None or y is None:
            return []
        out.append((mm_to_nm(x), mm_to_nm(y)))
    return out if len(out) >= 3 else []


class _Board:
    def __init__(self, static: BoardStatic, placement: Placement, intent: Mapping[str, Any]) -> None:
        self.static, self.placement, self.intent = static, placement, intent

    def row(self, token: object) -> int | None:
        return resolve_token(self.static, self.intent, token) if isinstance(token, str) else None

    def pose(self, i: int) -> tuple[int, int, int, int]:
        p = self.placement
        return int(p.x[i]), int(p.y[i]), int(p.rot[i]), int(p.side[i])

    def cover(self, i: int) -> tuple[Polygon, ...]:
        return cover(self.static.footprints[i], self.pose(i))

    def local(self, points: Sequence[Point]) -> tuple[Point, ...]:
        """KiCad board coordinates to board-local ones."""
        ox, oy = self.static.origin
        return tuple((x - ox, y - oy) for x, y in points)


def _groups(b: _Board) -> list[Shape]:
    out: list[Shape] = []
    for e in approved(b.intent, "groups"):
        rows = sorted({r for t in _list(e.get("components")) if (r := b.row(t)) is not None})
        hull = hull_points([p for r in rows for p in b.cover(r)])
        if len(hull) >= 3:
            out.append(Shape("group", f"groups/{e.get('id')}", tuple(hull)))
    return out


def _anchors(b: _Board) -> list[Shape]:
    out: list[Shape] = []
    outline = b.placement.outline.outer.pts
    ex0, ey0 = (int(v) for v in outline.min(axis=0))
    ex1, ey1 = (int(v) for v in outline.max(axis=0))
    for e in approved(b.intent, "anchors"):
        row = b.row(e.get("component"))
        if row is None:
            continue
        ref = f"anchors/{e.get('id')}"
        x, y = b.pose(row)[:2]
        at = _list(e.get("at_mm"))
        if len(at) == 2:
            ax, ay = _number(at[0]), _number(at[1])
            if ax is not None and ay is not None:
                x, y = b.local([(mm_to_nm(ax), mm_to_nm(ay))])[0]
        h = PIN_HALF_NM
        out.append(Shape("anchor", ref, ((x, y - h), (x + h, y), (x, y + h), (x - h, y))))
        edge = e.get("edge")
        pts = [(int(u), int(v)) for p in b.cover(row) for u, v in p.pts.tolist()]
        if edge not in ("N", "E", "S", "W") or not pts:
            continue
        ov = mm_to_nm(_number(e.get("overhang_mm")) or 0.0)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        if edge in ("N", "S"):
            at_y = ey0 - ov if edge == "N" else ey1 + ov
            line = ((min(xs), at_y), (max(xs), at_y))
        else:
            at_x = ex0 - ov if edge == "W" else ex1 + ov
            line = ((at_x, min(ys)), (at_x, max(ys)))
        out.append(Shape("anchor", ref, line, closed=False))
    return out


def _partitions(b: _Board) -> list[Shape]:
    return [
        Shape("partition", f"partitions/{e.get('id')}", b.local(ring))
        for e in approved(b.intent, "partitions")
        if (ring := _ring(e.get("region_mm")))
    ]


def _height_zones(b: _Board) -> list[Shape]:
    board = as_map(b.intent.get("board"))
    if board.get("status") != "approved":
        return []
    out: list[Shape] = []
    for zone in _list(board.get("height_zones")):
        z = as_map(zone)
        if ring := _ring(z.get("polygon_mm")):
            out.append(Shape("region", f"board/height_zones/{z.get('id')}", b.local(ring)))
    return out


def _constraint_regions(b: _Board) -> list[Shape]:
    out: list[Shape] = []
    for e in approved(b.intent, "constraints"):
        ring = _ring(e.get("polygon_mm"))
        if e.get("kind") != "CON-REGION" or not ring or stale_parts(e, b.static):
            continue
        if e.get("frame") == "part":
            row = b.row(e.get("relative_to"))
            if row is None:
                continue
            x, y, rot, side = b.pose(row)
            moved = to_board(np.array(ring, dtype=np.int64), x, y, rot, side)
            points = tuple((int(u), int(v)) for u, v in moved.tolist())
        else:
            points = b.local(ring)
        out.append(Shape("region", f"constraints/{e.get('id')}", points))
    return out


def _keepouts(b: _Board) -> list[Shape]:
    """The board rule areas of the entry's name, or the courtyard of its part."""
    out: list[Shape] = []
    for e in approved(b.intent, "keepouts"):
        polys: list[Polygon] = []
        if isinstance(name := e.get("rule_area"), str):
            polys = [a.polygon for a in b.static.rule_areas if a.name == name]
        elif (row := b.row(e.get("courtyard_of"))) is not None:
            polys = list(b.cover(row))
        for p in polys:
            points = tuple((int(u), int(v)) for u, v in p.pts.tolist())
            out.append(Shape("keepout", f"keepouts/{e.get('id')}", points))
    return out


def intent_shapes(static: BoardStatic, placement: Placement, intent: Mapping[str, Any]) -> list[Shape]:
    """Every shape of the approved entries, sorted by ``(kind, entry, points)``."""
    b = _Board(static, placement, intent)
    parts = (_groups, _anchors, _partitions, _height_zones, _constraint_regions, _keepouts)
    return sorted(shape for part in parts for shape in part(b))


def to_wire(static: BoardStatic, shapes: Sequence[Shape]) -> list[dict[str, Any]]:
    """The shapes with points in KiCad board millimetres (the frame of ``board-meta``)."""
    ox, oy = static.origin
    return [
        {
            "kind": s.kind,
            "entry": s.entry,
            "closed": s.closed,
            "points_mm": [[nm_to_mm(x + ox), nm_to_mm(y + oy)] for x, y in s.points],
        }
        for s in shapes
    ]
