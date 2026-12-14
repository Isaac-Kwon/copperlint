"""Properties of a placer run on small synthetic boards: determinism, constraints, monotonicity."""

from __future__ import annotations

import pytest
from place_boards import MM, synth
from placer_helpers import approved, full_lint, poses, run, same_bytes, with_locks

from copperlint.core.model import Placement


@pytest.mark.parametrize("mode", ["improve", "scratch"])
def test_same_seed_same_bytes(mode: str) -> None:
    static, pl, rt, facts = synth(10, 5, off_board=mode == "scratch")
    a = run(static, pl, rt, facts, mode=mode, seed=3, log_level="accepted")
    b = run(static, pl, rt, facts, mode=mode, seed=3, log_level="accepted")
    assert same_bytes(a.placement, b.placement)
    assert a.recorder.move_log_bytes() == b.recorder.move_log_bytes()
    assert a.recorder.move_log_bytes()  # something was accepted


def test_input_placement_is_not_modified() -> None:
    static, pl, rt, facts = synth(8, 2)
    before = poses(pl)
    run(static, pl, rt, facts)
    assert poses(pl) == before


@pytest.mark.parametrize("mode", ["improve", "readjust", "scratch"])
@pytest.mark.parametrize("seed", [1, 2])
def test_locks_grid_rotations_and_side_hold(mode: str, seed: int) -> None:
    static, pl0, rt, facts = synth(10, seed, off_board=mode == "scratch")
    locked = {1, 4, 7}
    pl = with_locks(pl0, locked)
    res = run(static, pl, rt, facts, mode=mode, seed=seed)
    before, after = poses(pl), poses(res.placement)
    cons = res.constraints
    for i in locked:
        assert after[i] == before[i]
        assert "locked" in cons.reasons[i]
    for i, (b, a) in enumerate(zip(before, after, strict=True)):
        assert a[3] == b[3]  # side never changes
        if a != b:
            assert cons.on_grid(a[0], a[1])
            assert a[2] in cons.rot_sets[i] or a[2] == b[2]
    assert res.key_after[:2] <= res.key_before[:2]


def test_hard_key_never_rises_between_stages() -> None:
    static, pl, rt, facts = synth(12, 4, off_board=True)
    res = run(static, pl, rt, facts, mode="scratch", seed=1)
    keys = [res.key_before[:2], *[s.key_after[:2] for s in res.stages]]
    legalise_on = [i for i, s in enumerate(res.stages) if s.name in ("legalise", "anneal", "polish")]
    for i in legalise_on:
        assert keys[i + 1] <= keys[i]
    assert res.key_after[:2] == (0, 0)


def test_lint_key_after_matches_a_full_lint_and_never_worsens() -> None:
    static, pl, rt, facts = synth(10, 6)
    res = run(static, pl, rt, facts, seed=2)
    b0, b1 = full_lint(static, pl, rt, facts), full_lint(static, res.placement, rt, facts)
    s0, s1 = b0["summary"], b1["summary"]
    assert (s1["hard"], s1["hard_magnitude"]) <= (s0["hard"], s0["hard_magnitude"])
    if (s1["hard"], s1["hard_magnitude"]) == (s0["hard"], s0["hard_magnitude"]):
        assert s1["soft_cost"] <= s0["soft_cost"] + 1e-6
    assert abs(res.key_after[2] - s1["soft_cost"]) < 1e-5


def test_polish_converges_and_a_second_run_never_worsens() -> None:
    static, pl, rt, facts = synth(8, 9)
    # this board takes 22 passes: the hull term of PLACE-SPREAD leads polish to a lower key than it had
    first = run(static, pl, rt, facts, seed=1, polish_max_passes=40, max_candidates=200_000)
    assert first.stages[-1].stopped == "converged"
    second = run(static, first.placement, rt, facts, seed=1, polish_max_passes=40, max_candidates=200_000)
    # groups are derived again from the new poses, so a second run may still find group moves; it never
    # makes the key worse
    assert second.key_after[:2] == first.key_after[:2]
    assert second.key_after[2] <= first.key_after[2] + 1e-9


def test_improve_on_legal_board_is_never_worse() -> None:
    static, pl, rt, facts = synth(8, 11)
    for seed in (1, 2, 3):
        res = run(static, pl, rt, facts, seed=seed)
        assert res.key_after <= (res.key_before[0], res.key_before[1], res.key_before[2] + 1e-9)


