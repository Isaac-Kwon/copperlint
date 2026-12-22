"""The default policy table."""

from __future__ import annotations

from copperlint.solver.assemble.policy import decide


def test_stage_rows() -> None:
    assert decide({"phase": "stage", "local_hard": 0}).action == "accept"
    # accepted three times and rolled back three times by the HARD gate: split, never accept again
    assert decide({"phase": "stage", "local_hard": 0, "attempts": 3, "members": 4}).action == "split"
    assert decide({"phase": "stage", "local_hard": 0, "attempts": 3, "members": 1}).action == "skip"
    assert decide({"phase": "stage", "local_hard": 2, "attempts": 2, "time_capped": True}).action == "retry"
    assert decide({"phase": "stage", "local_hard": 2, "attempts": 0, "out_of_budget": True}).action == "retry"
    blk = {"phase": "stage", "local_hard": 2, "attempts": 0, "time_capped": True, "kind": "block"}
    assert decide(blk).action == "split"
    # a run that ended on its own is not retried: split (or skip) at once
    assert decide({"phase": "stage", "local_hard": 2, "attempts": 0, "members": 3}).action == "split"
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
    assert decide({"phase": "floor", "candidates": bad}).action == "retry"  # once, pushing parts aside
    good = [{"index": 0, "new_hard": 0, "d_hard": 0}]
    assert decide({"phase": "floor", "candidates": good, "attempts": 3, "evicted": True}).action == "skip"
    ev = {"phase": "floor", "candidates": bad, "evicted": True}
    assert decide({**ev, "attempts": 1, "time_capped": True}).action == "retry"
    assert decide({**ev, "attempts": 1}).action == "skip"
    assert decide({**ev, "attempts": 3, "has_children": True}).action == "split"
    assert decide({**ev, "candidates": [], "attempts": 3}).action == "skip"


def test_a_floor_retry_without_eviction_is_capped() -> None:
    # a card without the evicted mark (a floor with no body) cannot loop until the step limit
    card = {"phase": "floor", "candidates": []}
    assert decide({**card, "attempts": 2}).action == "retry"
    assert decide({**card, "attempts": 3}).action == "skip"
    assert decide({**card, "attempts": 3, "has_children": True}).action == "split"
    # the no-body card says the eviction was tried: it goes on at once
    assert decide({**card, "evicted": True}).action == "skip"


def test_fill_refine_anchor_and_blocked() -> None:
    assert decide({"phase": "fill"}).action == "accept"
    assert decide({"phase": "fill", "new_hard": 1}).action == "retry"
    assert decide({"phase": "fill", "new_hard": 1, "with_slack": True}).action == "accept"
    assert decide({"phase": "refine"}).action == "accept"
    assert decide({"phase": "anchor"}).action == "accept"
    a = decide({"phase": "stage", "local_hard": 0, "blocked": "held"})
    assert (a.action, a.reason) == ("stop", "held")
