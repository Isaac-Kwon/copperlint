"""Re-adjust after an outline or anchor change: locks stay, only what the change broke (and what it needs)
moves, the result is legal for the movable parts, and a second run changes nothing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np
from hard_boards import MM, rect
from place_boards import synth
from placer_helpers import FAB, RULESET, full_lint, poses, run, same_bytes, with_locks

from copperlint.core.model import BoardStatic, Outline, Placement, Routing
from copperlint.solver.place import PlaceConfig, PlaceResult, place
from copperlint.solver.place.classify import split_hard
from copperlint.solver.place.run import _neighbours  # pyright: ignore[reportPrivateUsage]

Board = tuple[BoardStatic, Placement, Routing, Mapping[str, Any]]


def legal_board(n: int = 14, seed: int = 4) -> Board:
    static, pl0, rt, facts = synth(n, seed)
    legal = run(static, pl0, rt, facts, seed=1).placement
    assert full_lint(static, legal, rt, facts)["summary"]["hard"] == 0
    return static, legal, rt, facts


def with_outline(pl: Placement, x1: int, y1: int) -> Placement:
    return Placement(
        x=pl.x, y=pl.y, rot=pl.rot, side=pl.side, locked=pl.locked, outline=Outline(rect(0, 0, x1, y1))
    )


def violating_rows(static: BoardStatic, pl: Placement, rt: Routing, facts: Mapping[str, Any]) -> set[int]:
    body = full_lint(static, pl, rt, facts)
    return {static.index[i] for v in body["violations"] if v["tier"] == "HARD" for i in v["ids"]}


def shrunk(pl: Placement, dx: int, dy: int) -> Placement:
    x1, y1 = int(pl.outline.outer.pts[:, 0].max()), int(pl.outline.outer.pts[:, 1].max())
    return with_outline(pl, x1 - dx, y1 - dy)


def readjust(
    static: BoardStatic,
    pl: Placement,
    rt: Routing,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any] | None = None,
    **cfg: Any,
) -> PlaceResult:
    return run(static, pl, rt, facts, intent, mode="readjust", seed=1, **cfg)


def neighbourhood(static: BoardStatic, facts: Mapping[str, Any], rows: set[int]) -> set[int]:
    plane = {str(n["name"]) for n in facts.get("nets", ()) if n.get("plane_net")}
    return _neighbours(static, rows, plane)  # pyright: ignore[reportPrivateUsage]


def test_outline_shrink_moves_only_the_broken_parts_and_their_neighbours() -> None:
    static, legal, rt, facts = legal_board()
    tight = shrunk(legal, 5 * MM, 4 * MM)
    broken = violating_rows(static, tight, rt, facts)
    assert broken
    free = [i for i in range(len(static.footprints)) if i not in broken]
    locked_rows = set(free[:3])
    tight = with_locks(tight, locked_rows)
    res = readjust(static, tight, rt, facts)
    sp = split_hard(static, res.constraints, full_lint(static, res.placement, rt, facts))
    assert sp.legal
    before, after = poses(tight), poses(res.placement)
    moved = {i for i in range(len(before)) if before[i] != after[i]}
    assert moved and moved >= {i for i in broken if i in moved}
    assert not (moved & locked_rows)
    assert moved <= neighbourhood(static, facts, broken | set(res.moved)) | broken


def test_second_run_changes_nothing() -> None:
    static, legal, rt, facts = legal_board()
    tight = shrunk(legal, 5 * MM, 4 * MM)
    first = readjust(static, tight, rt, facts)
    assert first.key_after[:2] == (0, 0)
    second = readjust(static, first.placement, rt, facts)
    assert second.moved == () and same_bytes(first.placement, second.placement)


def test_a_legal_board_is_left_alone() -> None:
    static, legal, rt, facts = legal_board()
    res = readjust(static, legal, rt, facts)
    assert res.moved == () and same_bytes(res.placement, legal)


def test_same_inputs_give_the_same_bytes_and_move_log() -> None:
    static, legal, rt, facts = legal_board()
    tight = shrunk(legal, 5 * MM, 4 * MM)
    a = readjust(static, tight, rt, facts, log_level="accepted")
    b = readjust(static, tight, rt, facts, log_level="accepted")
    assert same_bytes(a.placement, b.placement)
    assert a.recorder.move_log_bytes() == b.recorder.move_log_bytes() and a.recorder.move_log_bytes()


def test_locked_part_that_the_change_broke_stays_and_is_not_counted() -> None:
    static, legal, rt, facts = legal_board()
    tight = shrunk(legal, 5 * MM, 4 * MM)
    broken = sorted(violating_rows(static, tight, rt, facts))
    pinned = broken[0]
    tight = with_locks(tight, {pinned})
    res = readjust(static, tight, rt, facts)
    assert poses(res.placement)[pinned] == poses(tight)[pinned]
    sp = split_hard(static, res.constraints, full_lint(static, res.placement, rt, facts))
    assert sp.legal and sp.fixed_only


def anchor(ref: str, x_mm: float, y_mm: float, rot_deg: float = 0.0) -> dict[str, Any]:
    return {
        "id": f"a-{ref}",
        "provenance": {"by": "auto"},
        "status": "approved",
        "component": ref,
        "at_mm": [x_mm, y_mm],
        "rot_deg": rot_deg,
        "side": "top",
    }


def test_anchor_change_snaps_the_part_and_makes_room_without_touching_locks() -> None:
    static, legal, rt, facts = legal_board()
    n = len(static.footprints)
    target, other = 3, 7
    tx, ty = int(legal.x[other]), int(legal.y[other])  # the anchor sits on top of another part
    locked_rows = {i for i in range(n) if i not in (target, other)}
    locked_rows = set(sorted(locked_rows)[:3])
    pl = with_locks(legal, locked_rows)
    ref = static.footprints[target].ref
    intent = {"schema": "copperlint/intent@0", "attestations": [], "anchors": [anchor(ref, tx / MM, ty / MM)]}
    res = readjust(static, pl, rt, facts, intent)
    after = poses(res.placement)
    assert after[target][:2] == (tx, ty)
    assert not any(after[i] != poses(pl)[i] for i in locked_rows)
    sp = split_hard(static, res.constraints, full_lint(static, res.placement, rt, facts, intent))
    assert sp.legal
    moved = {i for i in range(n) if after[i] != poses(pl)[i]}
    assert other in moved and moved <= neighbourhood(static, facts, {target, other}) | {target, other}
    again = readjust(static, res.placement, rt, facts, intent)
    assert again.moved == ()


def test_readjust_never_moves_a_locked_part_even_when_it_blocks() -> None:
    static, legal, rt, facts = legal_board(10, 2)
    tight = shrunk(legal, 6 * MM, 5 * MM)
    everything = set(range(len(static.footprints)))
    pl = with_locks(tight, everything)
    res = place(
        static,
        pl,
        rt,
        {},
        FAB,
        RULESET,
        facts,
        PlaceConfig(mode="readjust", max_candidates=2000, polish_max_passes=1),
    )
    assert res.moved == () and np.array_equal(res.placement.x, pl.x)
