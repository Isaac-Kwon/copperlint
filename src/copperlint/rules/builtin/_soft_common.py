"""Helpers shared by the placement SOFT rules (wirelength, crossings, spacing, side). Pure; no I/O.

Reads the derived facts document (``ctx.facts``) defensively: a missing section means "unknown", never a
guess. Everything here is integer arithmetic on nanometres.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np

from copperlint.core.geometry import area2, pad_box_on_board, point_to_board, to_board
from copperlint.core.model import BoardStatic, Footprint, Outline, Placement, Point, Polygon
from copperlint.core.units import KERNEL_LIMIT_NM
from copperlint.rules.allowance import allowance_specs, resolve_allowances
from copperlint.rules.base import InstanceKey, RuleContext
from copperlint.rules.builtin._outline import OutlineIndex
from copperlint.rules.registry import AllowanceSpec, load_catalog

Pose = tuple[int, int, int, int]
"""``(x, y, rot, side)`` of one footprint row, board-local nm / mdeg / 0 top, 1 bottom."""

PLANE_FREE_KINDS = ("signal", "power", "ground")


def poses(placement: Placement) -> tuple[Pose, ...]:
    return tuple(
        (int(x), int(y), int(r), int(s))
        for x, y, r, s in zip(
            placement.x.tolist(),
            placement.y.tolist(),
            placement.rot.tolist(),
            placement.side.tolist(),
            strict=True,
        )
    )


def pad_centres(fp: Footprint, pose: Pose) -> tuple[Point, ...]:
    x, y, rot, side = pose
    return tuple(point_to_board(p.at, x, y, rot, side) for p in fp.pads)


def mount_polygons(fp: Footprint, pose: Pose) -> tuple[Polygon, ...]:
    """Mount-side courtyard of ``fp`` on the board (it lies on the part's own side)."""
    x, y, rot, side = pose
    return tuple(Polygon(to_board(p.pts, x, y, rot, side)) for p in fp.courtyard_mount)


@dataclass(frozen=True, slots=True)
class Fence:
    """The outline index and the part keys a person allowed to leave HARD-OUTLINE (they count as on board)."""

    idx: OutlineIndex
    allowed: frozenset[str] = frozenset()


@lru_cache(maxsize=1)
def _outline_specs() -> dict[str, AllowanceSpec]:
    return allowance_specs(load_catalog())


def outline_allowed(static: BoardStatic, intent: Mapping[str, Any]) -> frozenset[str]:
    """Keys of the footprints that have a usable HARD-OUTLINE allowance."""
    if not intent.get("limits"):
        return frozenset()
    keys = {
        a.key for a in resolve_allowances(static, intent, _outline_specs()).rows if a.rule == "HARD-OUTLINE"
    }
    return frozenset(fp.key for fp in static.footprints if InstanceKey("part", fp.key).text() in keys)


def outline_index(
    outline: Outline, static: BoardStatic | None = None, intent: Mapping[str, Any] | None = None
) -> Fence | None:
    """Fence for ``off_board``; ``None`` when the board has no outline. A part with a HARD-OUTLINE allowance
    is never counted off the board: HARD no longer prices it, so leaving must stay priced here."""
    if len(outline.outer.pts) < 3:
        return None
    allowed: frozenset[str] = frozenset()
    if static is not None and intent is not None:
        allowed = outline_allowed(static, intent)
    return Fence(OutlineIndex(outline), allowed)


def off_board(fp: Footprint, pose: Pose, idx: Fence | None) -> bool:
    """True when the area ``fp`` covers at ``pose`` meets no point of the outline's region.

    A covering box that comes near any edge counts as on the board (conservative), and so does a part
    that covers nothing or one allowed to leave the outline. Without an outline nothing is off the board.
    """
    if idx is None or fp.key in idx.allowed:
        return False
    # imported here: _extent builds on this module
    from copperlint.rules.builtin._extent import cover

    polys = cover(fp, pose)
    return bool(polys) and all(_box_off(polygon_box((p,)), idx.idx) for p in polys)


def _box_off(box: tuple[int, int, int, int], idx: OutlineIndex) -> bool:
    x0, y0, x1, y1 = box
    ox0, oy0, ox1, oy1 = idx.bbox
    if x1 < ox0 or x0 > ox1 or y1 < oy0 or y0 > oy1:
        return True
    # not disjoint from the outer box: off only when no edge is near and a corner is outside the region
    if not idx.fast or max(abs(x0), abs(y0)) >= KERNEL_LIMIT_NM // 2:
        return False
    return not idx.near_edges(box, 1) and not idx.inside_region((x0, y0))


def polygon_box(polys: Sequence[Polygon]) -> tuple[int, int, int, int]:
    lo = np.min([p.pts.min(axis=0) for p in polys], axis=0)
    hi = np.max([p.pts.max(axis=0) for p in polys], axis=0)
    return (int(lo[0]), int(lo[1]), int(hi[0]), int(hi[1]))


def _pad_hull_area(fp: Footprint) -> int:
    """Area of the bounding box of a footprint's pad boxes (pose-independent: upright, top side)."""
    boxes = [pad_box_on_board(p, 0, 0, 0, 0).pts for p in fp.pads]
    if not boxes:
        return 0
    lo = np.min([b.min(axis=0) for b in boxes], axis=0)
    hi = np.max([b.max(axis=0) for b in boxes], axis=0)
    return int(hi[0] - lo[0]) * int(hi[1] - lo[1])


def courtyard_l0(static: BoardStatic, outline: Outline | None = None) -> int:
    """``isqrt(sum of part areas)`` in nm: a size constant of the board's parts.

    A part's area is its mount courtyard area. A part without a courtyard (some libraries draw none; one
    corpus board has a single courtyard in 437 parts) counts the box around its pads instead, and when no
    part has any area the board outline area stands in, so the normaliser stays finite, and the same for
    every placement.
    """
    total = 0
    for fp in static.footprints:
        if fp.courtyard_mount:
            total += sum(abs(area2(poly)) // 2 for poly in fp.courtyard_mount)
        else:
            total += _pad_hull_area(fp)
    if total == 0 and outline is not None:
        total = abs(area2(outline.outer)) // 2
    return math.isqrt(total)


# --------------------------------------------------------------------------- facts


def fact_nets(facts: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(n["name"]): n for n in facts.get("nets", ())}


def fact_components(facts: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(c["id"]): c for c in facts.get("components", ())}


def net_pad_index(static: BoardStatic) -> dict[str, list[tuple[int, int]]]:
    """Net name to ``(row, pad index)`` list in pin order (footprint key, pad index)."""
    out: dict[str, list[tuple[int, int]]] = {}
    for row, fp in enumerate(static.footprints):
        for pi, pad in enumerate(fp.pads):
            if pad.net is not None:
                out.setdefault(pad.net, []).append((row, pi))
    return out


def routable_nets(
    static: BoardStatic, ctx: RuleContext
) -> tuple[list[tuple[str, list[tuple[int, int]]]], list[str]]:
    """Non-plane nets with at least 2 pads, sorted by name, and the sorted names of the excluded plane nets.

    Net kind and plane flag come from the facts. A net the facts do not list is treated as a signal net and
    reported once as unknown (nothing is guessed from the net name here).
    """
    facts = fact_nets(ctx.facts)
    pads = net_pad_index(static)
    included: list[tuple[str, list[tuple[int, int]]]] = []
    excluded: list[str] = []
    missing: list[str] = []
    for name in sorted(pads):
        info = facts.get(name)
        if info is None:
            missing.append(name)
            kind, plane = "signal", False
        else:
            kind, plane = str(info["kind"]), bool(info["plane_net"])
        if kind not in PLANE_FREE_KINDS:
            continue
        if plane:
            excluded.append(name)
            continue
        if len(pads[name]) >= 2:
            included.append((name, pads[name]))
    if missing:
        ctx.unknown("facts", f"{len(missing)} nets have no entry in the facts; treated as signal nets")
    return included, excluded


# --------------------------------------------------------------------------- intent


def approved(entries: object) -> list[Mapping[str, Any]]:
    """Intent entries with ``status: approved`` (proposed entries are ignored)."""
    if not isinstance(entries, list):
        return []
    out: list[Mapping[str, Any]] = []
    for e in entries:  # pyright: ignore[reportUnknownVariableType]
        if isinstance(e, Mapping) and e.get("status") == "approved":  # pyright: ignore[reportUnknownMemberType]
            out.append(e)  # pyright: ignore[reportUnknownArgumentType]
    return out


def convex_hull(points: Sequence[Point]) -> list[Point]:
    """Andrew's monotone chain, exact ints; collinear points are dropped."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts

    def cross(o: Point, a: Point, b: Point) -> int:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[Point] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[Point] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]
