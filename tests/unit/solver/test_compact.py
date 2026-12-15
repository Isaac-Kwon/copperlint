"""``compact_bodies``: rigid moves of whole bodies, never adding HARD findings."""

from __future__ import annotations

from dataclasses import replace

import pytest
from assemble_helpers import FAB, RULESET, Board, ic_cluster
from hard_boards import MM

from copperlint.rules.base import Violation
from copperlint.solver.assemble import compact as compact_module
from copperlint.solver.assemble.compact import CompactBody, CompactResult, _steps, compact_bodies


def _apart() -> tuple[Board, list[CompactBody]]:
    """Two parts of a synthetic board as two bodies in opposite corners of the outline."""
    (static, pl, rt, facts), rows, _ = ic_cluster()
    a, b = rows[0], rows[1]
    x, y = pl.x.copy(), pl.y.copy()
    x[a], y[a], x[b], y[b] = 5 * MM, 5 * MM, 45 * MM, 45 * MM
    board = (static, replace(pl, x=x, y=y), rt, facts)
    return board, [CompactBody("a", (a,), ("b",)), CompactBody("b", (b,), ("a",))]


def _run(board: Board, bodies: list[CompactBody], budget: int = 1000, ok: bool = True) -> CompactResult:
    static, pl, rt, facts = board
    return compact_bodies(
        static, pl, rt, {}, FAB, RULESET, facts, bodies, allowed=lambda _pl, _rows: ok, budget=budget
    )


def test_steps_halve_from_half_the_way_to_one_grid_step() -> None:
    assert _steps(8 * MM, 0, MM) == [(4 * MM, 0), (2 * MM, 0), (MM, 0)]
    assert _steps(-8 * MM, 4 * MM, MM)[0] == (-4 * MM, 2 * MM)
    assert _steps(0, 0, MM) == []


def test_bodies_move_without_new_hard_and_the_same_way_twice() -> None:
    board, bodies = _apart()
    still = _run(board, bodies, ok=False)
    res = _run(board, bodies)
    assert not still.poses and still.moved == 0
    assert res.moved > 0 and res.poses and res.hard <= still.hard and res.soft < still.soft
    assert _run(board, bodies) == res
    assert not res.out_of_budget


def test_the_budget_cuts_the_search() -> None:
    board, bodies = _apart()
    res = _run(board, bodies, budget=1)
    assert res.evaluated == 1 and res.out_of_budget


def test_a_step_that_raises_routed_hard_magnitude_is_undone(monkeypatch: pytest.MonkeyPatch) -> None:
    board, bodies = _apart()
    free = _run(board, bodies)
    assert free.poses

    def worse(_obj: object) -> list[Violation]:
        # routed HARD magnitude grows with the distance moved from the start (count stays one)
        pl = _obj.placement  # type: ignore[attr-defined]
        moved = sum(abs(int(pl.x[r]) - int(board[1].x[r])) for b in bodies for r in b.rows)
        return [Violation("VIA-IN-PAD", ("a",), ("A",), "", 0, None, "mm", (0, 0), magnitude=moved)]

    monkeypatch.setattr(compact_module, "routed_hard", worse)
    res = _run(board, bodies)
    assert not res.poses and res.moved == 0
