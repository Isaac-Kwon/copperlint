"""Assembly bench smoke test (marker ``bench``): the scratch arm on one committed fixture board."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.arms import ARMS, RunCfg  # noqa: E402
from bench.assembly.boards import Case  # noqa: E402
from bench.assembly.run import bench_lock, run_cases  # noqa: E402

BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"


def test_registry_has_the_three_arms_and_stubs_say_why() -> None:
    assert list(ARMS) == ["scratch", "assembly", "assembly-llm"]
    assert ARMS["scratch"].skip is None
    assert ARMS["assembly"].skip is None
    assert ARMS["assembly-llm"].skip and ARMS["assembly-llm"].llm


@pytest.mark.bench
def test_scratch_arm_smoke(tmp_path: Path) -> None:
    with bench_lock("asm-bench-test", "bench smoke", wait_s=0) as held:
        if not held:
            pytest.skip("bench.lock is held; timings would be invalid")
        rows = run_cases(
            [Case("fixture", BOARD, "fixture")],
            ["scratch", "assembly"],
            RunCfg(tmp_path, time_cap_s=60.0),
            ["small"],
        )
    scratch, assembly = rows
    assert scratch["bucket"] == "small" and scratch["hard_movable"] == 0 and scratch["wall_s"] > 0
    assert scratch["hpwl_mm"] > 0 and scratch["candidates"] > 0 and scratch["time_capped"] is False
    assert assembly["hard_movable"] == 0 and assembly["stopped"] == "done" and assembly["steps"] > 0
