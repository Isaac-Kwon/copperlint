"""The process path of a variants set: the same runs for 1 and 2 workers, a cancel that is already set, a
board input that cannot be sent to a worker process, and one a worker cannot read. Only the first needs a
board."""

from __future__ import annotations

import multiprocessing
import sys
import types
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from copperlint.daemon import variants as dv  # noqa: E402
from copperlint.solver.variants.plan import Request, plan_runs  # noqa: E402

from .test_stage_memo import _asm  # noqa: E402

BASE: dict[str, Any] = {"state_hash": "x"}


def _runs() -> list[Any]:
    return plan_runs("board", True, Request(n=2))


def _key(results: list[Any]) -> list[tuple[str, str, Any]]:
    return [(r.vid, r.status, r.moves_hash()) for r in results]


def _fake_run(cancel: list[bool]) -> Any:
    def run_one(*_a: Any, **_k: Any) -> Any:
        cancel[0] = True
        return types.SimpleNamespace(vid="v", status="ready", moves_hash=lambda: "h")

    return run_one


def _unreadable() -> dict[str, Any]:
    """Unpickles in the parent, raises in a worker process."""
    if multiprocessing.parent_process() is not None:
        raise RuntimeError("a worker cannot read this")
    return dict(BASE)


class _Unreadable(dict):  # type: ignore[type-arg]
    def __reduce__(self) -> tuple[Any, ...]:
        return (_unreadable, ())


def test_one_and_two_workers_give_the_same_set(tmp_path: Path) -> None:
    be, asm = _asm(tmp_path, "proc")
    assert asm.auto(200)["stopped"] == "done"
    start = dv.prepare_scope(be.snapshot(), be.read_plan(), "board")
    notes: list[str] = []
    one, _ = dv.compute_runs(start, _runs(), BASE, 2, 1, lambda: False, notes)
    two, _ = dv.compute_runs(start, _runs(), BASE, 2, 2, lambda: False, notes)
    assert notes == [] and _key(one) == _key(two)
    assert not dv._POOLS  # the pool is gone


def test_a_cancel_that_is_already_set_returns_nothing_from_the_process_path() -> None:
    out, computed = dv.compute_runs(None, _runs(), BASE, 2, 2, lambda: True)  # type: ignore[arg-type]
    assert out == [] and computed == 0 and not dv._POOLS


def test_an_unpicklable_input_runs_in_this_thread_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dv, "run_one", _fake_run([False]))
    notes: list[str] = []
    out, _ = dv.compute_runs(None, _runs(), {**BASE, "bad": lambda: 1}, 2, 2, lambda: False, notes)  # type: ignore[arg-type, dict-item]
    assert out and len(notes) == 1 and not dv._POOLS


@pytest.mark.parametrize("cancel_during_rerun", [False, True])
def test_an_input_a_worker_cannot_read_reruns_in_this_thread(
    monkeypatch: pytest.MonkeyPatch, cancel_during_rerun: bool
) -> None:
    flag = [False]
    fake = _fake_run(flag)
    monkeypatch.setattr(dv, "run_one", fake if cancel_during_rerun else lambda *a, **k: fake(*a, **k))
    notes: list[str] = []
    cancelled = (lambda: flag[0]) if cancel_during_rerun else (lambda: False)
    out, computed = dv.compute_runs(None, _runs(), _Unreadable(BASE), 2, 2, cancelled, notes)  # type: ignore[arg-type]
    assert len(notes) == 1 and "worker" in notes[0] and not dv._POOLS  # the second kill did not raise
    assert out and computed >= 1
