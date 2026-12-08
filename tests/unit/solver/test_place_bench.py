"""Placer benchmarks on synthetic boards (marker ``bench``; serialise runs, see the agent workflow).

Each run appends one JSON line to ``bench/results/local/solver.jsonl`` (git-ignored): size, seed, wall time,
candidates, the keys, and the platform. Nothing is asserted about time; HARD must reach 0 from off-board.
"""

from __future__ import annotations

import json
import platform
import time
from pathlib import Path

import pytest
from place_boards import synth
from placer_helpers import FAB, RULESET

from copperlint.solver.place import PlaceConfig, place

OUT = Path(__file__).resolve().parents[3] / "bench" / "results" / "local" / "solver.jsonl"


def record(n: int, seed: int, wall: float, res: object, stage_wall: dict[str, float]) -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    r = res  # PlaceResult
    line = {
        "n": n,
        "seed": seed,
        "wall_s": round(wall, 2),
        "stage_wall_s": {k: round(v, 2) for k, v in stage_wall.items()},
        "candidates": r.recorder.total_candidates,  # type: ignore[attr-defined]
        "key_before": r.key_before,  # type: ignore[attr-defined]
        "key_after": r.key_after,  # type: ignore[attr-defined]
        "ruleset": RULESET.version,
        "platform": platform.platform(),
    }
    with OUT.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


@pytest.mark.bench
@pytest.mark.parametrize(("n", "seeds", "budget"), [(50, (1, 2, 3), 2_000_000), (300, (1,), 60_000)])
def test_scratch_from_off_board_reaches_hard_zero(n: int, seeds: tuple[int, ...], budget: int) -> None:
    for seed in seeds:
        static, pl, rt, facts = synth(n, seed, off_board=True)
        t0 = time.monotonic()
        res = place(
            static,
            pl,
            rt,
            {},
            FAB,
            RULESET,
            facts,
            PlaceConfig(mode="scratch", seed=seed, max_candidates=budget),
            clock=time.monotonic,
        )
        record(n, seed, time.monotonic() - t0, res, {s.name: s.wall_s for s in res.stages})
        assert res.key_after[:2] == (0, 0), (n, seed, res.key_after)
