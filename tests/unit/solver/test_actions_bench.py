"""Action timing on a synthetic 300-footprint board (run with ``-m bench -s``)."""

from __future__ import annotations

import time

import pytest
from hard_boards import MM, Part, build

from copperlint.core.model import Routing
from copperlint.pipeline import default_ruleset, load_fab, load_intent
from copperlint.solver.actions import resolve_actions
from copperlint.solver.evaluate import Evaluator

pytestmark = pytest.mark.bench


def _board() -> Evaluator:
    parts = [
        Part(f"R{i}", w=2 * MM, h=MM, x=(i % 20) * 4 * MM - 40 * MM, y=(i // 20) * 4 * MM - 30 * MM)
        for i in range(300)
    ]
    static, pl, _routing = build(parts)
    return Evaluator(static, pl, Routing(), load_intent(None), load_fab(None), default_ruleset(), {})


def test_place_adjacent_and_preview_timing() -> None:
    ev = _board()
    t = time.perf_counter()
    res = resolve_actions(
        ev.fork(), [{"tool": "place_adjacent", "args": {"ref": "R0", "target_ref": "R150"}}]
    )
    adjacent = time.perf_counter() - t
    assert res.ok
    actions = [{"tool": "nudge", "args": {"ref": f"R{i}", "dx_mm": 0.5, "dy_mm": 0.0}} for i in range(5)]
    t = time.perf_counter()
    res = resolve_actions(ev.fork(), actions)
    preview = time.perf_counter() - t
    assert res.ok
    print(f"place_adjacent {adjacent:.3f} s, preview of 5 actions {preview:.3f} s")
    assert adjacent <= 1.0
    assert preview <= 0.5
