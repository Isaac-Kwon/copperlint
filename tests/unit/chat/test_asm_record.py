"""``asm_eval record`` on a committed test board: recorded steps replay, every option is scored, the same seed
gives the same bytes and the board file is not written."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from assembly_support import FIXTURES, stripped_text

from copperlint import asm_record
from copperlint.chat import asm_eval as ev

SCHEMAS = Path(__file__).resolve().parents[3] / "schemas"
WORK: dict[str, Any] = {
    "op": "params",
    "params": {
        "split": {"stage_budget": 3000},
        "place": {"k": 3, "sites_max": 60, "settle_budget": 800},
        "work": {"fill_budget": 4000, "refine_budget": 4000, "part_budget": 0},
    },
}


def _board(tmp_path: Path) -> Path:
    out = tmp_path / FIXTURES["i2c-moisture-sensor"].name
    src = FIXTURES["i2c-moisture-sensor"].read_text(encoding="utf-8")
    out.write_text(stripped_text(src), encoding="utf-8", newline="")
    return out


def _record(board: Path) -> str:
    buf = io.StringIO()
    asm_record.record(board, buf, seed=7, max_steps=4, horizon=1, ops=[WORK])
    return buf.getvalue()


def test_record_scores_every_option_replays_and_repeats(tmp_path: Path) -> None:
    board = _board(tmp_path)
    before = board.read_bytes()
    text = _record(board)
    assert board.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == [board.name]
    assert _record(board) == text

    schema = json.loads((SCHEMAS / "assembly-steps.schema.json").read_text(encoding="utf-8"))
    for line in text.splitlines():
        jsonschema.validate(json.loads(line), schema)
    log = tmp_path / "steps.jsonl"
    log.write_text(text, encoding="utf-8", newline="\n")
    header, steps, _ = ev.load_steps(log)
    assert header["source"] == "record" and steps
    for step in steps:
        labels = step["labels"]
        assert [x["i"] for x in labels["options"]] == [m["i"] for m in step["menu"]]
        assert all(("error" in x) != ("soft_cost" in x) for x in labels["options"])
        assert "soft_cost" in labels["options"][step["default"]]
        assert labels["best"] is not None and "error" not in labels["options"][labels["best"]]
    res = ev.replay(steps, ev.MockChat())
    assert res["metrics"]["steps"] == len(steps) and res["metrics"]["blocked_skipped"] == 0


def test_best_prefers_finished_then_score_then_default() -> None:
    def option(i: int, hard: int, soft: float, stopped: str = "done") -> dict[str, Any]:
        return {"i": i, "hard": hard, "hard_magnitude": 0, "soft_cost": soft, "stopped": stopped}

    pick = asm_record._best  # pyright: ignore[reportPrivateUsage]
    assert pick([option(0, 1, 0.0), option(1, 0, 9.0)], 0) == 1
    assert pick([option(0, 0, 2.0), option(1, 0, 2.0)], 1) == 1
    assert pick([option(0, 0, 0.0, "needs_person"), option(1, 3, 5.0)], 0) == 1
    assert pick([{"i": 0, "error": "invalid_answer"}], 0) is None


def test_record_usage_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    board = _board(tmp_path)
    before = board.read_bytes()
    assert ev.main(["record", str(board)]) == 2  # no --out
    assert ev.main(["record", str(board), "--out", str(board)]) == 2
    assert ev.main(["record", str(tmp_path / "none.kicad_pcb"), "--out", str(tmp_path / "s.jsonl")]) == 2
    assert board.read_bytes() == before and not (tmp_path / "s.jsonl").exists()
    assert "asm_eval:" in capsys.readouterr().err
