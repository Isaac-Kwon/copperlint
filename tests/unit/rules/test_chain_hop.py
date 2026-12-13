"""CHAIN-HOP on the multi-channel test board."""

from __future__ import annotations

import copy
from typing import Any

import pattern_board_builder as pb
from perturb import check_invariants
from soft_board_builder import MM, check_deltas, move_of, run

from copperlint.core.model import Placement
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.rules.builtin.chain_hop import ChainHop

RULE = ChainHop()


def _board(placement: pb.PlacementName = "ideal") -> Any:
    loaded = parse_board(pb.board_text(placement=placement))
    return loaded.static, loaded.placement, loaded.routing


STATIC, IDEAL, ROUTING = _board()
ROWS = {name: STATIC.index[path] for name, path in pb.tokens().items()}
INTENT = pb.intent(approved=True)


def standalone(**fields: Any) -> dict[str, Any]:
    """The intent with the chain alone and its ``array`` tie replaced by ``fields``."""
    doc = copy.deepcopy(INTENT)
    chain = next(e for e in doc["layout_patterns"] if e["id"] == "adc_chain")
    del chain["array"]
    chain.update(fields)
    doc["layout_patterns"] = [chain]
    return doc


def shifted(placement: Placement, name: str, dx: float = 0, dy: float = 0) -> Placement:
    r = ROWS[name]
    return placement.with_pose(r, x=int(placement.x[r] + dx * MM), y=int(placement.y[r] + dy * MM))


def checks(placement: Placement, intent: dict[str, Any] = INTENT) -> list[tuple[str, int]]:
    found, _ = run(RULE, STATIC, placement, intent=intent)
    return [(v.discriminator.split("|")[3], int(v.discriminator.split("|")[1])) for v in found]


def test_ideal_board_has_no_findings() -> None:
    for doc in (INTENT, standalone(axis="S"), standalone(lattice={"pitch_mm": [0, 7.5]}), standalone()):
        assert checks(IDEAL, doc) == []
    ctx = run(RULE, STATIC, IDEAL)[1]
    assert RULE.instance_counts(STATIC, IDEAL, ROUTING, INTENT, ctx, []) == (14, 0)


def test_swapped_channels_break_order_and_hop_length() -> None:
    swapped = shifted(shifted(IDEAL, "CH3/U", dy=22.5), "CH6/U", dy=-22.5)
    found = checks(swapped)
    assert {c for c, _ in found} == {"uniform", "backtrack"}
    assert {i for c, i in found if c == "backtrack"} == {1, 2, 4, 5}


def test_a_long_hop_alone() -> None:
    assert checks(shifted(IDEAL, "CH8/U", dx=20), standalone()) == [("uniform", 6)]


def test_an_axis_sees_a_part_behind_the_one_before() -> None:
    found, _ = run(RULE, STATIC, shifted(IDEAL, "CH4/U", dy=-9), intent=standalone(axis="S"))
    back = [v for v in found if v.discriminator.endswith("backtrack")]
    assert [(v.measured, v.unit) for v in back] == [(int(1.5 * MM), "mm")]


def test_not_applicable_and_unknown() -> None:
    _, ctx = run(RULE, STATIC, IDEAL, intent=pb.intent(approved=False))
    assert ctx.not_applicable_reason and "chain" in ctx.not_applicable_reason
    doc = standalone(links=[{"from": "U99.1", "to": "U0.1"}])
    found, ctx = run(RULE, STATIC, IDEAL, intent=doc)
    assert found == []
    assert [u.kind for u in ctx.unknowns] == ["CHAIN-HOP:link"]


def test_deltas_match_full_evaluation() -> None:
    for doc in (INTENT, standalone(axis="S")):
        moves = [
            move_of(IDEAL, ROWS["CH3/U"], y=int(IDEAL.y[ROWS["CH6/U"]])),
            move_of(IDEAL, ROWS["CH1/U"], x=60 * MM),
            move_of(IDEAL, ROWS["CH8/U"], y=2 * MM),
            move_of(IDEAL, ROWS["J1"], x=50 * MM),
        ]
        check_deltas(RULE, STATIC, IDEAL, moves, intent=doc)


def test_declared_invariants() -> None:
    static, placement, routing = _board("scrambled")
    assert run(RULE, static, placement, intent=INTENT)[0]
    assert check_invariants((static, placement, routing), default_ruleset(), RULE, intent_doc=INTENT) == []
