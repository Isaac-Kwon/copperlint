"""The HARD findings the legaliser keeps move by move equal a full HARD evaluation after every move.

Random moves on the fixture boards (with two keepout areas added, so every local HARD rule has findings):
jitters, parts dropped onto other parts, parts parked beyond the board edge, multi-row moves and restored
snapshots. After each one the kept findings, the per-row view and every ``LocalRule.row_findings`` are
compared with ``hard_violations()``."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import replace
from functools import cache
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from copperlint.core.model import Polygon, RuleArea
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import board_facts_provider, default_ruleset, load_fab, load_intent
from copperlint.rules.base import LocalRule, Move, Violation, holds_routing
from copperlint.rules.registry import RuleSet
from copperlint.solver.evaluate import Evaluator, HardFindings, finding_key
from copperlint.solver.place.geom import outline_box

ROOT = Path(__file__).resolve().parents[2]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))
MOVES_PER_EXAMPLE = 10


def _ruleset() -> RuleSet:
    full = default_ruleset()
    return replace(full, rules=tuple(r for r in full.rules if r.tier == "HARD" and not holds_routing(r)))


def _rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.int64))


@cache
def _board(path: Path) -> Evaluator:
    text = path.read_text(encoding="utf-8")
    read = parse_board(text)
    x0, y0, x1, y1 = outline_box(read.placement.outline)
    w, h = x1 - x0, y1 - y0
    areas = (
        RuleArea(
            "ko-fp",
            ("B.Cu", "F.Cu"),
            _rect(x0 + w // 3, y0 + h // 3, x0 + w // 2, y0 + h // 2),
            ("footprints",),
        ),
        RuleArea("ko-pads", ("F.Cu",), _rect(x0 + w // 2, y0 + h // 2, x0 + 2 * w // 3, y1), ("pads",)),
    )
    static = replace(read.static, rule_areas=(*read.static.rule_areas, *areas))
    intent = load_intent(None)
    facts = dict(board_facts_provider(text, read)(static, read.placement, read.routing, intent))
    return Evaluator(static, read.placement, read.routing, intent, load_fab(None), _ruleset(), facts)


def _key(v: Violation) -> tuple[str, tuple[str, ...], int]:
    return finding_key((v.rule, v.ids, v.magnitude))


def _random_move(ev: Evaluator, rng: random.Random, free: list[int]) -> Move:
    p = ev.placement
    x0, y0, x1, y1 = outline_box(p.outline)
    rows = tuple(sorted(rng.sample(free, rng.choice((1, 1, 1, 2, 3)))))
    xs: list[int] = []
    ys: list[int] = []
    for r in rows:
        kind = rng.random()
        if kind < 0.35:  # jitter
            xs.append(int(p.x[r]) + rng.randint(-3_000_000, 3_000_000))
            ys.append(int(p.y[r]) + rng.randint(-3_000_000, 3_000_000))
        elif kind < 0.7:  # onto another part
            o = rng.randrange(p.n)
            xs.append(int(p.x[o]) + rng.randint(-500_000, 500_000))
            ys.append(int(p.y[o]) + rng.randint(-500_000, 500_000))
        elif kind < 0.85:  # parked beyond the right edge
            xs.append(x1 + rng.randint(-2_000_000, 20_000_000))
            ys.append(rng.randint(y0, y1))
        else:  # anywhere on the board
            xs.append(rng.randint(x0, x1))
            ys.append(rng.randint(y0, y1))
    return Move(
        rows,
        tuple(xs),
        tuple(ys),
        tuple(rng.choice((0, 90_000, 180_000, 270_000, int(p.rot[r]))) for r in rows),
        tuple(int(p.side[r]) for r in rows),
    )


def _assert_in_step(ev: Evaluator, found: HardFindings, rng: random.Random) -> None:
    full = ev.hard_violations()
    assert sorted(finding_key(f) for f in found.findings()) == sorted(_key(v) for v in full)
    index = ev.static.index
    for r in rng.sample(range(ev.n), min(8, ev.n)):
        want = Counter(_key(v) for v in full if any(index.get(k) == r for k in v.ids))
        assert Counter(finding_key(f) for f, _ in found.involving(r)) == want
    placement = ev.placement
    subset = set(rng.sample(range(ev.n), max(1, ev.n // 4)))
    for rule, state in ev.hard_states():
        if not isinstance(rule, LocalRule):
            continue
        mine = [v for v in full if v.rule == rule.id]
        everything = rule.row_findings(state, placement, range(ev.n))
        assert [(f.ids, f.magnitude) for f in everything] == [(v.ids, v.magnitude) for v in mine]
        part = rule.row_findings(state, placement, subset)
        want = [(v.ids, v.magnitude) for v in mine if any(index.get(k) in subset for k in v.ids)]
        assert [(f.ids, f.magnitude) for f in part] == want
        assert all(set(f.rows) == {index[k] for k in f.ids} for f in part)


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
@given(seed=st.integers(0, 2**31 - 1))
def test_kept_hard_findings_equal_the_full_evaluation(board: Path, seed: int) -> None:
    ev = _board(board).fork()
    rng = random.Random(seed)
    free = [i for i in range(ev.n) if not bool(ev.placement.locked[i])]
    found = HardFindings(ev)
    _assert_in_step(ev, found, rng)
    saved = ev.snapshot()
    for step in range(MOVES_PER_EXAMPLE):
        if step == MOVES_PER_EXAMPLE // 2 and rng.random() < 0.5:
            ev.set_poses(saved)  # an incumbent restored: every state is rebuilt
        else:
            ev.apply(_random_move(ev, rng, free))
        _assert_in_step(ev, found, rng)
    found.check()


def test_a_pile_reports_its_overlaps_and_a_cleared_row_drops_them() -> None:
    """Every free part dropped on one spot, then one moved far away: its pairs leave, the rest stay."""
    ev = _board(BOARDS[0]).fork()
    found = HardFindings(ev)
    found.verify = True  # every sync is compared with the full evaluation
    free = [i for i in range(ev.n) if not bool(ev.placement.locked[i])][:12]
    p = ev.placement
    x, y = int(p.x[free[0]]), int(p.y[free[0]])
    ev.apply(Move(tuple(free), (x,) * len(free), (y,) * len(free), (0,) * len(free), (0,) * len(free)))
    assert sorted(finding_key(f) for f in found.findings()) == sorted(_key(v) for v in ev.hard_violations())
    r = free[0]
    assert any(f[0] == "HARD-OVERLAP" for f, _ in found.involving(r))
    ev.apply(Move((r,), (x + 10**9,), (y,), (0,), (0,)))
    assert not any(f[0] == "HARD-OVERLAP" for f, _ in found.involving(r))
    found.check()
