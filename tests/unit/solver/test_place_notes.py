"""A run that falls back or moves nothing says why."""

from __future__ import annotations

from hard_boards import MM, Part, build
from placer_helpers import poses, run, with_locks


def test_a_board_with_every_part_locked_says_so() -> None:
    static, pl, rt = build([Part("A", MM, MM, 0, 0), Part("B", MM, MM, 200_000, 0)])
    res = run(static, with_locks(pl, {0, 1}), rt, {}, mode="scratch")
    assert res.moved == ()
    assert any("every part is frozen" in n for n in res.notes)


def test_a_used_up_budget_is_named() -> None:
    static, pl, rt = build([Part("A", MM, MM, 0, 0), Part("B", MM, MM, 200_000, 0)])
    res = run(static, pl, rt, {}, max_candidates=1)
    assert any("candidate budget was used up" in n for n in res.notes)


def test_a_part_that_ends_clean_is_not_listed_as_unplaceable() -> None:
    static, pl, rt = build([Part("A", MM, MM, 0, 0, locked=True), Part("B", MM, MM, 200_000, 0)])
    res = run(static, pl, rt, {})
    assert res.unplaceable == []
    assert poses(res.placement) != poses(pl)
    assert res.notes == ()
