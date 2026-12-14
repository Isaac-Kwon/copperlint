"""A rejected entry is inert: for every rejectable kind, the lint with it equals the lint without it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from copperlint.intent.entries import REJECTABLE_KINDS, RULES_KIND
from copperlint.io.kicad_file.reader import ReadResult, load_board
from copperlint.pipeline import lint_model

BOARD = (
    Path(__file__).resolve().parents[3]
    / "fixtures"
    / "boards"
    / "hasp-switchplate"
    / "HASwitchPlate.kicad_pcb"
)


@pytest.fixture(scope="module")
def read() -> ReadResult:
    return load_board(BOARD)


def body(read: ReadResult, intent: dict[str, Any]) -> str:
    report = lint_model(
        read.static, read.placement, read.routing, intent_doc=intent, generated_at="2026-01-01T00:00:00Z"
    )
    return json.dumps(report["body"], sort_keys=True)


def synthetic(read: ReadResult, kind: str) -> Any:
    """An entry that would change something if a consumer took it."""
    a, b = (fp.ref for fp in read.static.footprints[:2])
    e: dict[str, Any] = {
        "id": "X1",
        "provenance": {"by": "ai"},
        "status": "rejected",
        "reject": {"by": "Jane Doe", "at": "2026-12-14T10:00:00Z", "reason": "wrong"},
        "components": [a, b],
        "component": a,
    }
    if kind == RULES_KIND:
        return {"HARD-OVERLAP": {**e, "params": {"exempt": True}}}
    if kind == "limits":
        e |= {"rule": "HARD-OVERLAP", "param": "exempt", "value": True, "on": {"pair": [a, b]}}
    return [e]


@pytest.mark.parametrize("kind", REJECTABLE_KINDS)
def test_rejected_equals_removed(read: ReadResult, kind: str) -> None:
    removed: dict[str, Any] = {"schema": "copperlint/intent@0", "attestations": []}
    assert body(read, {**removed, kind: synthetic(read, kind)}) == body(read, removed)
