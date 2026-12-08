"""With per-instance limits in force, full evaluation equals the start value plus the sum of deltas.

Seeded random moves (200 per rule), checked against the reference evaluation after every move.
"""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit" / "rules" / "prox_crit"))

import hard_boards  # noqa: E402
import prox_support as ps  # noqa: E402
from test_prox_crit import basic  # noqa: E402  # pyright: ignore[reportMissingImports]

import copperlint.rules.builtin  # noqa: E402,F401
from copperlint.core.model import Placement, Routing  # noqa: E402
from copperlint.rules.base import Move  # noqa: E402
from copperlint.rules.builtin.hard_overlap import HardOverlap  # noqa: E402
from copperlint.rules.builtin.prox_crit import ProxCrit  # noqa: E402
from copperlint.rules.builtin.prox_decap import ProxDecap  # noqa: E402

MM = 1_000_000
MOVES = 200
PROV = {"by": "human"}


def lim(rule: str, param: str, value: Any, on: dict[str, Any], id_: str) -> dict[str, Any]:
    return {
        "id": id_, "rule": rule, "param": param, "value": value, "on": on,
        "provenance": PROV, "status": "approved",
    }  # fmt: skip


def repose(p: Placement, move: Move) -> Placement:
    x, y, r, s = (np.array(a, copy=True) for a in (p.x, p.y, p.rot, p.side))
    for i, row in enumerate(move.rows):
        x[row], y[row], r[row], s[row] = move.x[i], move.y[i], move.rot[i], move.side[i]
    return Placement(x, y, r, s, p.locked, p.outline)  # pyright: ignore[reportArgumentType]


def random_move(rng: random.Random, n: int, span: int, sides: bool) -> Move:
    row = rng.randrange(n)
    return Move(
        (row,),
        (rng.randrange(-span, span) * 100_000,),
        (rng.randrange(-span, span) * 100_000,),
        (rng.choice([0, 90_000, 180_000, 270_000]),),
        (rng.randrange(2) if sides else 0,),
    )


def test_prox_decap_with_instance_limits() -> None:
    ic = ps.part(1, "U1", [ps.pad("1", "+3V3", (0, 0)), ps.pad("2", "+3V3", (3 * MM, 0)), ps.pad("3", "SIG")])
    caps = [ps.part(2 + i, f"C{i + 1}", [ps.pad("1", "+3V3"), ps.pad("2", "GND")]) for i in range(3)]
    parts = [(ic, (0, 0, 0, 0))] + [(c, ((1 + 2 * i) * MM, 2 * MM, 0, 0)) for i, c in enumerate(caps)]
    b = ps.build(parts)
    f = ps.facts(decaps=[ps.decap(b, c.ref, "+3V3", [("U1", "1"), ("U1", "2")]) for c in caps])
    intent = {
        "limits": [
            lim("PROX-DECAP", "max_distance_mm", 1.0, {"part": "C1"}, "A"),
            lim("PROX-DECAP", "max_distance_mm", 6.0, {"pin": "U1.2"}, "B"),
            lim("PROX-DECAP", "max_distance_through_mm", 1.5, {"net": "+3V3"}, "C"),
        ]
    }
    rule = ProxDecap()
    c = ps.ctx(rule, f, tuned=True)
    state = rule.prepare(b.static, b.placement, b.routing, intent, c)
    placement = b.placement
    full = lambda pl: (  # noqa: E731
        9
        * math.fsum(
            v.cost or 0 for v in rule.violations(b.static, pl, b.routing, intent, ps.ctx(rule, f, tuned=True))
        )
    )
    start, total, rng = full(placement), 0.0, random.Random(7)
    for _ in range(MOVES):
        mv = random_move(rng, len(b.static.footprints), 10, True)
        total += rule.delta_cost(state, mv).soft
        state = rule.apply(state, mv)
        placement = repose(placement, mv)
        assert full(placement) - start == pytest.approx(total, abs=1e-9)


def test_prox_crit_with_instance_limits() -> None:
    b, f = basic(5 * MM, caps=((2 * MM, 0, 0), (-2 * MM, 1 * MM, 0)))
    intent = {
        "limits": [
            lim("PROX-CRIT", "max_distance_mm", 3.0, {"part": "Y1"}, "A"),
            lim("PROX-CRIT", "load_cap_max_distance_mm", 1.2, {"part": "C1"}, "B"),
        ]
    }
    rule = ProxCrit()
    state = rule.prepare(b.static, b.placement, b.routing, intent, ps.ctx(rule, f))
    full = lambda pl: (  # noqa: E731
        9 * math.fsum(v.cost or 0 for v in rule.violations(b.static, pl, b.routing, intent, ps.ctx(rule, f)))
    )
    placement = b.placement
    start, total, rng = full(placement), 0.0, random.Random(11)
    for _ in range(MOVES):
        mv = random_move(rng, len(b.static.footprints), 12, True)
        total += rule.delta_cost(state, mv).soft
        state = rule.apply(state, mv)
        placement = repose(placement, mv)
        assert full(placement) - start == pytest.approx(total, abs=1e-9)


def test_hard_overlap_with_instance_limits() -> None:
    parts = [
        hard_boards.Part(r, 2 * MM, 2 * MM, x * MM, y * MM)
        for r, x, y in (("A", 0, 0), ("B", 2, 0), ("C", 0, 2), ("D", 3, 3))
    ]
    static, placement, routing = hard_boards.build(parts)
    intent = {
        "limits": [
            lim("HARD-OVERLAP", "exempt", True, {"pair": ["A", "B"]}, "A"),
            lim("HARD-OVERLAP", "min_penetration_mm", 0.4, {"part": "C"}, "B"),
        ]
    }
    rule = HardOverlap()

    def full(pl: Placement) -> tuple[int, int]:
        vs = rule.violations(static, pl, Routing(), intent, ps_ctx())
        return len(vs), sum(v.magnitude or 0 for v in vs)

    def ps_ctx() -> Any:
        from copperlint.rules.base import RuleContext

        return RuleContext(rule.id, 0.0, {}, params={"min_penetration_mm": 0.0})

    state = rule.prepare(static, placement, Routing(), intent, ps_ctx())
    (c0, m0), cnt, mag, rng = full(placement), 0, 0, random.Random(3)
    for _ in range(MOVES):
        mv = random_move(rng, len(static.footprints), 40, False)
        d = rule.delta_cost(state, mv)
        cnt, mag = cnt + d.hard_count, mag + d.hard_magnitude
        state = rule.apply(state, mv)
        placement = repose(placement, mv)
        assert full(placement) == (c0 + cnt, m0 + mag)