def test_macros_keep_their_relative_poses() -> None:
    static, pl, rt, facts = synth(12, 3)
    intent = {"groups": [approved(id="m1", components=["C2", "C3", "R6"], macro=True)]}
    res = run(static, pl, rt, facts, intent, mode="scratch", seed=1)
    rows = [next(i for i, f in enumerate(static.footprints) if f.ref == r) for r in ("C2", "C3", "R6")]

    def rel(p: Placement) -> list[tuple[int, int, int]]:
        x0, y0, r0 = int(p.x[rows[0]]), int(p.y[rows[0]]), int(p.rot[rows[0]])
        return [(int(p.x[r]) - x0, int(p.y[r]) - y0, (int(p.rot[r]) - r0) % 360_000) for r in rows]

    assert rel(res.placement) == rel(pl)
    assert {g.id for g in res.groups} >= {"m1"}


def test_macro_with_a_locked_member_is_frozen_whole() -> None:
    static, pl, rt, facts = synth(12, 3)
    rows = [next(i for i, f in enumerate(static.footprints) if f.ref == r) for r in ("C2", "C3")]
    pl = with_locks(pl, {rows[0]})
    intent = {"groups": [approved(id="m1", components=["C2", "C3"], macro=True)]}
    res = run(static, pl, rt, facts, intent, seed=1)
    for r in rows:
        assert poses(res.placement)[r] == poses(pl)[r]
        assert res.constraints.frozen(r)


def test_anchor_snap_satisfies_hard_anchor_and_respects_locks() -> None:
    static, pl, rt, facts = synth(10, 8)
    ref = "U1"
    row = next(i for i, f in enumerate(static.footprints) if f.ref == ref)
    other = next(i for i, f in enumerate(static.footprints) if f.ref == "C4")
    ox, oy = static.origin
    intent = {
        "anchors": [
            approved(id="a1", component=ref, at_mm=[10.0 + ox / MM, 12.0 + oy / MM], rot_deg=90),
            approved(id="a2", component="C4", at_mm=[5.0, 5.0]),
        ]
    }
    res = run(static, with_locks(pl, {other}), rt, facts, intent, seed=1)
    assert poses(res.placement)[row][:3] == (10 * MM, 12 * MM, 90_000)
    assert poses(res.placement)[other] == poses(pl)[other]  # locked part is reported, not moved
    assert any("C4" in n for n in res.anchor_notes)
    body = full_lint(static, res.placement, rt, facts, intent)
    anchor_hits = [v for v in body["violations"] if v["rule"] == "HARD-ANCHOR"]
    assert [v["refs"] for v in anchor_hits] == [["C4"]]


def test_translating_the_board_translates_the_result() -> None:
    from dataclasses import replace

    import numpy as np

    from copperlint.core.model import Outline, Polygon

    static, pl, rt, facts = synth(8, 12)
    shift = 3 * MM
    pl2 = Placement(
        x=pl.x + shift,
        y=pl.y + shift,
        rot=pl.rot,
        side=pl.side,
        locked=pl.locked,
        outline=Outline(Polygon(pl.outline.outer.pts + shift)),
    )
    assert replace is not None and np is not None
    a = run(static, pl, rt, facts, seed=4)
    b = run(static, pl2, rt, facts, seed=4)
    assert a.moved == b.moved
    assert (b.placement.x - shift).tolist() == a.placement.x.tolist()
    assert (b.placement.y - shift).tolist() == a.placement.y.tolist()
    assert b.placement.rot.tolist() == a.placement.rot.tolist()


def test_anneal_is_deterministic_and_never_raises_hard() -> None:
    static, pl, rt, facts = synth(8, 14)
    kw = {"anneal": True, "anneal_levels": 4, "anneal_moves_per_row": 20, "log_level": "accepted"}
    a = run(static, pl, rt, facts, seed=5, **kw)
    b = run(static, pl, rt, facts, seed=5, **kw)
    assert a.recorder.move_log_bytes() == b.recorder.move_log_bytes()
    assert same_bytes(a.placement, b.placement)
    assert a.key_after[:2] <= a.key_before[:2]
    names = [s.name for s in a.stages]
    assert "anneal" in names and a.stages[names.index("anneal")].status == "ran"


def test_move_log_sums_to_the_score_change() -> None:
    import json

    static, pl, rt, facts = synth(10, 15)
    res = run(static, pl, rt, facts, seed=1, log_level="accepted")
    lines = [json.loads(x) for x in res.recorder.move_log_bytes().splitlines()]
    total = sum(x["dsoft"] for x in lines)
    assert abs(total - (res.key_after[2] - res.key_before[2])) < 1e-4 * max(1, len(lines))
    assert [x["seq"] for x in lines] == sorted(x["seq"] for x in lines)
