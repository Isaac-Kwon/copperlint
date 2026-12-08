"""The default policy table."""

from __future__ import annotations

from copperlint.solver.assemble.policy import decide


def test_stage_rows() -> None:
    assert decide({"phase": "stage", "local_hard": 0}).action == "accept"
    assert decide({"phase": "stage", "local_hard": 2, "attempts": 2}).action == "retry"
    assert (
        decide({"phase": "stage", "local_hard": 2, "attempts": 3, "members": 3, "kind": "leaf"}).action
        == "split"
    )
    assert (
        decide({"phase": "stage", "local_hard": 2, "attempts": 3, "members": 2, "kind": "block"}).action
        == "split"
    )
    assert (
        decide({"phase": "stage", "local_hard": 2, "attempts": 3, "members": 2, "kind": "leaf"}).action
        == "skip"
    )


def test_floor_rows() -> None:
    cands = [{"index": 0, "new_hard": 1, "d_hard": 0}, {"index": 1, "new_hard": 0, "d_hard": 0}]
    a = decide({"phase": "floor", "candidates": cands})
    assert (a.action, a.candidate) == ("choose", 1)
    bad = [{"index": 0, "new_hard": 0, "d_hard": 1}]
    assert decide({"phase": "floor", "candidates": bad, "attempts": 1}).action == "retry"
    assert (
        decide({"phase": "floor", "candidates": bad, "attempts": 3, "has_children": True}).action == "split"
    )
    assert decide({"phase": "floor", "candidates": [], "attempts": 3}).action == "skip"


def test_fill_and_blocked() -> None:
    assert decide({"phase": "fill"}).action == "accept"
    a = decide({"phase": "stage", "local_hard": 0, "blocked": "held"})
    assert (a.action, a.reason) == ("stop", "held")
