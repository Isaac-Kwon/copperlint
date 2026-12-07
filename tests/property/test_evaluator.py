"""The evaluator's running score equals a full lint of the same placement after random moves.

Rules whose delta holds routed findings fixed (``holds_routing``) are left out: on a routed board their
full evaluation legitimately differs from the running sum."""

from __future__ import annotations

import math
import random
from dataclasses import replace
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from copperlint.io.kicad_file.reader import ReadResult, parse_board
from copperlint.pipeline import board_facts_provider, default_ruleset, load_fab, load_intent
from copperlint.rules.base import Move, holds_routing
from copperlint.rules.engine import lint
from copperlint.rules.registry import RuleSet
from copperlint.solver.evaluate import Evaluator

ROOT = Path(__file__).resolve().parents[2]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))
MOVES_PER_EXAMPLE = 8


def _ruleset() -> RuleSet:
    full = default_ruleset()
    return replace(full, rules=tuple(r for r in full.rules if not holds_routing(r)))


@cache
def _board(path: Path) -> tuple[ReadResult, dict[str, Any], Evaluator]:
    text = path.read_text(encoding="utf-8")
    read = parse_board(text)
    intent = load_intent(None)
    facts = dict(board_facts_provider(text, read)(read.static, read.placement, read.routing, intent))
    ev = Evaluator(read.static, read.placement, read.routing, intent, load_fab(None), _ruleset(), facts)
    return read, facts, ev


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
@given(seed=st.integers(0, 2**31 - 1))
def test_running_score_matches_full_lint(board: Path, seed: int) -> None:
    read, facts, base = _board(board)
    ev = base.fork()
    rng = random.Random(seed)
    p = ev.placement
    free = [i for i in range(p.n) if not bool(p.locked[i])]
    for _ in range(MOVES_PER_EXAMPLE):
        k = rng.choice((1, 1, 2))
        rows = tuple(sorted(rng.sample(free, k)))
        p = ev.placement
        ev.apply(
            Move(
                rows,
                tuple(int(p.x[r]) + rng.randint(-3_000_000, 3_000_000) for r in rows),
                tuple(int(p.y[r]) + rng.randint(-3_000_000, 3_000_000) for r in rows),
                tuple(rng.choice((0, 90_000, 180_000, 270_000, int(p.rot[r]))) for r in rows),
                tuple(int(p.side[r]) for r in rows),
            )
        )
    running, full = ev.score(), ev.full_score()
    assert running.hard_count == full.hard_count
    assert running.hard_magnitude == full.hard_magnitude
    assert math.isclose(running.soft, full.soft, rel_tol=1e-9, abs_tol=1e-9)
    if seed % 4:
        return  # the full engine run on every fourth example keeps the gate quick
    report = lint(
        read.static,
        ev.placement,
        read.routing,
        load_intent(None),
        load_fab(None),
        _ruleset(),
        facts=facts,
    )
    summary = report["body"]["summary"]
    assert summary["hard"] == running.hard_count
