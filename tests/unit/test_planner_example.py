"""The committed planner example is what its replay script produces today."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "planner"


def test_replay_reproduces_the_committed_intent_file(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("planner_example_replay", EXAMPLE / "replay.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["replay", str(tmp_path)]) == 0
    got = (tmp_path / "design_intent.yaml").read_text(encoding="utf-8").replace("\r\n", "\n")
    want = (EXAMPLE / "design_intent.proposed.yaml").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert got == want
