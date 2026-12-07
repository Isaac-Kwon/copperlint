"""Timing of the four HARD rules on a synthetic 300-footprint board (run with ``-m bench -s``)."""

from __future__ import annotations

import random
import time
from typing import Any

import pytest
from hard_boards import MM, Part, build, rect, smd_pad, tht_pad

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import Outline, RuleArea
from copperlint.rules.base import Move, Rule, RuleContext
from copperlint.rules.registry import REGISTRY

pytestmark = pytest.mark.bench

IDS = ("HARD-OVERLAP", "HARD-OUTLINE", "HARD-ANCHOR", "HARD-KEEPOUT")


def _board() -> tuple[Any, Any, Any, dict[str, Any]]:
    rng = random.Random(7)
    parts: list[Part] = []
    for k in range(300):
        col, rowi = k % 20, k // 20
        w, h = rng.choice([(1_600_000, 900_000), (2_200_000, 1_400_000), (3_000_000, 3_000_000)])
        x = 3 * MM + col * 3 * MM + rng.randint(-400_000, 400_000)
        y = 3 * MM + rowi * 3 * MM + rng.randint(-400_000, 400_000)
        pads = (tht_pad("1", 0, 0),) if k % 15 == 0 else (smd_pad("1", -300_000, 0), smd_pad("2", 300_000, 0))
        parts.append(Part(f"R{k}", w, h, x, y, rot=rng.choice([0, 90_000]), pads=pads))
    outline = Outline(rect(2 * MM, 2 * MM, 61 * MM, 46 * MM))
    areas = [
        RuleArea("K1", ("F.Cu",), rect(10 * MM, 10 * MM, 16 * MM, 14 * MM), ("footprints",)),
        RuleArea("K2", ("*.Cu",), rect(30 * MM, 20 * MM, 36 * MM, 26 * MM), ("footprints", "pads")),
        RuleArea("K3", ("B.Cu",), rect(40 * MM, 30 * MM, 50 * MM, 40 * MM), ("pads",)),
    ]
    static, placement, routing = build(parts, outline, areas)
    intent = {
        "anchors": [
            {"id": f"A{k}", "component": f"R{k}", "edge": "N", "at_mm": [3 + k * 3, 3], "status": "approved"}
            for k in range(0, 20, 4)
        ]
    }
    return static, placement, routing, intent


def _rules() -> list[Rule]:
    return [REGISTRY.get(i) for i in IDS]


def test_timings() -> None:
    static, placement, routing, intent = _board()
    rng = random.Random(3)
    print()
    total_full = 0.0
    for rule in _rules():
        ctx = RuleContext(rule.id, 0.0, {})
        rule.violations(static, placement, routing, intent, ctx)  # warm the geometry caches
        best = 1e9
        for _ in range(5):
            t = time.perf_counter()
            vs = rule.violations(static, placement, routing, intent, RuleContext(rule.id, 0.0, {}))
            best = min(best, time.perf_counter() - t)
        total_full += best
        state = rule.prepare(static, placement, routing, intent, ctx)
        moves = []
        for _ in range(400):
            r = rng.randrange(300)
            moves.append(
                Move(
                    (r,),
                    (int(placement.x[r]) + rng.randint(-1_500_000, 1_500_000),),
                    (int(placement.y[r]) + rng.randint(-1_500_000, 1_500_000),),
                    (int(placement.rot[r]),),
                    (int(placement.side[r]),),
                )
            )
        for m in moves:  # warm
            rule.delta_cost(state, m)
        times = []
        for m in moves:
            t = time.perf_counter()
            rule.delta_cost(state, m)
            times.append(time.perf_counter() - t)
        times.sort()
        print(
            f"{rule.id}: violations={len(vs)} full={best * 1e3:.1f} ms  "
            f"delta median={times[len(times) // 2] * 1e6:.0f} us  "
            f"p90={times[int(len(times) * 0.9)] * 1e6:.0f} us"
        )
    print(f"sum of the four full evaluations (warm): {total_full * 1e3:.1f} ms")
    assert total_full < 0.5  # loose bound; the target is well under 0.1 s on a quiet machine
