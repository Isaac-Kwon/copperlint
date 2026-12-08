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


def test_quality_scores_a_fixture_board_on_given_clusters() -> None:
    from bench.assembly.arms import plan_clusters, quality
    from bench.assembly.run import QUALITY_COLS, markdown, quality_cells

    clusters = plan_clusters(BOARD)
    assert any(c["members"] for c in clusters)
    assert all(len(c["members"]) == len(c["member_ids"]) for c in clusters)
    q = quality(BOARD, clusters)
    assert q["soft_total"] > 0 and q["soft_by_rule"]
    assert abs(sum(q["soft_by_rule"].values()) - q["soft_total"]) < 0.01
    assert q["clusters"] == sum(1 for c in clusters if c["members"]) and q["cluster_area_total_mm2"] > 0
    assert q["decap_pad_mm"]["n"] > 0 and 0 < q["decap_pad_mm"]["max"] < 200
    assert q == quality(BOARD, clusters)  # deterministic
    assert len(quality_cells(q)) == len(QUALITY_COLS)
    row = {"bucket": "small", "board": "b", "arm": "scratch", "parts": 1, "movable": 1, "hard_movable": 0,
           "hard_mm": 0, "soft": 1, "hpwl_mm": 1, "wall_s": 1, "candidates": 1, "time_capped": False,
           "quality": q}  # fmt: skip
    head, sep, line = markdown([row]).splitlines()
    assert head.count("|") == sep.count("|") == line.count("|")


def test_proposal_rows_list_their_members() -> None:
    from bench.assembly.memory import MemoryBackend
    from copperlint.assembling import Assembler

    be = MemoryBackend.load(BOARD, "jlcpcb_2l_standard")
    _, rows, _ = Assembler(be).proposal()
    assert rows
    for r in rows:
        assert len(r["members"]) == len(r["member_ids"]) == r["own"]
        assert all(
            be.static.footprints[be.static.index[i]].ref == ref
            for i, ref in zip(r["member_ids"], r["members"], strict=True)
        )
