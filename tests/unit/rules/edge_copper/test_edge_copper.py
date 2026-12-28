"""EDGE-COPPER: exact distance, what is left out, the fix, delta == full, and a building slot's outline."""

from __future__ import annotations

import dataclasses
import math
import random
from typing import Any

import pytest
from hard_boards import MM, Part, build, move_of, pose_after, rect, smd_pad, tht_pad
from perturb import Model, check_invariants
from soft_board_builder import check_deltas

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import BoardStatic, Outline, Pad, PadShape, Placement
from copperlint.pipeline import default_ruleset
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.edge_copper import EdgeCopper
from copperlint.solver.assemble.subboard import sub_board

RULE = EdgeCopper()
SIDE = 10 * MM
BOARD = Outline(rect(0, 0, SIDE, SIDE))
LIMIT = 500_000


def netted(pad: Pad, net: str = "N") -> Pad:
    return dataclasses.replace(pad, net=net)


def part(gap: int, **kw: Any) -> Part:
    """A part whose 1 mm square pad is ``gap`` nm from the right edge."""
    return Part(
        "U1", 2 * MM, 2 * MM, SIDE - gap - MM // 2, 5 * MM, pads=(netted(smd_pad("1", 0, 0, MM, MM)),), **kw
    )


def lint(
    parts: list[Part], outline: Outline = BOARD, facts: Any = None, intent: Any = None, **params: Any
) -> list[Violation]:
    static, placement, routing = build(parts, outline)
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts or {}, params=params)
    return RULE.violations(static, placement, routing, intent or {}, ctx)


@pytest.mark.parametrize(("gap", "fires"), [(LIMIT, False), (LIMIT - 1, True), (50_000, True), (0, True)])
def test_the_limit_is_exact(gap: int, fires: bool) -> None:
    vs = lint([part(gap)])
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit, v.side) == (gap, LIMIT, "mm", "top")
        assert (v.pins, v.nets) == (("U1.1",), ("N",))
        assert v.cost == pytest.approx((LIMIT - gap) / LIMIT)


def test_copper_outside_is_left_to_the_hard_rule() -> None:
    assert lint([part(-1_000)]) == []
    assert lint([part(-5 * MM)]) == []


def test_a_round_pad_is_measured_by_its_circle() -> None:
    corner = Outline(dataclasses.replace(BOARD.outer))
    x = y = SIDE - 900_000
    p = Part("U1", 2 * MM, 2 * MM, x, y, pads=(netted(tht_pad("1", 0, 0, MM)),))
    (v,) = lint([p], corner)
    assert (v.measured, v.side) == (400_000, "both")
    # a 45 degree edge: from the centre 600 um away along the diagonal
    cut = rect(4 * MM, 4 * MM, 6 * MM, 6 * MM)
    d = 700_000
    p = Part("U1", 2 * MM, 2 * MM, 6 * MM + d, 6 * MM + d, pads=(netted(tht_pad("1", 0, 0, MM)),))
    (v,) = lint([p], Outline(BOARD.outer, (cut,)))
    assert v.measured == pytest.approx(math.hypot(d, d) - 500_000, abs=1)


def test_a_custom_pad_is_measured_by_its_outline() -> None:
    base = netted(smd_pad("1", 0, 0, MM, MM))
    prim = rect(0, -100_000, 2 * MM, 100_000)
    pad = dataclasses.replace(base, shape=PadShape.CUSTOM, primitives=(prim,))
    p = Part("U1", 4 * MM, 2 * MM, SIDE - 2 * MM - 300_000, 5 * MM, pads=(pad,))
    (v,) = lint([p])
    assert v.measured == 300_000


def test_roles_anchors_and_part_limits() -> None:
    p = part(100_000)
    key = build([p], BOARD)[0].footprints[0].key

    def role(name: str, **kw: Any) -> list[Violation]:
        return lint([p], facts={"components": [{"id": key, "ref": "U1", "role": name}]}, **kw)

    assert role("connector") == role("mechanical") == []
    assert len(role("ic")) == len(role("passive")) == 1
    assert len(role("connector", skip_roles="")) == 1
    anchor = {"id": "A1", "component": "U1", "edge": "E", "status": "approved"}
    assert lint([p], intent={"anchors": [anchor]}) == []
    assert len(lint([p], intent={"anchors": [{**anchor, "status": "proposed"}]})) == 1
    assert lint([p], clearance_mm=0.1) == []
    assert lint([p], clearance_mm=0) == []


def test_the_fix_restores_the_clearance() -> None:
    parts = [part(100_000)]
    (v,) = lint(parts)
    (fix,) = RULE.fix_actions(v)
    assert fix.tool == "move_inward"
    assert (fix.args["dx_mm"], fix.args["dy_mm"]) == (-0.401, 0)
    parts = [dataclasses.replace(parts[0], x=parts[0].x - 401_000)]
    assert lint(parts) == []
    (v,) = lint([part(100_000, locked=True)])
    assert RULE.fix_actions(v) == [] and "(locked)" in RULE.hint(v)


def test_the_outline_of_a_building_slot_is_no_board_edge() -> None:
    static, placement, routing = build([part(100_000)], BOARD)
    ctx = RuleContext(RULE.id, 3.0, {})
    assert len(RULE.violations(static, placement, routing, {}, ctx)) == 1
    sb = sub_board(static, placement, {}, [0], (0, 0, SIDE, SIDE))
    ctx = RuleContext(RULE.id, 3.0, {}, facts=sb.facts)
    assert RULE.violations(sb.static, sb.placement, sb.routing, {}, ctx) == []


def _random_board(seed: int) -> tuple[random.Random, BoardStatic, Placement]:
    rng = random.Random(seed)
    parts = []
    for i in range(5):
        pads = (
            netted(smd_pad("1", -600_000, 0, 700_000, 500_000), f"A{i}"),
            netted(tht_pad("2", 600_000, 100_000, 800_000), f"B{i}"),
        )
        x, y = rng.randrange(0, SIDE), rng.choice((900_000, SIDE - 800_000))
        parts.append(Part(f"U{i}", 2 * MM, MM, x, y, pads=pads))
    static, placement, _ = build(parts, Outline(BOARD.outer, (rect(4 * MM, 4 * MM, 6 * MM, 6 * MM),)))
    return rng, static, placement


@pytest.mark.parametrize("seed", range(8))
def test_delta_is_the_difference_of_two_full_runs(seed: int) -> None:
    rng, static, placement = _random_board(seed)
    moves, cur = [], placement
    for _ in range(25):
        r = rng.randrange(5)
        m = move_of(
            cur, r, x=rng.randrange(0, SIDE), y=rng.randrange(0, SIDE),
            rot=rng.choice((0, 45_000, 90_000, 180_000)), side=rng.randrange(2),
        )  # fmt: skip
        moves.append(m)
        cur = pose_after(cur, m)
    check_deltas(RULE, static, placement, moves)


def test_declared_invariants() -> None:
    static, placement, routing = build([part(100_000)], BOARD)
    model: Model = (static, placement, routing)
    assert check_invariants(model, default_ruleset(), RULE) == []
