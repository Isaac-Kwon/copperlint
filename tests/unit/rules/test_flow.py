"""FLOW on the multi-channel test board."""

from __future__ import annotations

import copy
from typing import Any

import pattern_board_builder as pb
from perturb import check_invariants
from soft_board_builder import MM, check_deltas, move_of, run

from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset
from copperlint.rules.builtin.flow import Flow

RULE = Flow()
LOADED = parse_board(pb.board_text())
STATIC, IDEAL, ROUTING = LOADED.static, LOADED.placement, LOADED.routing
ROWS = {name: STATIC.index[path] for name, path in pb.tokens().items()}
INTENT = pb.intent(approved=True)


def r1_behind_j1() -> Any:
    return IDEAL.with_pose(ROWS["CH1/R"], x=int(1.5 * MM) - STATIC.origin[0])


def test_ideal_board_has_no_findings() -> None:
    assert run(RULE, STATIC, IDEAL, intent=INTENT)[0] == []


def test_a_stage_behind_the_one_before() -> None:
    [v] = run(RULE, STATIC, r1_behind_j1(), intent=INTENT)[0]
    assert (v.measured, v.unit) == (int(1.5 * MM), "mm")
    assert v.discriminator.startswith("ain1_flow|1|")
    assert v.refs == ("R101", "J1")


def test_stages_of_an_analog_channel() -> None:
    doc = copy.deepcopy(INTENT)
    t = pb.tokens()
    flow = next(e for e in doc["layout_patterns"] if e["id"] == "ain1_flow")
    del flow["stages"]
    flow["analog_channel"] = "ain1"
    found, ctx = run(RULE, STATIC, r1_behind_j1(), intent=doc)
    assert found == []
    assert [u.kind for u in ctx.unknowns] == ["FLOW:stage"]
    doc["analog_channels"] = [
        {
            "id": "ain1",
            "status": "approved",
            "stages": [
                {"role": "connector", "parts": [t["J1"]]},
                {"role": "series_r", "parts": [t["CH1/R"]]},
                {"role": "converter", "pin": f"{t['CH1/U']}.AIN"},
            ],
        }
    ]
    assert len(run(RULE, STATIC, r1_behind_j1(), intent=doc)[0]) == 1


def test_not_applicable_without_an_approved_entry() -> None:
    _, ctx = run(RULE, STATIC, IDEAL, intent=pb.intent(approved=False))
    assert ctx.not_applicable_reason and "flow" in ctx.not_applicable_reason


def test_deltas_match_full_evaluation() -> None:
    moves = [
        move_of(IDEAL, ROWS["CH1/R"], x=MM),
        move_of(IDEAL, ROWS["CH1/U"], x=12 * MM),
        move_of(IDEAL, ROWS["J1"], x=40 * MM),
        move_of(IDEAL, ROWS["CH2/U"], x=MM),
    ]
    check_deltas(RULE, STATIC, IDEAL, moves, intent=INTENT)


def test_declared_invariants() -> None:
    model = (STATIC, r1_behind_j1(), ROUTING)
    assert check_invariants(model, default_ruleset(), RULE, intent_doc=INTENT) == []
