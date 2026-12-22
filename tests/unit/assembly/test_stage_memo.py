"""The stage memo and the strategy hooks: a memoised stage result is the one a recompute gives, and a hook
only changes what the run tries."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from assembly_support import FAST_PARAMS, FIXTURES, stripped_text  # noqa: E402

from bench.assembly.memory import MemoryBackend  # noqa: E402
from copperlint.assembling import Assembler, StrategyHooks  # noqa: E402
from copperlint.intent.assembly import model  # noqa: E402
from copperlint.solver.assemble.stage import StageMemo  # noqa: E402

ACTOR = "human:ui"


def _asm(tmp_path: Path, name: str, **kw: object) -> tuple[MemoryBackend, Assembler]:
    src = FIXTURES["i2c-moisture-sensor"]
    board = tmp_path / name / src.name
    board.parent.mkdir()
    board.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = MemoryBackend.load(board)
    be.actor = ACTOR
    asm = Assembler(be, **kw)  # type: ignore[arg-type]
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    doc = be.read_plan()
    assert doc is not None
    key = {fp.ref: fp.key for fp in be.static.footprints}
    doc["clusters"] = [
        {"id": "one", "kind": "digital", "members": [{"id": key[r], "ref": r} for r in ("C1", "C2")],
         "seed": {"id": key["C1"], "ref": "C1"}, "order": 0},
        {"id": "two", "kind": "digital", "members": [{"id": key[r], "ref": r} for r in ("C3", "C4")],
         "seed": {"id": key["C3"], "ref": "C3"}, "order": 1},
    ]  # fmt: skip
    doc["progress"] = {}
    be.write_plan(model.normalize(doc, be.static))
    return be, asm


def _poses(be: MemoryBackend) -> list[tuple[int, int, int]]:
    pl = be.placement
    return [(int(pl.x[i]), int(pl.y[i]), int(pl.rot[i])) for i in range(len(be.static.footprints))]


def _run(asm: Assembler, steps: int = 6) -> None:
    for _ in range(steps):
        card = asm.card()
        if card["status"] != "ready":
            return
        floor = card["phase"] == "floor"
        asm.answer(
            card["step_id"], "choose" if floor else "accept", index=0 if floor else None, source="person"
        )


def test_the_memo_gives_what_a_recompute_gives(tmp_path: Path) -> None:
    memo = StageMemo()
    be_a, asm_a = _asm(tmp_path, "a", stage_memo=memo)
    _run(asm_a)
    assert len(memo) > 0
    be_b, asm_b = _asm(tmp_path, "b", stage_memo=memo)  # the same board: its stages are the stored ones
    _run(asm_b)
    assert memo.hits > 0
    be_c, asm_c = _asm(tmp_path, "c")  # no memo
    _run(asm_c)
    assert _poses(be_a) == _poses(be_b) == _poses(be_c)


def test_the_memo_keeps_no_time_capped_result() -> None:
    memo = StageMemo(limit=2)
    assert memo.get("k") is None and memo.misses == 1
    assert len(memo) == 0


def test_a_floor_order_hook_goes_first(tmp_path: Path) -> None:
    be, asm = _asm(
        tmp_path, "h", hooks=StrategyHooks(floor_order=lambda plan, snap, out: {"two": (0, 0), "one": (1, 0)})
    )
    _run(asm, 2)
    doc = be.read_plan()
    assert doc is not None
    assert {c["id"]: c["status"] for c in doc["clusters"]}["two"] != "todo"
