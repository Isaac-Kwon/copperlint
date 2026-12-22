"""Shared by the golden test and ``scripts/regen_goldens.py``: lint the committed boards and cut the
report body into one slice per (board, rule)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from copperlint.io.component_loader import ComponentKnowledge
from copperlint.pipeline import lint_board

ROOT = Path(__file__).resolve().parents[1]
BOARD_DIR = ROOT / "fixtures" / "boards"
GOLDEN_DIR = ROOT / "tests" / "golden"
FIXED_TIME = "2026-01-01T00:00:00Z"


def committed_boards() -> dict[str, Path]:
    """Board name (directory name) to its ``.kicad_pcb`` file."""
    out: dict[str, Path] = {}
    for d in sorted(p for p in BOARD_DIR.iterdir() if p.is_dir()):
        files = sorted(d.glob("*.kicad_pcb"))
        if files:
            out[d.name] = files[0]
    return out


def lint_body_of(board: Path) -> dict[str, Any]:
    # Heights come from the locally installed 3D library; goldens must not depend on it.
    knowledge = ComponentKnowledge(read_heights=False)
    return lint_board(board, generated_at=FIXED_TIME, knowledge=knowledge).report["body"]


def rule_slice(body: dict[str, Any], rule_id: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "rule": rule_id,
        "ruleset_entry": body["ruleset"]["rules"][rule_id],
        "by_rule": body["summary"]["by_rule"].get(rule_id),
        "violations": [v for v in body["violations"] if v["rule"] == rule_id],
    }
    listed = [n for n in body.get("needs_sim", []) if n["rule"] == rule_id]
    if listed:  # only when non-empty, so the slices of every other rule keep their bytes
        out["needs_sim"] = listed
    return out


def slice_bytes(slice_: dict[str, Any]) -> bytes:
    text = json.dumps(slice_, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
    return (text + "\n").encode("utf-8")


def all_slices(body: dict[str, Any]) -> dict[str, bytes]:
    """Rule id to golden bytes, for the rules the report lists (registered rules, ran or not)."""
    return {rid: slice_bytes(rule_slice(body, rid)) for rid in sorted(body["ruleset"]["rules"])}
