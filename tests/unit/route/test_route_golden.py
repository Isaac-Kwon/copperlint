"""The route@0 body of a bounded run on a committed fixture equals a committed golden on every OS.

Regenerate with COPPERLINT_UPDATE_GOLDEN=1 set when running this file; say why in the commit body."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from wire_support import strip_copper

from copperlint.routing import route_file
from copperlint.solver.route import RouteOptions

ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"
GOLDEN = ROOT / "tests" / "golden" / "route" / "i2c-moisture-sensor.json"
# bounded: the test is about equal results on every OS, not completion
OPTIONS = RouteOptions(iterations=2, budget=300_000)


def _summary(body: dict[str, Any], body_hash: str) -> dict[str, Any]:
    return {
        "body_hash": body_hash,
        "counts": body["counts"],
        "fab_hash": body["fab_hash"],
        "input_hash": body["input_hash"],
        "intent_hash": body["intent_hash"],
        "kernel_version": body["kernel_version"],
        "project_hash": body["project_hash"],
        "stats": body["stats"],
    }


def test_body_equals_the_committed_golden(tmp_path: Path) -> None:
    src = tmp_path / "in" / "board.kicad_pcb"
    src.parent.mkdir()
    src.write_bytes(strip_copper(BOARD.read_bytes().decode("utf-8")).encode("utf-8"))
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    # the body names the copy, so both runs write to the same file name
    first = route_file(src, tmp_path / "a" / "out.kicad_pcb", options=OPTIONS, refill=False)
    second = route_file(src, tmp_path / "b" / "out.kicad_pcb", options=OPTIONS, refill=False)
    assert first.result["envelope"]["body_hash"] == second.result["envelope"]["body_hash"]
    assert first.text == second.text
    got = _summary(first.result["body"], first.result["envelope"]["body_hash"])
    text = json.dumps(got, sort_keys=True, indent=2) + "\n"
    if os.environ.get("COPPERLINT_UPDATE_GOLDEN") == "1":
        GOLDEN.write_bytes(text.encode("utf-8"))
    assert GOLDEN.is_file(), "golden missing: regenerate with COPPERLINT_UPDATE_GOLDEN=1"
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == got
