"""The HARD gate counts (a step commits when the board's HARD count does not rise), so a committed step may
add HARD findings while it clears more: its card names them, its log entry and the summary count them."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

from assembly_support import FIXTURES, stripped_text

from copperlint.assembling import Assembler

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.memory import MemoryBackend  # noqa: E402

WORK: dict[str, Any] = {
    "op": "params",
    "params": {
        "split": {"stage_budget": 3000},
        "place": {"k": 3, "sites_max": 60, "settle_budget": 800},
        "work": {"fill_budget": 4000, "refine_budget": 4000, "part_budget": 0},
    },
}
REF = re.compile(r"HARD-[A-Z0-9-]+ \S+( x\d+)?")


def _walk(tmp_path: Path, name: str) -> tuple[Assembler, MemoryBackend, list[dict[str, Any]]]:
    """A run on the stripped board, one step at a time, keeping the card of each step."""
    board = tmp_path / FIXTURES[name].name
    text = stripped_text(FIXTURES[name].read_text(encoding="utf-8"))
    board.write_text(text, encoding="utf-8", newline="")
    be = MemoryBackend.load(board)
    # a frozen clock: the wall-clock safety stop never fires, so the walk depends on the board and seed only
    asm = Assembler(be, clock=lambda: 0.0)
    asm.propose(start="proposal", replace=False, ops=[WORK], expected=None, dry_run=False)
    cards: list[dict[str, Any]] = []
    for _ in range(300):
        card = asm.card()
        if card["status"] != "ready":
            break
        cards.append(card)
        if asm.auto(1)["stopped"] not in ("max_steps", "done"):
            break
    return asm, be, cards


def test_a_floor_candidate_that_adds_hard_findings_names_them(tmp_path: Path) -> None:
    _, _, cards = _walk(tmp_path, "hasp-switchplate")
    rows = [r for c in cards for r in c.get("candidates", []) if r.get("new_hard_refs")]
    assert rows and all(r["new_hard"] > 0 and all(REF.fullmatch(x) for x in r["new_hard_refs"]) for r in rows)


def test_a_committed_step_that_adds_hard_findings_names_and_counts_them(tmp_path: Path) -> None:
    # one stage of the stripped n0183to2k adds a HARD finding while it clears more
    asm, be, cards = _walk(tmp_path, "n0183to2k")
    named = [c for c in cards if c.get("new_hard_refs")]
    assert named
    for c in named:
        assert all(REF.fullmatch(r) for r in c["new_hard_refs"]) and len(c["new_hard_refs"]) <= 6
        assert "new HARD" in c["note"]
    log = (be.read_plan() or {})["progress"]["log"]
    added = [e for e in log if e.get("new_hard")]
    assert added and all(e["result"] == "committed" and e["new_hard"] > 0 for e in added)
    assert {e["step_id"] for e in added} <= {c["step_id"] for c in named}
    summary = asm.summary()
    assert summary["new_hard"] == {
        "steps": len(added),
        "findings": sum(e["new_hard"] for e in added),
        "last": [e["step_id"] for e in added][-5:],
    }
