"""The compact step (whole bodies move toward the board's parts) and the floor order parameter."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, FIXTURES, stripped_text

from copperlint import assembling
from copperlint.assembling import Assembler
from copperlint.intent.assembly.params import DEFAULT, from_doc

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.memory import MemoryBackend  # noqa: E402

NAME = "i2c-moisture-sensor"


def _run(tmp_path: Path, params: dict[str, object]) -> tuple[MemoryBackend, list[dict[str, str]]]:
    board = tmp_path / FIXTURES[NAME].name
    board.write_text(stripped_text(FIXTURES[NAME].read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = MemoryBackend.load(board)
    asm = Assembler(be)
    ops = {**FAST_PARAMS, "params": {**FAST_PARAMS["params"], **params}}
    asm.propose(start="proposal", replace=False, ops=[ops], expected=None, dry_run=False)
    assert asm.auto(200)["stopped"] == "done"
    return be, (be.read_plan() or {})["progress"]["log"]


def test_compact_runs_after_the_floors_commits_once_and_repeats(tmp_path: Path) -> None:
    be, log = _run(tmp_path, {})
    phases = [e["step_id"].split(":")[0] for e in log]
    assert phases.count("co") == 1
    at = phases.index("co")
    assert "fl" in phases[:at] and not {"st", "fl"} & set(phases[at:])
    assert "fi" not in phases[:at]
    assert log[at]["result"] == "committed"
    again, log2 = _run(tmp_path, {})
    assert log2 == log
    assert again.placement.x.tolist() == be.placement.x.tolist()
    assert again.placement.y.tolist() == be.placement.y.tolist()


def test_budget_zero_turns_compact_off(tmp_path: Path) -> None:
    be, log = _run(tmp_path, {"work": {"compact_budget": 0}})
    assert not [e for e in log if e["step_id"].startswith("co")]
    assert (be.read_plan() or {})["progress"]["compact"] == "skipped"


def test_new_params_round_trip_and_leave_default_hashes_alone() -> None:
    assert "work" not in DEFAULT.to_doc() and "floor_order" not in DEFAULT.to_doc()["place"]
    assert from_doc({"place": {"floor_order": "plan"}}).hash_form() == DEFAULT.hash_form()
    for p in (replace(DEFAULT, place_floor_order="connected"), replace(DEFAULT, work_compact_budget=7)):
        assert from_doc(p.to_doc()) == p
        assert p.hash_form() != DEFAULT.hash_form()
    # a compact budget alone says nothing about the old 30 s stage cap
    old = {"split": {"stage_time_cap_s": 30}, "work": {"compact_budget": 7}}
    assert from_doc(old).old_stage_cap


def test_connected_order_takes_the_root_with_most_pins_to_the_board_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fp(*nets: str) -> Any:
        return SimpleNamespace(pads=[SimpleNamespace(net=n) for n in nets])

    def root(cid: str, row: int, status: str) -> Any:
        return SimpleNamespace(id=cid, parent=None, rows=(row,), children=(), status=status)

    params = replace(DEFAULT, place_floor_order="connected")
    clusters = [root("on", 0, "placed"), root("one", 1, "staged"), root("two", 2, "staged")]
    plan: Any = SimpleNamespace(clusters=clusters, cluster=lambda _: None, params=params)
    nets = [{"name": n, "kind": "signal"} for n in ("A", "B")]
    static = SimpleNamespace(footprints=[fp("A", "B"), fp("A"), fp("A", "B")])
    snap: Any = SimpleNamespace(static=static, facts={"nets": nets})
    monkeypatch.setattr(assembling, "_pinned_rows", lambda _: set[int]())
    monkeypatch.setattr(Assembler, "_floor_first", staticmethod(lambda _p, _s: {}))
    order = Assembler._root_order(plan, snap)  # pyright: ignore[reportPrivateUsage]
    assert order["two"] < order["one"]
    plan.params = DEFAULT
    assert Assembler._root_order(plan, snap) == {}  # pyright: ignore[reportPrivateUsage]
