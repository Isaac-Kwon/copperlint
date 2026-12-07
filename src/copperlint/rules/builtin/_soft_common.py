"""Helpers shared by the placement SOFT rules (wirelength, crossings, spacing, side). Pure; no I/O.

Reads the derived facts document (``ctx.facts``) defensively: a missing section means "unknown", never a
guess. Everything here is integer arithmetic on nanometres.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from copperlint.core.geometry import area2, point_to_board, to_board
from copperlint.core.model import BoardStatic, Footprint, Placement, Point, Polygon
from copperlint.rules.base import RuleContext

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


def polygon_box(polys: Sequence[Polygon]) -> tuple[int, int, int, int]:
    lo = np.min([p.pts.min(axis=0) for p in polys], axis=0)
    hi = np.max([p.pts.max(axis=0) for p in polys], axis=0)
    return (int(lo[0]), int(lo[1]), int(hi[0]), int(hi[1]))


def courtyard_l0(static: BoardStatic) -> int:
    """``isqrt(sum of mount courtyard areas)`` in nm: a size constant of the board's parts."""
    total = 0
    for fp in static.footprints:
        for poly in fp.courtyard_mount:
            total += abs(area2(poly)) // 2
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


def resolve_token(intent: Mapping[str, Any], static: BoardStatic, token: str) -> int | None:
    """Row of the component an intent token names: alias table first, then the reference designator."""
    table = intent.get("components")
    entry: object = table.get(token) if isinstance(table, Mapping) else None  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if isinstance(entry, Mapping):
        spec: Mapping[str, Any] = entry  # pyright: ignore[reportUnknownVariableType]
        for field in ("sym_path", "fp_uuid", "ref"):
            want = spec.get(field)
            if want is None:
                continue
            for row, fp in enumerate(static.footprints):
                have = {"sym_path": fp.symbol_path, "fp_uuid": fp.fp_uuid, "ref": fp.ref}[field]
                if have == want:
                    return row
            return None
        return None
    for row, fp in enumerate(static.footprints):
        if fp.ref == token:
            return row
    return None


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
