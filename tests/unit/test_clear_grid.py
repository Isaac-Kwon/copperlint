"""``clear_grid``: parts go into a deterministic grid beside the outline, courtyards apart."""

from __future__ import annotations

from pathlib import Path

from copperlint.io.kicad_file.reader import parse_board
from copperlint.solver.assemble.clear import clear_grid
from copperlint.solver.place.geom import Shapes, boxes_overlap, outline_box

BOARD = Path(__file__).resolve().parents[2] / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


def test_the_grid_is_beside_the_outline_deterministic_and_apart() -> None:
    read = parse_board(BOARD.read_text(encoding="utf-8"))
    static, pl = read.static, read.placement
    rows = [i for i in range(pl.n) if not bool(pl.locked[i])]
    a = clear_grid(static, pl, rows)
    assert a == clear_grid(static, pl, list(reversed(rows)))  # the same for the same set, in any order
    assert set(a) == set(rows) and clear_grid(static, pl, []) == {}
    right = outline_box(pl.outline)[2]
    shapes = Shapes(static)
    boxes = []
    for r, (x, y) in a.items():
        b = shapes.both(r, x, y, int(pl.rot[r]), int(pl.side[r]))
        if b is not None:
            assert b[0] > right  # wholly east of the outline
            boxes.append(b)
    assert not any(boxes_overlap(boxes[i], boxes[j]) for i in range(len(boxes)) for j in range(i))
