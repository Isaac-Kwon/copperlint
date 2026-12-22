"""The process path of a variants set: the same runs for 1 and 2 workers, a cancel that is already set, and a
board input that cannot be sent to a worker process. Slow (worker processes start, a plan is assembled)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from copperlint.daemon import variants as dv  # noqa: E402
from copperlint.solver.variants.plan import Request, plan_runs  # noqa: E402

from .test_stage_memo import _asm  # noqa: E402

pytestmark = pytest.mark.slow


def _start(tmp_path: Path) -> tuple[Any, list[Any], dict[str, Any]]:
    be, asm = _asm(tmp_path, "proc")
    assert asm.auto(200)["stopped"] == "done"
    start = dv.prepare_scope(be.snapshot(), be.read_plan(), "board")
    return start, plan_runs("board", True, Request(n=2)), {"state_hash": "x"}


def _key(results: list[Any]) -> list[tuple[str, str, Any]]:
    return [(r.vid, r.status, r.moves_hash()) for r in results]


def test_one_and_two_workers_give_the_same_set(tmp_path: Path) -> None:
    start, runs, base = _start(tmp_path)
    notes: list[str] = []
    one, _ = dv.compute_runs(start, runs, base, 2, 1, lambda: False, notes)
    two, _ = dv.compute_runs(start, runs, base, 2, 2, lambda: False, notes)
    assert notes == [] and _key(one) == _key(two)
    assert not dv._POOLS  # the pool is gone


def test_a_cancel_that_is_already_set_returns_nothing_from_the_process_path(tmp_path: Path) -> None:
    start, runs, base = _start(tmp_path)
    out, computed = dv.compute_runs(start, runs, base, 2, 2, lambda: True)
    assert out == [] and computed == 0 and not dv._POOLS


def test_an_unpicklable_input_runs_in_this_thread_and_says_so(tmp_path: Path) -> None:
    start, runs, base = _start(tmp_path)
    notes: list[str] = []
    out, _ = dv.compute_runs(start, runs, {**base, "bad": lambda: 1}, 2, 2, lambda: False, notes)  # type: ignore[dict-item]
    assert out and len(notes) == 1 and not dv._POOLS
