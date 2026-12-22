"""Pins, connection order and the access points that join a pad to the grid.

A pin's key is (footprint key, pad number in natural order, position in the footprint), so nothing depends
on file order. Pads already joined by copper form one terminal group.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.copper.kernels import isqrt_round
from copperlint.copper.values import PadRef
from copperlint.core.geometry import pad_abs_angle, rotate
from copperlint.core.model import BoardStatic, Placement
from copperlint.solver.route.grid import Grid, Pt
from copperlint.solver.wire import Obstacles

ACCESS_PER_LAYER: Final = 8
"""Heuristic: access candidates kept per pad and layer."""
ACCESS_RING: Final = 8
"""Heuristic: access cells are searched up to the pad's half diagonal plus this many grid pitches."""
ESCAPE_STEPS: Final = 4
"""Heuristic: escape points lie 0..this many pitches past the pad edge, on the long axis and its normal."""
_DIGITS: Final = re.compile(r"(\d+)")

PinKey = tuple[str, tuple[tuple[int, int, str], ...], int]


@dataclass(frozen=True, slots=True)
class Pin:
    ref: PadRef
    key: PinKey
    center: Pt


@dataclass(frozen=True, slots=True)
class Group:
    """Pads already joined by copper, sorted by key."""

    pins: tuple[Pin, ...]

    @property
    def key(self) -> PinKey:
        return self.pins[0].key


@dataclass(frozen=True, slots=True)
class Access:
    """A grid cell a pad can be reached from, with the exact stub from the pad centre to it."""

    layer: int
    """Grid layer."""
    cell: int
    g0: int
    pad: PadRef
    points: tuple[Pt, ...]
    """Pad centre, optional escape point, cell centre."""
    width: int


def natural_key(text: str) -> tuple[tuple[int, int, str], ...]:
    return tuple((0, int(t), t) if t.isdigit() else (1, 0, t) for t in _DIGITS.split(text) if t)


def pin_of(static: BoardStatic, obs: Obstacles, ref: PadRef) -> Pin:
    fp = static.footprints[ref.fp]
    return Pin(ref, (fp.key, natural_key(fp.pads[ref.pad].number), ref.pad), obs.model.pad(ref).center)


def prim_order(groups: Sequence[Group]) -> list[Group]:
    """Prim's algorithm on pin centres from the group with the smallest key; ties break by pin key."""
    rest = sorted(groups, key=lambda g: g.key)
    if not rest:
        return []
    out = [rest.pop(0)]

    def reach(g: Group) -> tuple[int, PinKey]:
        return min(
            ((a.center[0] - b.center[0]) ** 2 + (a.center[1] - b.center[1]) ** 2, a.key)
            for a in g.pins
            for done in out
            for b in done.pins
        )

    while rest:
        best = min(range(len(rest)), key=lambda i: (reach(rest[i]), rest[i].key))
        out.append(rest.pop(best))
    return out


def _d2(a: Pt, b: Pt) -> int:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


def access_points(
    static: BoardStatic,
    placement: Placement,
    obs: Obstacles,
    grid: Grid,
    layers: Sequence[int],
    blk: Any,
    pin: Pin,
    net: str,
    owner: int,
    terminals: Collection[PadRef],
    width: int,
    min_width: int,
    orth: int,
    banned: Collection[tuple[PadRef, int, int]],
) -> tuple[list[Access], str]:
    """Up to ``ACCESS_PER_LAYER`` accesses per layer of the pad, nearest cells first, each with a stub the
    exact check accepts: straight, else out along the pad's long axis and then to the cell. ``blk`` is the
    class's ``[layer, j, i]`` raster. Also returns the first exact-check reason, for the report."""
    pc = obs.model.pad(pin.ref)
    fp = static.footprints[pin.ref.fp]
    pad = fp.pads[pin.ref.pad]
    cx, cy = pc.center
    w, h = pad.size
    reach = isqrt_round(w * w + h * h) // 2 + ACCESS_RING * grid.p
    # a stub under a pad narrower than the net's width necks down to the pad
    stub_width = min(width, max(min(w, h), min_width))
    angle = pad_abs_angle(pad.angle, int(placement.rot[pin.ref.fp]), int(placement.side[pin.ref.fp]))
    if h > w:
        angle = (angle + 90_000) % 360_000
    out_by = max(w, h) // 2 + stub_width // 2 + obs.rules.for_net(net).clearance
    escapes: list[Pt] = []
    for step in range(ESCAPE_STEPS + 1):
        length = out_by + step * grid.p
        for axis in ((length, 0), (0, length)):
            ox, oy = rotate(axis, angle)
            escapes += [(cx + ox, cy + oy), (cx - ox, cy - oy)]

    near: list[tuple[int, int]] = []
    i0, i1 = grid.span(cx - reach, cx + reach, grid.x0, grid.nx)
    j0, j1 = grid.span(cy - reach, cy + reach, grid.y0, grid.ny)
    for j in range(j0, j1):
        for i in range(i0, i1):
            d2 = _d2((grid.x0 + i * grid.p, grid.y0 + j * grid.p), (cx, cy))
            if d2 <= reach * reach:
                near.append((d2, grid.cell(i, j)))
    near.sort()

    out: list[Access] = []
    reason = ""
    skipped: tuple[int, int] | None = None
    for gl, board_layer in enumerate(layers):
        if board_layer not in pc.layers:
            continue
        kept = 0
        for _dist, cell in near:
            if kept >= ACCESS_PER_LAYER:
                break
            i, j = grid.ij(cell)
            v = int(blk[gl, j, i])
            if (v != 0 and v != owner) or (pin.ref, gl, cell) in banned:
                if skipped is None:
                    skipped = (board_layer, cell)
                continue
            end = grid.center(cell)
            paths: list[tuple[Pt, ...]] = [((cx, cy), end)]
            # a jog that turns by less than 90 degrees at the escape point
            paths += [
                ((cx, cy), e, end)
                for e in escapes
                if (e[0] - cx) * (end[0] - e[0]) + (e[1] - cy) * (end[1] - e[1]) > 0
            ]
            for pts in paths:
                why = obs.blocker(board_layer, pts, stub_width, net, terminals, own_net_holes=True)
                if why is None:
                    total = sum(isqrt_round(_d2(a, b)) for a, b in zip(pts, pts[1:], strict=False))
                    g0 = -(-total * orth // grid.p)
                    out.append(Access(gl, cell, g0, pin.ref, pts, stub_width))
                    kept += 1
                    break
                reason = reason or why
    if not out and not reason:
        reason = "no free grid cell next to the pad"
        if skipped is not None:
            at = grid.center(skipped[1])
            why = obs.blocker(skipped[0], ((cx, cy), at), stub_width, net, terminals, own_net_holes=True)
            reason = (
                f"nearest grid cell is blocked: {why or 'reserved access of another net or clearance halo'}"
            )
    return out, reason
