"""Polish prices PART-AD last and refuses a candidate its bound already rules out; nothing else changes."""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

import pytest
from part_ad_support import mixed_board, random_move, split_board
from placer_helpers import FAB, RULESET
from soft_board_builder import simple_facts

from copperlint.rules.base import Move
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.explain import Recorder
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.moves import Mover
from copperlint.solver.place.objective import Objective
from copperlint.solver.place.polish import Polisher, accepts, tolerance

REAL_EVALUATE = Evaluator.evaluate


def _objective(config: PlaceConfig, make: Callable[[], Any] = mixed_board) -> tuple[Objective, Any, Any]:
    static, pl, intent = make()
    from copperlint.core.model import Routing

    rt = Routing()
    facts = simple_facts(static)
    obj = Objective.create(static, pl, rt, intent, FAB, RULESET, facts, config)
    return obj, (static, pl, rt, intent, facts), intent


@pytest.mark.parametrize("make", [mixed_board, split_board])
def test_unpruned_equals_full_and_pruned_is_never_accepted(make: Callable[[], Any]) -> None:
    # split_board: the analog ground is split at its boundary, so PART-AD's region is one hull that every
    # move of an analog part reshapes
    config = PlaceConfig()
    obj, (static, pl, *_), _ = _objective(config, make)
    assert "PART-AD" in obj.rule_ids
    rng = random.Random(7)
    n = len(static.footprints)
    pruned = plain = 0
    for _ in range(1200):
        cur = obj.placement
        mv = random_move(rng, cur, n)
        tau = tolerance(obj.soft)
        full = obj.evaluate(mv, forbid_hard_increase=True, exact=True)
        ev = obj.evaluate(mv, forbid_hard_increase=True, exact=True, reject_above=tau)
        if ev.pruned:
            pruned += 1
            assert ev.rejected and full.hard == (0, 0) and not accepts(full, tau)
        else:
            plain += 1
            assert ev == full
            assert [r for r, *_ in ev.by_rule] == [r for r, *_ in full.by_rule]
        if not full.rejected and accepts(full, tau) or (not full.rejected and rng.random() < 0.3):
            obj.apply(mv, full)
    assert pruned > 30 and plain > 30


def test_hard_lowering_moves_are_not_pruned() -> None:
    config = PlaceConfig()
    obj, (static, *_), _ = _objective(config)
    rng = random.Random(3)
    n = len(static.footprints)
    for _ in range(300):
        mv = random_move(rng, obj.placement, n)
        full = obj.evaluate(mv, forbid_hard_increase=True, exact=True)
        ev = obj.evaluate(mv, forbid_hard_increase=True, exact=True, reject_above=-1e9)
        if full.hard < (0, 0):
            assert not ev.pruned and ev == full


def _polish(prune: bool, monkeypatch: pytest.MonkeyPatch) -> tuple[bytes, Any, int, int]:
    config = PlaceConfig(polish_max_passes=3, max_candidates=20000, log_level="accepted")
    obj, (static, pl, rt, intent, _), _ = _objective(config)
    calls = {"pruned": 0}

    def spy(self: Evaluator, move: Move, **kw: Any) -> Any:
        if not prune:
            kw.pop("reject_above", None)
        ev = REAL_EVALUATE(self, move, **kw)
        calls["pruned"] += int(ev.pruned)
        return ev

    monkeypatch.setattr(Evaluator, "evaluate", spy)
    cons = build_constraints(static, pl, rt, intent, {}, config)
    shapes = Shapes(static)
    rec = Recorder(static, config)
    rec.attach(obj)
    rec.begin("polish", obj)
    Polisher(obj, cons, shapes, Mover(obj, cons, shapes), (), rec).run()
    return rec.move_log_bytes(), obj.snapshot(), rec.total_candidates, calls["pruned"]


def test_polish_gives_the_same_moves_poses_and_counts_with_pruning(monkeypatch: pytest.MonkeyPatch) -> None:
    log0, poses0, cand0, pruned0 = _polish(False, monkeypatch)
    log1, poses1, cand1, pruned1 = _polish(True, monkeypatch)
    assert pruned0 == 0 and pruned1 > 0
    assert (log1, poses1, cand1) == (log0, poses0, cand0)
    assert cand0 > 100


def test_a_part_ad_move_out_survives_the_polish_grid_snap() -> None:
    """The analog split outline's left edge is at x = -0.93 mm, off the 0.1 mm grid. D1 (2 x 2 mm) has to go
    11.93 mm left; without rounding the target onto the grid, polish would snap it 0.04 mm back inside."""
    from soft_board_builder import MM, Part, build, run

    from copperlint.core.model import Routing
    from copperlint.rules.builtin.part_ad import PartAd

    corners = ((70_000, 0), (20 * MM, 0), (70_000, 20 * MM), (20 * MM, 20 * MM))
    parts = [
        Part(f"A{i + 1}", [("1", 0, 0, f"AN{i + 1}")], at=at, half=(MM, MM)) for i, at in enumerate(corners)
    ]
    parts += [
        Part("D1", [("1", 0, 0, "DN")], at=(10 * MM, 10 * MM), half=(MM, MM)),
        Part("D2", [("1", 0, 0, "DM")], at=(40 * MM, 10 * MM)),
    ]
    static, pl, _ = build(parts)
    ana = {"id": "ANA", "kind": "analog", "components": ["A1", "A2", "A3", "A4"], "status": "approved",
           "ground_policy": "split_at_boundary", "provenance": {"source": "test"}}  # fmt: skip
    dig = {"id": "DIG", "kind": "digital", "components": ["D1", "D2"], "status": "approved",
           "ground_policy": "solid_partitioned", "provenance": {"source": "test"}}  # fmt: skip
    intent = {"partitions": [ana, dig]}
    rule = PartAd()
    (v,) = [v for v in run(rule, static, pl, intent=intent)[0] if v.discriminator == "intruder:ANA"]
    (fix,) = [f for f in rule.fix_actions(v) if f.tool == "move_out"]
    assert (fix.args["dx_mm"], fix.args["dy_mm"]) == (-12.0, 0.0)  # target -1.94 mm, rounded to -2.0 mm
    config = PlaceConfig()
    rt = Routing()
    obj = Objective.create(static, pl, rt, intent, FAB, RULESET, simple_facts(static), config)
    cons = build_constraints(static, pl, rt, intent, {}, config)
    shapes = Shapes(static)
    polisher = Polisher(obj, cons, shapes, Mover(obj, cons, shapes), (), Recorder(static, config))
    (mv,) = polisher._candidates(fix)  # pyright: ignore[reportPrivateUsage]
    assert isinstance(mv, Move) and mv.x == (-2 * MM,)
    after = pl.with_pose(mv.rows[0], x=mv.x[0], y=mv.y[0], rot=mv.rot[0], side=mv.side[0])  # type: ignore[arg-type]
    assert [u for u in run(rule, static, after, intent=intent)[0] if u.discriminator == "intruder:ANA"] == []
