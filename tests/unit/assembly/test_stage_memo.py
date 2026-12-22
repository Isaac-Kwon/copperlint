"""The stage memo and the strategy hooks: a memoised stage result is the one a recompute gives, and a hook
only changes what the run tries."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from assembly_support import FAST_PARAMS, FIXTURES, stripped_text  # noqa: E402

from bench.assembly.memory import MemoryBackend  # noqa: E402
from copperlint.assembling import Assembler, StrategyHooks  # noqa: E402
from copperlint.intent.assembly import model  # noqa: E402
from copperlint.solver.assemble.stage import StageMemo, StageResult  # noqa: E402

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


def _result(*, time_capped: bool = False, deterministic: bool = True) -> StageResult:
    return StageResult(
        poses={},
        frame=(0, 0, 0),
        local_key=cast(Any, ()),
        local_by_rule={},
        slot_box=None,
        body_box=(0, 0, 0, 0),
        fixed_rows=(),
        time_capped=time_capped,
        deterministic=deterministic,
    )


def test_the_memo_keeps_no_time_capped_result() -> None:
    memo = StageMemo(limit=2)
    assert memo.get("k") is None and memo.misses == 1
    memo.put("k", _result(time_capped=True))
    assert len(memo) == 0 and memo.get("k") is None
    memo.put("n", _result(deterministic=False))
    assert len(memo) == 0
    memo.put("ok", _result())
    assert len(memo) == 1 and memo.get("ok") is not None


def test_a_floor_order_hook_goes_first(tmp_path: Path) -> None:
    be, asm = _asm(
        tmp_path, "h", hooks=StrategyHooks(floor_order=lambda plan, snap, out: {"two": (0, 0), "one": (1, 0)})
    )
    _run(asm, 2)
    doc = be.read_plan()
    assert doc is not None
    assert {c["id"]: c["status"] for c in doc["clusters"]}["two"] != "todo"


def test_rotations_hook_sets_the_quarter_order(tmp_path: Path) -> None:
    c = cast(Any, None)
    _, plain = _asm(tmp_path, "r0")
    assert plain._quarters(c) == (0, 1, 2, 3)
    _, asm = _asm(tmp_path, "r1", hooks=StrategyHooks(rotations=lambda cl: (2, 0)))
    assert asm._quarters(c) == (2, 0)
    for bad in ((), (1, 1), (0, 5), (4,)):
        _, a = _asm(tmp_path, f"r{len(bad)}{sum(bad)}", hooks=StrategyHooks(rotations=lambda cl, b=bad: b))
        assert a._quarters(c) == (0, 1, 2, 3)


def test_nearest_site_and_region_hooks_are_asked(tmp_path: Path) -> None:
    modes: list[str] = []
    asked: list[str] = []

    def nearest(mode: str) -> bool:
        modes.append(mode)
        return True

    def region(cl: Any) -> None:
        asked.append(cl.id)

    _, asm = _asm(tmp_path, "h2", hooks=StrategyHooks(nearest_site=nearest, region=region))
    _run(asm, 8)
    assert modes and all(isinstance(m, str) for m in modes)
    assert {"one", "two"} <= set(asked)
