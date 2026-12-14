"""Bench: ``run_placer`` with the patterns held rigid, after ``apply_pattern`` on the multi-channel test
board. It must end without HARD findings or channel findings and use no more placer work than without the
patterns (candidate evaluations: a count, so the result does not depend on the machine)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest
from pattern_board_builder import board_text, intent, tokens

from copperlint.core.model import Placement
from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.placing import with_pattern_bodies
from copperlint.rules.base import RuleContext
from copperlint.rules.registry import REGISTRY
from copperlint.solver.actions import resolve_actions
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.place import place
from copperlint.solver.place.config import PlaceConfig

pytestmark = pytest.mark.bench

BOARD = parse_board(board_text(placement="reference"))
STATIC = BOARD.static


def evaluator(placement: Placement, doc: dict[str, object]) -> Evaluator:
    return Evaluator(STATIC, placement, BOARD.routing, doc, load_fab(None), default_ruleset(), {})


@pytest.mark.parametrize("locked_part", [None, "CH3/C1"])
def test_rigid_patterns_cost_no_more_work(locked_part: str | None) -> None:
    doc = load_intent(intent(approved=True))
    start = BOARD.placement
    if locked_part is not None:
        flags = np.array(start.locked)
        flags[STATIC.index[tokens()[locked_part]]] = True
        start = replace(start, locked=flags)
    ev = evaluator(start, doc)
    calls = [{"tool": "apply_pattern", "args": {"entry": e}} for e in ("adc", "outs")]
    assert resolve_actions(ev, calls).ok
    applied = ev.placement
    facts = extract_facts(STATIC, BOARD.routing, {}, {})

    work: dict[str, int] = {}
    for mode in ("rigid", "off"):
        config, notes = with_pattern_bodies(STATIC, applied, doc, PlaceConfig(), mode)
        result = place(STATIC, applied, BOARD.routing, doc, load_fab(None), default_ruleset(), facts, config)
        work[mode] = sum(s.as_dict()["candidates"] for s in result.stages)
        print(f"locked={locked_part} patterns={mode}: {work[mode]} candidates {notes}")
        if mode == "off" or locked_part is not None:
            continue
        assert [b.id for b in config.bodies] == ["pattern:adc", "pattern:outs"]
        assert evaluator(result.placement, doc).hard_count == 0
        for rule_id in ("SYM-CHANNEL", "PAT-GRID"):
            ctx = RuleContext(rule_id, 1.0, {})
            rule = REGISTRY.get(rule_id)
            assert not rule.violations(STATIC, result.placement, BOARD.routing, doc, ctx), rule_id
    if locked_part is None:
        assert work["rigid"] <= work["off"], work


def test_boards_without_approved_patterns_keep_their_config() -> None:
    config = PlaceConfig()
    for doc in (load_intent(None), load_intent(intent(approved=False))):
        same, notes = with_pattern_bodies(STATIC, BOARD.placement, doc, config, "rigid")
        assert same is config and notes == ()
