"""The variants acceptance script: its criteria and report table, from measured numbers."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))  # bench/ is not a package of the install: this file alone must import it

from bench.assembly.variants import evaluate, folder_bytes, table  # noqa: E402

GOOD: dict[str, Any] = {
    "det_identical": True,
    "det_files": 9,
    "dropped": 1,
    "board_unchanged": True,
    "scratch_only": True,
    "distinct": 4,
    "best_key": [0, 0.0, 10.0],
    "base_key": [0, 0.0, 12.0],
    "coarse_all": True,
    "full_count": 2,
    "route_top_k": 2,
    "t_asm": 10.0,
    "t_runs": 15.0,
    "t_build": 100.0,
    "computed": 4,
    "workers": 4,
    "reference": True,
    "timing_valid": True,
}


def status(d: dict[str, Any]) -> dict[str, str]:
    return {r["ac"]: r["status"] for r in evaluate(d)}


def test_all_pass() -> None:
    assert status(GOOD) == {"AC3": "pass", "AC4": "pass", "AC6": "pass", "AC7": "pass"}


def test_each_criterion_can_fail() -> None:
    assert status({**GOOD, "det_identical": False})["AC3"] == "fail"
    assert status({**GOOD, "board_unchanged": False})["AC4"] == "fail"
    assert status({**GOOD, "distinct": 1})["AC6"] == "fail"
    assert status({**GOOD, "reference": False})["AC6"] == "fail"
    assert status({**GOOD, "full_count": 1})["AC6"] == "fail"
    assert status({**GOOD, "t_runs": 25.0})["AC7"] == "fail"
    assert status({**GOOD, "t_build": 181.0})["AC7"] == "fail"


def test_a_variant_worse_than_the_default_run_is_reported_not_failed() -> None:
    # the reference row carries the board as it is: the set always holds the default run to compare with
    rows = {r["ac"]: r for r in evaluate({**GOOD, "best_key": [1, 0.0, 0.0]})}
    assert rows["AC6"]["status"] == "pass" and "False (reported only)" in rows["AC6"]["detail"]


def test_one_build_leaves_ac3_unjudged() -> None:
    assert status({**GOOD, "det_identical": None})["AC3"] == "n/a"


def test_a_refusal_is_one_line() -> None:
    doc = {"board": "b.kicad_pcb", "n": 4, "seed": 0, "plan": "proposed", "t_asm": 0.3,
           "refused": {"code": "copper_held", "message": "22 parts stay", "seconds": 0.001}}  # fmt: skip
    assert table(doc) == (
        "board b.kicad_pcb  n 4  seed 0  plan proposed\n"
        "refused: copper_held: 22 parts stay (check 0.001 s after one assemble 0.3 s)\n"
    )


def test_timing_without_lock_is_not_judged() -> None:
    assert status({**GOOD, "timing_valid": False, "t_runs": 99.0})["AC7"] == "n/a"


def test_table_lists_variants_and_criteria() -> None:
    doc = {
        "board": "b.kicad_pcb",
        "n": 2,
        "seed": 0,
        "plan": "proposed",
        "base_key": [0, 0.0, 12.0],
        "variants": [
            {"rank": 1, "id": "va-1", "strategy": "seed", "hard": 0, "hard_mag": 0.0, "soft": 10.0,
             "moved": 3, "coarse_open": 1, "route": {"completion": 0.9, "vias": 2, "open": 1}},
            {"rank": 2, "id": "va-2", "strategy": "rotations", "hard": 0, "hard_mag": 0.0, "soft": 11.0,
             "moved": 2, "coarse_open": 2, "route": None},
        ],
        "acceptance": evaluate(GOOD),
    }  # fmt: skip
    text = table(doc)
    assert text.endswith("\n")
    assert "va-1" in text and "0.9/2/1" in text and "AC6" in text


def test_folder_bytes_reads_json_only(tmp_path: Any) -> None:
    (tmp_path / "index.json").write_bytes(b"{}")
    (tmp_path / "board.kicad_pcb").write_bytes(b"x")
    assert folder_bytes(tmp_path) == {"index.json": b"{}"}
