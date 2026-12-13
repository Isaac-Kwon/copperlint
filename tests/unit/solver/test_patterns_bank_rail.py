"""The bank and edge rail generators on the multi-channel test board: applying them clears their rules."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest
from pattern_board_builder import board_text, intent, tokens
from soft_board_builder import run

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Placement
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.rules.registry import REGISTRY
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.patterns import base

_read = parse_board(board_text(placement="reference"))
STATIC, PLACEMENT, ROUTING = _read.static, _read.placement, _read.routing
TOKENS = tokens()
INTENT = intent(approved=True)
CASES = [("ctl_bank", "BANK-CROSS", "RB"), ("jacks", "EDGE-PITCH", "J")]


def _row(name: str) -> int:
    return STATIC.index[TOKENS[name]]


def _scattered(prefix: str) -> Placement:
    """Parts 2/5 and 4/7 swapped, part 3 nudged off its place."""
    out = PLACEMENT
    for a, b in ((2, 5), (4, 7), (5, 2), (7, 4)):
        here, there = _row(f"{prefix}{a}"), _row(f"{prefix}{b}")
        out = out.with_pose(here, x=int(PLACEMENT.x[there]), y=int(PLACEMENT.y[there]))
    third = _row(f"{prefix}3")
    return out.with_pose(third, x=int(PLACEMENT.x[third]) + 500_000, y=int(PLACEMENT.y[third]) + 200_000)


def _apply(placement: Placement, proposal: base.Proposal) -> Placement:
    x, y, rot = np.array(placement.x), np.array(placement.y), np.array(placement.rot)
    for row, mx, my, mrot in proposal.moves:
        x[row], y[row], rot[row] = mx, my, mrot
    return replace(placement, x=x, y=y, rot=rot)


def _generate(placement: Placement, entry: str, frozen: dict[int, str] | None = None) -> base.Proposal:
    ev = Evaluator(STATIC, placement, ROUTING, load_intent(INTENT), load_fab(None), default_ruleset(), {})
    proposal = base.generate(STATIC, placement, INTENT, entry, frozen or {})
    return base.screen(ev, proposal)


def _hard(placement: Placement) -> int:
    ev = Evaluator(STATIC, placement, ROUTING, load_intent(INTENT), load_fab(None), default_ruleset(), {})
    return ev.score().hard_count


@pytest.mark.parametrize(("entry", "rule", "prefix"), CASES)
def test_apply_clears_the_rule(entry: str, rule: str, prefix: str) -> None:
    start = _scattered(prefix)
    assert run(REGISTRY.get(rule), STATIC, start, intent=INTENT)[0]
    proposal = _generate(start, entry)
    assert proposal == _generate(start, entry)
    assert proposal.skipped == ()
    done = _apply(start, proposal)
    assert run(REGISTRY.get(rule), STATIC, done, intent=INTENT)[0] == []
    assert _hard(done) <= _hard(start)
    # the pattern board's own poses are what the generator builds
    assert _generate(done, entry).moves == ()


@pytest.mark.parametrize(("entry", "rule", "prefix"), CASES)
def test_a_locked_member_stays_and_is_the_only_finding(entry: str, rule: str, prefix: str) -> None:
    start = _scattered(prefix)
    locked = _row(f"{prefix}3")
    proposal = _generate(start, entry, {locked: "intent_lock"})
    assert [(s.row, s.reason) for s in proposal.skipped] == [(locked, "locked")]
    assert locked not in [m[0] for m in proposal.moves]
    found = run(REGISTRY.get(rule), STATIC, _apply(start, proposal), intent=INTENT)[0]
    assert all(STATIC.footprints[locked].key in v.ids for v in found)
    if rule == "EDGE-PITCH":
        assert [v.extra["check"] for v in found] == ["align", "pitch"]


@pytest.mark.parametrize(("entry", "rule", "prefix"), CASES)
def test_nothing_moves_while_the_first_part_is_off_the_board(entry: str, rule: str, prefix: str) -> None:
    first = _row(f"{prefix}1")
    off = PLACEMENT.with_pose(first, x=500_000_000)
    proposal = _generate(off, entry)
    assert proposal.moves == ()
    assert [(s.row, s.reason) for s in proposal.skipped] == [(first, "reference_unplaced")]
