"""The one evaluator and the one site search behind both the daemon and the placer."""

from __future__ import annotations

from hard_boards import MM, Part, build, row
from mixed_support import trk
from place_boards import synth
from placer_helpers import FAB, RULESET

from copperlint.core.model import Routing
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.rules.base import Move, holds_routing
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.legalise import ring_points, search_site
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.objective import Objective


def test_objective_is_the_evaluator_with_search_options() -> None:
    static, pl, rt, facts = synth(10, 2)
    obj = Objective.create(static, pl, rt, {}, FAB, RULESET, facts, PlaceConfig())
    plain = Evaluator(static, pl, rt, {}, FAB, RULESET, facts)
    assert isinstance(obj, Evaluator)
    mv = Move((1,), (pl.x[1] + 700_000,), (pl.y[1] - 300_000,), (int(pl.rot[1]),), (int(pl.side[1]),))
    a, b = obj.evaluate(mv), plain.evaluate(mv)
    assert (a.dc, a.dm) == (b.dc, b.dm) and abs(a.dsoft - b.dsoft) < 1e-9
    d = plain.delta(mv)
    assert (d.hard_count, d.hard_magnitude) == (b.dc, b.dm) and abs(d.soft - b.dsoft) < 1e-9
    assert plain.key() == obj.key()


def test_loop_only_freezes_rules_that_hold_copper_findings() -> None:
    static, pl, rt, facts = synth(6, 1)
    routed = Routing(tracks=(trk(0, 0, 1, 0, net="N"),))
    obj = Objective.create(static, pl, routed, {}, FAB, RULESET, facts, PlaceConfig())
    held = {r.id for r in RULESET.rules if holds_routing(r) or r.needs}
    assert not held & set(obj.rule_ids)
    assert set(obj.frozen_cost) <= held
    # without copper there is nothing to hold: only the rules that need routing data stay out
    bare = Objective.create(static, pl, rt, {}, FAB, RULESET, facts, PlaceConfig())
    assert set(bare.frozen_cost) <= {r.id for r in RULESET.rules if r.needs}


def test_fork_and_snapshot_restore_are_independent() -> None:
    static, pl, rt, facts = synth(8, 3)
    ev = Evaluator(static, pl, rt, {}, FAB, RULESET, facts)
    other = ev.fork()
    start = ev.snapshot()
    mv = Move((0,), (pl.x[0] + 900_000,), (pl.y[0],), (int(pl.rot[0]),), (int(pl.side[0]),))
    other.apply(mv)
    assert ev.snapshot() == start and other.pose(0)[0] == int(pl.x[0]) + 900_000
    assert ev.placement is ev.placement and other.placement is not ev.placement
    other.set_poses(start)
    assert other.key() == ev.key()


def _overlap_board() -> tuple[Evaluator, int]:
    static, pl, rt = build([Part("A", MM, MM, 0, 0, locked=True), Part("B", MM, MM, 200_000, 0)])
    ev = Evaluator(static, pl, Routing(), load_intent(None), load_fab(None), default_ruleset(), {})
    return ev, row(static, "B")


def test_site_search_never_makes_hard_worse_and_is_repeatable() -> None:
    ev, b = _overlap_board()
    involved = {rid: n[b] for rid, n in ev.hard_rows_by_rule().items() if n.get(b)}
    assert involved
    kw = {"centre": (200_000, 0), "rots": (0,), "spacing": 100_000, "rings": 30, "max_checks": 5000}
    first = search_site(ev, b, ring=ring_points, clear=involved, **kw)  # type: ignore[arg-type]
    second = search_site(ev, b, ring=ring_points, clear=involved, **kw)  # type: ignore[arg-type]
    assert first == second and first.status == "found" and first.pose is not None
    x, y, rot = first.pose
    before = ev.key()
    ev.apply(Move((b,), (x,), (y,), (rot,), (0,)))
    after = ev.key()
    assert (after[0], after[1]) < (before[0], before[1])
    assert ev.hard_rows().get(b, 0) == 0


def test_site_search_is_bounded_by_its_budget() -> None:
    ev, b = _overlap_board()
    site = search_site(
        ev,
        b,
        centre=(200_000, 0),
        rots=(0,),
        spacing=100_000,
        rings=30,
        max_checks=3,
        clear={"HARD-OVERLAP": 1},
    )
    assert site.status == "budget" and site.checks <= 3 and site.pose is None


def test_site_search_reports_none_when_no_ring_has_a_site() -> None:
    ev, b = _overlap_board()
    site = search_site(
        ev,
        b,
        centre=(200_000, 0),
        rots=(0,),
        spacing=100_000,
        rings=2,
        max_checks=5000,
        clear={"HARD-OVERLAP": 1},
    )
    assert site.status == "none"
