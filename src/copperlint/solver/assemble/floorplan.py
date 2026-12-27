"""Where a floorplan of a finished assembly would put its blocks: a target per cluster body. Pure.

The blocks are the plan's top clusters, each as one rectangle, and the loose parts with a net. A seeded
annealer moves them over the board's box to shorten the wires between them and to clear their overlaps;
a block with a pinned part (a lock, an anchor, an edge connector) or a region stays where it is. The result is
only a place to search first (``BodyRequest.target``): the assembly runs again with it and the lint judges
what comes out, so nothing here is a score of a board (I-9). All lengths are int nm and the cost is an exact
integer; the draws and the acceptance are the placer's own (``solver.rng``, ``place.accept``), so one seed
gives one result on every platform.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from copperlint.core.model import BoardStatic, Placement
from copperlint.intent.assembly.model import Plan
from copperlint.solver.place.accept import accept
from copperlint.solver.place.geom import Box, Shapes, outline_box
from copperlint.solver.rng import Rng

GAP: Final = 1_000_000
"""Free space wanted between two blocks."""
RADIUS: Final = 3_000_000
"""How far from its target a body may be centred."""
OVERLAP_WEIGHT: Final = 15
"""Wire length one unit of overlap depth is worth."""
GLUE: Final = 6
"""Weight of an intent group whose parts are in several blocks, in nets."""
SCATTER_NUM, SCATTER_DEN = 22, 10
"""A block whose box is more than this many times its parts' area was not kept together."""
FILL_NUM, FILL_DEN = 16, 10
"""Such a block is taken as a square of this many times its parts' area."""
MOVES_PER_BLOCK: Final = 300
MOVES_MIN, MOVES_MAX = 6_000, 60_000
LEVELS: Final = 100
T_START: Final = 60_000_000.0
ALPHA: Final = 0.9436
"""Cooling per level: the last level is at about 0.3 % of the first."""
STEP_START, STEP_END = 40_000_000, 700_000
SWAP_PERCENT: Final = 15


@dataclass(frozen=True, slots=True)
class Block:
    key: str
    w: int
    h: int
    at: tuple[int, int]
    """Centre."""
    fixed: bool
    sides: int = 1
    """Bit 0: takes room on the top, bit 1: on the bottom."""


@dataclass(frozen=True, slots=True)
class Wire:
    """A net (or an intent group) over the blocks it reaches, by index; ``weight`` nets share them."""

    blocks: tuple[int, ...]
    weight: int


def _overlap(a: Block, pa: tuple[int, int], b: Block, pb: tuple[int, int]) -> int:
    """Overlap depth of two blocks with ``GAP`` between them; 0 when they are clear of each other."""
    if not a.sides & b.sides:
        return 0
    x = (a.w + b.w) // 2 + GAP - abs(pa[0] - pb[0])
    if x <= 0:
        return 0
    y = (a.h + b.h) // 2 + GAP - abs(pa[1] - pb[1])
    return min(x, y) if y > 0 else 0


