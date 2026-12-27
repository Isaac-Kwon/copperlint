"""Block floorplan of a finished assembly: overlaps cleared, wires shortened, fixed blocks and seeds kept."""

from __future__ import annotations

import itertools

import pytest

from copperlint.solver.assemble.floorplan import GAP, Block, Wire, _overlap, arrange

MM = 1_000_000
BOARD = (0, 0, 60 * MM, 40 * MM)


def _wire(blocks: list[Block], wires: list[Wire], at: list[tuple[int, int]]) -> int:
    return sum(
        w.weight
        * (
            max(at[i][0] for i in w.blocks)
            - min(at[i][0] for i in w.blocks)
            + max(at[i][1] for i in w.blocks)
            - min(at[i][1] for i in w.blocks)
        )
        for w in wires
    )


def _board() -> tuple[list[Block], list[Wire]]:
    """A connector fixed on the left, a chain of blocks that starts in the wrong order."""
    blocks = [Block("j", 6 * MM, 10 * MM, (3 * MM, 20 * MM), True)]
    xs = (55, 12, 45, 25)
    blocks += [Block(f"b{i}", 8 * MM, 8 * MM, (x * MM, 6 * MM), False) for i, x in enumerate(xs)]
    return blocks, [Wire((i, i + 1), 4) for i in range(4)]


@pytest.mark.parametrize("seed", range(4))
def test_blocks_come_together_without_overlap_inside_the_board(seed: int) -> None:
    blocks, wires = _board()
    at = arrange(blocks, wires, BOARD, seed)
    assert at[0] == blocks[0].at
    assert _wire(blocks, wires, at) < _wire(blocks, wires, [b.at for b in blocks]) // 2
    for (a, pa), (b, pb) in itertools.combinations(zip(blocks, at, strict=True), 2):
        assert _overlap(a, pa, b, pb) < GAP  # they may share some of the gap, never each other's room
    for b, (x, y) in list(zip(blocks, at, strict=True))[1:]:
        assert b.w // 2 + GAP <= x <= BOARD[2] - b.w // 2 - GAP
        assert b.h // 2 + GAP <= y <= BOARD[3] - b.h // 2 - GAP


def test_one_seed_gives_one_floorplan_and_seeds_differ() -> None:
    blocks, wires = _board()
    runs = [arrange(blocks, wires, BOARD, s) for s in (0, 0, 1)]
    assert runs[0] == runs[1] != runs[2]


def test_a_block_larger_than_the_board_stays_in_the_middle() -> None:
    blocks = [Block("big", 80 * MM, 10 * MM, (0, 0), False)]
    ((x, _y),) = arrange(blocks, [], BOARD, 0)
    assert x == 30 * MM


def test_blocks_on_opposite_sides_may_share_a_place() -> None:
    top = Block("t", 8 * MM, 8 * MM, (0, 0), False, 1)
    bottom = Block("b", 8 * MM, 8 * MM, (0, 0), False, 2)
    through = Block("x", 8 * MM, 8 * MM, (0, 0), False, 3)
    assert _overlap(top, (0, 0), bottom, (0, 0)) == 0
    assert _overlap(top, (0, 0), through, (0, 0)) == 9 * MM == _overlap(bottom, (0, 0), through, (0, 0))


def test_nothing_to_move() -> None:
    blocks = [Block("a", MM, MM, (5 * MM, 5 * MM), True)]
    assert arrange(blocks, [], BOARD, 0) == [(5 * MM, 5 * MM)]
