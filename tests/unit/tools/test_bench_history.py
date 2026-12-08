"""The bench history: one JSON line per run, appended, git-ignored, readable again."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from copperlint.tools import bench_history as bh

RUN = {
    "kind": "run",
    "board": "hasp-switchplate",
    "variant": "inside",
    "mode": "scratch",
    "seed": 1,
    "hard_movable": 0,
    "hard_fixed_only": 0,
    "soft": 10.4,
    "wall_s": 12.3,
    "git": "ignored",
}
PROV = {
    "git": "abc1234",
    "dirty": False,
    "platform": "test",
    "python": "3.12",
    "lock": "0" * 16,
    "ruleset": "1.0.0",
}


def test_entry_keeps_the_run_and_the_provenance() -> None:
    e = bh.make_entry(RUN, prov=PROV, note="why")
    assert e["schema"] == bh.HISTORY_SCHEMA and e["git"] == "abc1234" and e["note"] == "why"
    assert e["board"] == "hasp-switchplate" and e["hard_movable"] == 0 and "kind" not in e


def test_entry_needs_the_core_fields() -> None:
    bad = {k: v for k, v in RUN.items() if k != "wall_s"}
    with pytest.raises(ValueError, match="wall_s"):
        bh.make_entry(bad, prov=PROV)


def test_append_only_adds_lines_and_read_returns_them(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "history.jsonl"
    assert bh.read(path) == []
    assert bh.append(path, [bh.make_entry(RUN, prov=PROV)]) == 1
    first = path.read_bytes()
    assert bh.append(path, [bh.make_entry({**RUN, "seed": 2}, prov=PROV)]) == 1
    assert path.read_bytes().startswith(first)  # earlier lines are never rewritten
    assert [e["seed"] for e in bh.read(path)] == [1, 2]
    assert bh.append(path, []) == 0


def test_read_rejects_foreign_lines(tmp_path: Path) -> None:
    path = tmp_path / "h.jsonl"
    path.write_text(json.dumps({"schema": "other@1"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a"):
        bh.read(path)
    path.write_text("not json\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not JSON"):
        bh.read(path)


def test_import_takes_run_lines_only(tmp_path: Path) -> None:
    raw = tmp_path / "raw.jsonl"
    raw.write_text(
        json.dumps({"kind": "human", "board": "x", "hard": 0}) + "\n" + json.dumps(RUN) + "\n",
        encoding="utf-8",
    )
    out = bh.import_runs(raw, prov=PROV)
    assert len(out) == 1 and out[0]["variant"] == "inside"


def test_table_lists_the_last_runs_of_a_board() -> None:
    entries = [bh.make_entry({**RUN, "seed": s}, prov=PROV) for s in range(1, 6)]
    text = bh.table(entries, "hasp-switchplate", last=2)
    assert text.count("hasp-switchplate") == 2 and text.splitlines()[0].startswith("ts")
    assert bh.table(entries, "other").count("\n") == 1


def test_default_path_is_ignored_by_git() -> None:
    done = subprocess.run(
        ["git", "check-ignore", "-q", str(bh.DEFAULT_PATH)], cwd=bh.ROOT, capture_output=True, check=False
    )
    assert done.returncode == 0


def test_script_appends_and_shows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    raw = tmp_path / "raw.jsonl"
    raw.write_text(json.dumps(RUN) + "\n", encoding="utf-8")
    hist = tmp_path / "h.jsonl"
    assert bh.main(["append", str(raw), "--history", str(hist), "--note", "n"]) == 0
    assert bh.main(["show", "--history", str(hist)]) == 0
    out = capsys.readouterr().out
    assert "appended 1 runs" in out and "hasp-switchplate" in out