def arrange(blocks: Sequence[Block], wires: Sequence[Wire], board: Box, seed: int) -> list[tuple[int, int]]:
    """A centre per block, the best the annealer saw. Fixed blocks keep theirs."""
    at = [b.at for b in blocks]
    free = [i for i, b in enumerate(blocks) if not b.fixed]
    if not free:
        return at
    of: list[list[int]] = [[] for _ in blocks]
    for k, w in enumerate(wires):
        for i in w.blocks:
            of[i].append(k)
    room = [
        (
            _span(board[0], board[2], b.w),
            _span(board[1], board[3], b.h),
        )
        for b in blocks
    ]

    def held(i: int, x: int, y: int) -> tuple[int, int]:
        (x0, x1), (y0, y1) = room[i]
        return min(x1, max(x0, x)), min(y1, max(y0, y))

    def cost(rows: tuple[int, ...]) -> int:
        """The part of the cost that ``rows`` take part in."""
        out = 0
        for k in {k for i in rows for k in of[i]}:
            w = wires[k]
            xs = [at[i][0] for i in w.blocks]
            ys = [at[i][1] for i in w.blocks]
            out += w.weight * (max(xs) - min(xs) + max(ys) - min(ys))
        for n, i in enumerate(rows):
            for j in range(len(blocks)):
                if j != i and j not in rows[:n]:
                    out += OVERLAP_WEIGHT * _overlap(blocks[i], at[i], blocks[j], at[j])
        return out

    rng = Rng(seed)
    for i in free:
        at[i] = held(i, *at[i])
    moves = min(MOVES_MAX, max(MOVES_MIN, MOVES_PER_BLOCK * len(free)))
    now = low = 0  # cost against the start
    best = list(at)
    heat = T_START
    level = 0
    for m in range(moves):
        if m * LEVELS // moves > level:
            level += 1
            heat *= ALPHA
        step = max(STEP_END, STEP_START * (moves - m) // moves)
        i = free[rng.below(len(free))]
        rows: tuple[int, ...] = (i,)
        if len(free) > 1 and rng.below(100) < SWAP_PERCENT:
            j = free[rng.below(len(free))]
            if j == i:
                continue
            rows = (i, j)
        old = [at[r] for r in rows]
        before = cost(rows)
        if len(rows) == 2:
            at[rows[0]], at[rows[1]] = held(rows[0], *old[1]), held(rows[1], *old[0])
        else:
            # the sum of two even draws: short moves are likelier than long ones
            dx, dy = (rng.below(step + 1) - rng.below(step + 1) for _ in range(2))
            at[i] = held(i, old[0][0] + dx, old[0][1] + dy)
        d = cost(rows) - before
        if accept(float(d), heat, rng.next() >> 48):
            now += d
            if now < low:
                low, best = now, list(at)
        else:
            for r, p in zip(rows, old, strict=True):
                at[r] = p
    return best


def _span(lo: int, hi: int, size: int) -> tuple[int, int]:
    """The centres that keep a block of ``size`` ``GAP`` inside ``lo..hi``; the middle when none does."""
    a, b = lo + GAP + size // 2, hi - GAP - size // 2
    mid = (lo + hi) // 2
    return (a, b) if a <= b else (mid, mid)


def targets(
    static: BoardStatic,
    placement: Placement,
    plan: Plan,
    *,
    pinned: Collection[int],
    nets: Collection[str],
    groups: Sequence[Collection[int]],
    seed: int,
) -> dict[str, tuple[int, int, int]]:
    """``(x, y, radius)`` for each top cluster the floorplan moves, from the finished ``placement``.

    ``nets``: the nets whose wires count (no planes). ``groups``: rows that an approved intent group keeps
    together; one that spans several blocks pulls them towards each other."""
    parent = {c.id: c.parent for c in plan.clusters}

    def root(cid: str) -> str:
        up = parent[cid]
        while up is not None:
            cid, up = up, parent[up]
        return cid

    members: dict[str, list[int]] = {}
    for c in plan.clusters:
        rows = members.setdefault(root(c.id), [])
        rows += [m.row for m in c.members if m.row is not None]
    shapes = Shapes(static)
    held = set(pinned) | set(plan.row_region)
    blocks: list[Block] = []
    where: dict[int, int] = {}
    ids: list[str | None] = []

    def add(key: str, cid: str | None, rows: Sequence[int]) -> None:
        block = _block(static, placement, shapes, key, rows, bool(held & set(rows)))
        if block is not None:
            where.update(dict.fromkeys(rows, len(blocks)))
            blocks.append(block)
            ids.append(cid)

    for cid in sorted(members):
        add(cid, cid, sorted(set(members[cid])))
    clustered = {r for rows in members.values() for r in rows}
    for r, fp in enumerate(static.footprints):
        if r not in clustered:
            add(fp.key, None, (r,))
    wires = _wires(static, where, nets, groups)
    at = arrange(blocks, wires, outline_box(placement.outline), seed)
    return {
        cid: (*p, RADIUS)
        for cid, b, p in zip(ids, blocks, at, strict=True)
        if cid is not None and not b.fixed
    }


def _block(
    static: BoardStatic, pl: Placement, shapes: Shapes, key: str, rows: Sequence[int], fixed: bool
) -> Block | None:
    boxes: list[Box] = []
    sides = 0
    for r in rows:
        b = shapes.both(r, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r]))
        if b is None:
            continue
        boxes.append(b)
        fp = static.footprints[r]
        sides |= 3 if fp.courtyard_opposite else 1 << int(pl.side[r])
    if not boxes:
        return None
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    w, h = x1 - x0, y1 - y0
    area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes)
    if len(boxes) > 1 and w * h * SCATTER_DEN > area * SCATTER_NUM:
        longest = max(max(b[2] - b[0], b[3] - b[1]) for b in boxes)
        w = h = max(math.isqrt(area * FILL_NUM // FILL_DEN), longest)
    # a loose part without a net (a hole, a logo) pulls nothing and nothing pulls it
    wired = any(p.net for r in rows for p in static.footprints[r].pads)
    return Block(key, w, h, ((x0 + x1) // 2, (y0 + y1) // 2), fixed or not wired, sides)


def _wires(
    static: BoardStatic, where: Mapping[int, int], nets: Collection[str], groups: Sequence[Collection[int]]
) -> list[Wire]:
    on: dict[str, set[int]] = {}
    for r, fp in enumerate(static.footprints):
        if r in where:
            for pad in fp.pads:
                if pad.net in nets:
                    on.setdefault(str(pad.net), set()).add(where[r])
    count: dict[tuple[int, ...], int] = {}
    for reach, weight in [(on[n], 1) for n in sorted(on)] + [
        ({where[r] for r in g if r in where}, GLUE) for g in groups
    ]:
        if len(reach) > 1:
            k = tuple(sorted(reach))
            count[k] = count.get(k, 0) + weight
    return [Wire(k, n) for k, n in sorted(count.items())]
