"""The array and mirror generator and its rigid-body constraint on the synthetic multi-channel board."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import numpy as np
import pytest
from pattern_board_builder import CHANNEL_ROLES, board_text, intent, tokens

from copperlint.core.model import Placement, Side
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.placing import with_pattern_bodies
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.registry import REGISTRY
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.patterns import base
from copperlint.solver.patterns.constraint import pattern_bodies
from copperlint.solver.place.config import BodySpec, PlaceConfig
from copperlint.solver.place.constraints import build_constraints

IDS = ("SYM-CHANNEL", "PAT-GRID", "PAT-BLOCK", "PAT-ORDER")
BOARD = parse_board(board_text(placement="reference"))
TOKENS = tokens()
ROWS = {
    name: next(i for i, fp in enumerate(BOARD.static.footprints) if fp.symbol_path == path)
    for name, path in TOKENS.items()
}


def apply(entry: str, placement: Placement, opts: base.GenOptions | None = None) -> tuple[Any, Placement]:
    doc = load_intent(intent(approved=True))
    proposal = base.generate(BOARD.static, placement, doc, entry, {}, opts)
    ev = Evaluator(BOARD.static, placement, BOARD.routing, doc, load_fab(None), default_ruleset(), {})
    proposal = base.screen(ev, proposal)
    x, y, rot = np.array(placement.x), np.array(placement.y), np.array(placement.rot)
    for r, mx, my, mrot in proposal.moves:
        x[r], y[r], rot[r] = mx, my, mrot
    return proposal, replace(placement, x=x, y=y, rot=rot)


def findings(entry: str, p: Placement) -> list[Violation]:
    doc = intent(approved=True)
    doc["layout_patterns"] = [e for e in doc["layout_patterns"] if e["id"] in (entry, "adc_chain")]
    return [
        v
        for rule_id in IDS
        for v in REGISTRY.get(rule_id).violations(
            BOARD.static, p, BOARD.routing, doc, RuleContext(rule_id, 1.0, {})
        )
    ]


def hard(p: Placement) -> int:
    ev = Evaluator(BOARD.static, p, BOARD.routing, load_intent(None), load_fab(None), default_ruleset(), {})
    return ev.hard_count


def locked(name: str) -> Placement:
    flags = np.array(BOARD.placement.locked)
    flags[ROWS[name]] = True
    return replace(BOARD.placement, locked=flags)


@pytest.mark.parametrize(("entry", "moves"), [("adc", 28), ("outs", 4)])
def test_apply_leaves_no_finding_and_no_new_hard(entry: str, moves: int) -> None:
    assert findings(entry, BOARD.placement)
    proposal, after = apply(entry, BOARD.placement)
    assert len(proposal.moves) == moves and proposal.skipped == ()
    assert findings(entry, after) == []
    assert hard(after) < hard(BOARD.placement)
    assert apply(entry, BOARD.placement)[0] == proposal
    assert apply(entry, after)[0].moves == ()


def test_the_reference_channel_never_moves_and_channels_filter() -> None:
    proposal, _ = apply("adc", BOARD.placement, base.GenOptions(channels=("CH1", "CH4")))
    assert {m[0] for m in proposal.moves} == {ROWS[f"CH4/{r}"] for r in CHANNEL_ROLES}
    with pytest.raises(base.PatternError, match="unknown_channel"):
        apply("adc", BOARD.placement, base.GenOptions(channels=("CH9",)))


def test_a_locked_member_stays_and_is_the_only_one_reported() -> None:
    proposal, after = apply("adc", locked("CH3/C1"))
    assert [(s.row, s.reason) for s in proposal.skipped] == [(ROWS["CH3/C1"], "locked")]
    assert len(proposal.moves) == 27
    doc = intent(approved=True)
    doc["layout_patterns"] = doc["layout_patterns"][:1]
    ctx = RuleContext("SYM-CHANNEL", 1.0, {})
    found = REGISTRY.get("SYM-CHANNEL").violations(BOARD.static, after, BOARD.routing, doc, ctx)
    assert {v.ids[0] for v in found} == {BOARD.static.footprints[ROWS["CH3/C1"]].key}


def test_a_locked_lead_anchors_its_channel() -> None:
    start = locked("CH3/U")
    lead = ROWS["CH3/U"]
    # half a millimetre off its lattice site (the board origin is the outline centre)
    ox, oy = BOARD.static.origin
    at = (23_500_000 - ox, 25_000_000 - oy)
    start = start.with_pose(lead, x=at[0], y=at[1])
    proposal, after = apply("adc", start)
    assert [(s.row, s.reason) for s in proposal.skipped] == [(lead, "locked_lead")]
    assert (int(after.x[lead]), int(after.y[lead])) == at
    found = findings("adc", after)
    assert not [v for v in found if v.rule == "SYM-CHANNEL"]
    assert {(v.rule, v.extra["channel"]) for v in found if v.rule == "PAT-GRID"} == {("PAT-GRID", "CH3")}


def test_side_mismatch_and_unplaced_reference() -> None:
    flipped = BOARD.placement.with_pose(ROWS["CH2/R"], side=Side.BOTTOM)
    proposal, _ = apply("adc", flipped)
    assert [(s.row, s.reason) for s in proposal.skipped] == [(ROWS["CH2/R"], "side_mismatch")]
    away = BOARD.placement.with_pose(ROWS["CH1/U"], x=500_000_000)
    proposal, _ = apply("adc", away)
    assert proposal.moves == () and [s.reason for s in proposal.skipped] == ["reference_unplaced"]


def test_an_array_without_a_lattice_is_not_generated() -> None:
    doc = intent(approved=True)
    del doc["layout_patterns"][0]["lattice"]
    with pytest.raises(base.PatternError, match="pattern_no_lattice"):
        base.generate(BOARD.static, BOARD.placement, doc, "adc", {})


def test_bodies_only_for_entries_that_agree() -> None:
    doc = intent(approved=True)
    bodies, notes = pattern_bodies(BOARD.static, BOARD.placement, doc)
    assert bodies == () and len(notes) == 2 and all("apply_pattern" in n for n in notes)
    _, after = apply("adc", BOARD.placement)
    _, after = apply("outs", after)
    bodies, notes = pattern_bodies(BOARD.static, after, doc)
    assert notes == ()
    assert [(b.id, len(b.members)) for b in bodies] == [("pattern:adc", 32), ("pattern:outs", 8)]
    assert bodies[0].lead == BOARD.static.footprints[ROWS["CH1/U"]].key
    taken = BodySpec("asm", BOARD.static.footprints[ROWS["CH2/U"]].key, ())
    bodies, notes = pattern_bodies(BOARD.static, after, doc, (taken,))
    assert len(bodies[0].members) == 31 and len(notes) == 1
    assert pattern_bodies(BOARD.static, after, intent(approved=False)) == ((), ())


def test_a_locked_macro_partner_keeps_an_array_part_frozen() -> None:
    doc = intent(approved=True)
    pair = [TOKENS["CH3/U"], TOKENS["U0"]]
    group = {"id": "g3", "status": "approved", "provenance": {"by": "human"}, "macro": True}
    doc["groups"] = [{**group, "components": pair, "lead": TOKENS["U0"]}]
    doc = load_intent(doc)
    static = BOARD.static
    _, after = apply("adc", BOARD.placement)
    locked = np.array(after.locked)
    locked[ROWS["U0"]] = True
    after = replace(after, locked=locked)
    cfg, _ = with_pattern_bodies(static, after, doc, PlaceConfig(), "rigid")
    cons = build_constraints(static, after, BOARD.routing, doc, {}, cfg)
    assert cfg.bodies and "macro" in cons.reasons[ROWS["CH3/U"]]
