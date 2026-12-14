"""Test point generator: legal test points stay; each one that is too close or off the board goes to the
nearest free site.

The first part is the reference and never moves. Parts are taken in entry order; one that is on the outline
and at least the pitch from those already settled stays. Otherwise it goes to the nearest point, in steps of
one pitch about where it is (about the first part when it is off the board), that keeps the pitch, lies on the
board and overlaps no courtyard. Frozen parts are settled first, where they are.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Outline, Placement
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import Limit
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._courtyard import ShapeCache
from copperlint.rules.builtin._pattern import Box, part_box
from copperlint.rules.builtin.testpoint import DEFAULT_PITCH_MM, read_points
from copperlint.solver.patterns.base import GenOptions, Proposal, Skipped, register

SEARCH_STEPS: Final = 24
"""Pitch steps the search goes each way (heuristic)."""
_OFFSETS: Final = tuple(
    sorted(
        (
            (i, j)
            for i in range(-SEARCH_STEPS, SEARCH_STEPS + 1)
            for j in range(-SEARCH_STEPS, SEARCH_STEPS + 1)
        ),
        key=lambda o: (o[0] * o[0] + o[1] * o[1], o[1], o[0]),
    )
)


def _on_board(outline: Outline, x: int, y: int) -> bool:
    return point_in((x, y), outline.outer) >= 0 and not any(point_in((x, y), h) > 0 for h in outline.holes)


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def generate_testpoints(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    entry: Mapping[str, Any],
    frozen: Mapping[int, str],
    opts: GenOptions,
) -> Proposal:
    eid = str(entry.get("id", ""))
    lim = Limit("pitch_mm", entry.get("pitch_mm", DEFAULT_PITCH_MM), "default")
    points, missing = read_points(static, intent, entry, lim)
    notes = tuple(f"{t} names no part" for t in missing)
    if points is None:
        return Proposal(eid, "testpoints", (), (), notes)
    pitch = mm_to_nm(float(lim.value))
    poses = px.Poses.of(placement)
    fps = static.footprints
    outline = placement.outline
    r0 = points.parts[0][1]
    x0, y0, _, side0 = poses.at(r0)
    if not _on_board(outline, x0, y0):
        return Proposal(eid, "testpoints", (), (Skipped(r0, fps[r0].ref, "reference_unplaced"),), notes)
    side = side0 if points.side is None else points.side
    cache = ShapeCache(static)

    def box_at(row: int, x: int, y: int) -> Box | None:
        return part_box(cache, row, x, y, poses.rot[row], poses.side[row])

    def fixed(row: int) -> bool:
        return row in frozen or bool(placement.locked[row])

    listed = points.rows
    others = [
        b
        for r in range(len(fps))
        if r not in listed and poses.side[r] == side and (b := box_at(r, poses.x[r], poses.y[r])) is not None
    ]
    settled: list[tuple[int, int]] = []
    taken: list[Box] = []

    def clear_of_points(x: int, y: int) -> bool:
        return all(px.hypot_round(x - a, y - b) >= pitch for a, b in settled)

    def settle(row: int, x: int, y: int) -> None:
        settled.append((x, y))
        if (box := box_at(row, x, y)) is not None:
            taken.append(box)

    moves: list[tuple[int, int, int, int]] = []
    skipped: list[Skipped] = []
    rest: list[int] = []
    for i, row in points.parts:
        if poses.side[row] != side:
            skipped.append(Skipped(row, fps[row].ref, "side_mismatch"))
        elif i == points.parts[0][0] or fixed(row):
            x, y = poses.x[row], poses.y[row]
            if fixed(row) and not clear_of_points(x, y):
                moves.append((row, x, y, poses.rot[row]))  # base.generate reports it as locked or held
            settle(row, x, y)
        else:
            rest.append(row)

    for row in rest:
        x, y = poses.x[row], poses.y[row]
        here = _on_board(outline, x, y)
        if here and clear_of_points(x, y):
            settle(row, x, y)
            continue
        ax, ay = (x, y) if here else (x0, y0)
        for i, j in _OFFSETS:
            nx, ny = ax + i * pitch, ay + j * pitch
            if not _on_board(outline, nx, ny) or not clear_of_points(nx, ny):
                continue
            box = box_at(row, nx, ny)
            if box is not None and (
                not all(_on_board(outline, cx, cy) for cx in (box[0], box[2]) for cy in (box[1], box[3]))
                or any(_overlaps(box, o) for o in (*others, *taken))
            ):
                continue
            moves.append((row, nx, ny, poses.rot[row]))
            settle(row, nx, ny)
            break
        else:
            skipped.append(Skipped(row, fps[row].ref, "hard_conflict"))
    return Proposal(eid, "testpoints", tuple(moves), tuple(skipped), notes)


register("testpoints", generate_testpoints)
