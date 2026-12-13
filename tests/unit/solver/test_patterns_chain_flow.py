"""The chain and flow generators on the multi-channel test board: apply, then the paired rule is silent."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import numpy as np
import pattern_board_builder as pb
from soft_board_builder import MM, run

from copperlint.core.model import Placement
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.rules.builtin.chain_hop import ChainHop
from copperlint.rules.builtin.flow import Flow
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.patterns import base


def _load(placement: pb.PlacementName) -> Any:
    loaded = parse_board(pb.board_text(placement=placement))
    return loaded.static, loaded.placement, loaded.routing


STATIC, REFERENCE, ROUTING = _load("reference")
ROWS = {name: STATIC.index[path] for name, path in pb.tokens().items()}
CHAIN_ROWS = [ROWS[f"CH{k}/U"] for k in range(1, 9)]
RULES = {"CHAIN-HOP": ChainHop(), "FLOW": Flow()}


def intent(**chain_fields: Any) -> dict[str, Any]:
    """The test board's intent; with ``chain_fields`` they replace the chain's ``array`` tie."""
    doc = pb.intent(approved=True)
    if chain_fields:
        chain = next(e for e in doc["layout_patterns"] if e["id"] == "adc_chain")
        del chain["array"]
        chain.update(chain_fields)
    return doc


LATTICE = intent(lattice={"pitch_mm": [0, pb.PITCH_MM]})


def _moved(placement: Placement, proposal: base.Proposal) -> Placement:
    x, y, rot = np.array(placement.x), np.array(placement.y), np.array(placement.rot)
    for row, mx, my, mrot in proposal.moves:
        x[row], y[row], rot[row] = mx, my, mrot
    return replace(placement, x=x, y=y, rot=rot)


def _evaluator(placement: Placement, doc: Mapping[str, Any]) -> Evaluator:
    return Evaluator(STATIC, placement, ROUTING, load_intent(doc), load_fab(None), default_ruleset(), {})


def _apply(placement: Placement, doc: Mapping[str, Any], entry: str) -> tuple[base.Proposal, Placement]:
    proposal = base.generate(STATIC, placement, doc, entry, {})
    screened = base.screen(_evaluator(placement, doc), proposal)
    after = _moved(placement, screened)
    assert _evaluator(after, doc).hard_count <= _evaluator(placement, doc).hard_count
    return screened, after


def _findings(rule: str, placement: Placement, doc: Mapping[str, Any]) -> list[Any]:
    return run(RULES[rule], STATIC, placement, intent=doc)[0]


def test_standalone_chain_on_a_lattice() -> None:
    assert _findings("CHAIN-HOP", REFERENCE, LATTICE)
    proposal, after = _apply(REFERENCE, LATTICE, "adc_chain")
    assert proposal.skipped == ()
    assert sorted(m[0] for m in proposal.moves) == sorted(CHAIN_ROWS[1:])
    assert _findings("CHAIN-HOP", after, LATTICE) == []
    assert proposal == _apply(REFERENCE, LATTICE, "adc_chain")[0]


def test_standalone_chain_on_an_axis_repeats_the_median_spacing() -> None:
    ideal = _load("ideal")[1]
    doc = intent(axis="S")
    third = CHAIN_ROWS[3]
    start = ideal.with_pose(third, x=int(ideal.x[third]) + MM)
    proposal, after = _apply(start, doc, "adc_chain")
    assert [m[0] for m in proposal.moves] == [third]
    assert _findings("CHAIN-HOP", after, doc) == []
    assert int(after.x[third]) == int(ideal.x[third])


def test_a_locked_part_stays_and_the_rest_are_placed() -> None:
    locked = np.array(REFERENCE.locked)
    locked[CHAIN_ROWS[2]] = True
    proposal, after = _apply(replace(REFERENCE, locked=locked), LATTICE, "adc_chain")
    assert [(s.row, s.reason) for s in proposal.skipped] == [(CHAIN_ROWS[2], "locked")]
    assert len(proposal.moves) == 6
    third = STATIC.footprints[CHAIN_ROWS[2]].key
    assert all(third in v.ids for v in _findings("CHAIN-HOP", after, LATTICE))


def test_chains_that_move_nothing() -> None:
    for doc, word in ((intent(), "adc"), (intent(note="no direction"), "no array")):
        proposal = base.generate(STATIC, REFERENCE, doc, "adc_chain", {})
        assert proposal.moves == ()
        assert word in proposal.notes[0]
    parked = REFERENCE.with_pose(CHAIN_ROWS[0], x=150 * MM)
    proposal = base.generate(STATIC, parked, LATTICE, "adc_chain", {})
    assert [(s.row, s.reason) for s in proposal.skipped] == [(CHAIN_ROWS[0], "reference_unplaced")]


def test_flow_puts_the_stages_in_order() -> None:
    doc = intent()
    r = ROWS["CH1/R"]
    ox, oy = STATIC.origin
    y = 16 * MM - oy
    start = REFERENCE.with_pose(r, x=int(1.5 * MM) - ox, y=y)
    assert _findings("FLOW", start, doc)
    proposal, after = _apply(start, doc, "ain1_flow")
    assert _findings("FLOW", after, doc) == []
    assert ROWS["J1"] not in {m[0] for m in proposal.moves}
    # J1's courtyard ends at x = 5; the 1 mm gap and half the resistor lie beyond it
    assert (int(after.x[r]) + ox, int(after.y[r])) == (int(7.5 * MM), y)


def test_flow_leaves_a_locked_part_and_reports_it() -> None:
    locked = np.array(REFERENCE.locked)
    locked[ROWS["CH1/C1"]] = True
    proposal = base.generate(STATIC, replace(REFERENCE, locked=locked), intent(), "ain1_flow", {})
    assert [(s.row, s.reason) for s in proposal.skipped] == [(ROWS["CH1/C1"], "locked")]
    assert ROWS["CH1/C1"] not in {m[0] for m in proposal.moves}


def test_flow_needs_its_first_stage_on_the_board() -> None:
    parked = REFERENCE.with_pose(ROWS["J1"], x=150 * MM)
    proposal = base.generate(STATIC, parked, intent(), "ain1_flow", {})
    assert proposal.moves == ()
    assert [(s.row, s.reason) for s in proposal.skipped] == [(ROWS["J1"], "reference_unplaced")]
