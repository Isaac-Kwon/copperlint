"""``assemble --candidates``: which candidate is kept, targets that hold, and the files of a whole call."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from assembly_support import stripped_board

from copperlint.assemble_candidates import Candidate, make_targets, route_numbers
from copperlint.assemble_cli import OfflineBackend
from copperlint.assembling import Assembler, StrategyHooks
from copperlint.cli import main
from copperlint.io.kicad_file.reader import load_board
from copperlint.solver.assemble.floorplan import RADIUS

BOARD = "i2c-moisture-sensor"


def _candidate(
    index: int, route: tuple[int, int, float] | None, stopped: str = "done", **kw: Any
) -> Candidate:
    r = None if route is None else {"hard": route[0], "open": route[1], "soft": route[2], "connections": 9}
    return Candidate(index, ((), (), ()), {}, {"stopped": stopped}, 0.0, route=r, **kw)


@pytest.mark.parametrize(
    ("rows", "kept"),
    [
        ([(0, 3, 9.0), (0, 2, 50.0)], 1),  # fewer open connections win over SOFT
        ([(0, 3, 9.0), (1, 0, 0.0)], 0),  # a HARD finding loses to open connections
        ([(0, 3, 9.0), (0, 3, 8.0)], 1),  # then SOFT
        ([(0, 3, 9.0), (0, 3, 9.0)], 0),  # then the first
        ([None, (0, 9, 9.0)], 1),  # one that did not route loses
        ([None, None], 0),
    ],
)
def test_which_candidate_is_kept(rows: list[tuple[int, int, float] | None], kept: int) -> None:
    assert min((_candidate(i, r) for i, r in enumerate(rows)), key=Candidate.key).index == kept


def test_open_counts_connections_not_nets() -> None:
    body = {
        "counts": {"connections": 242, "routed": 229, "unrouted": 13},
        "lint_after": {"ROUTE-OPEN": 9, "hard": 0, "soft_cost": 1.5},
    }
    assert route_numbers(body) == {"connections": 242, "open": 13, "hard": 0, "soft": 1.5}


def test_an_unfinished_run_loses() -> None:
    a, b = _candidate(0, (0, 5, 0.0)), _candidate(1, (0, 0, 0.0), stopped="needs_person")
    assert min((a, b), key=Candidate.key) is a


def test_targets_are_repeatable_and_leave_pinned_blocks_out(tmp_path: Path) -> None:
    be = OfflineBackend(stripped_board(tmp_path, BOARD), tmp_path / "p" / "assembly.yaml", None, None)
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
    asm.auto(400)
    aims = make_targets(asm, 2)
    assert aims == make_targets(asm, 2) and len(aims) == 2
    ctx = asm._load(repair=False)
    assert ctx is not None and aims[0]
    tops = {c.id for c in ctx.plan.clusters if c.parent is None}
    assert set(aims[0]) <= tops and all(t[2] == RADIUS for t in aims[0].values())
    be.placement = dataclasses.replace(be.placement, locked=np.ones(be.placement.n, dtype=bool))
    assert make_targets(asm, 1) == [{}]


def test_a_target_no_site_can_meet_leaves_the_run_as_it_was(tmp_path: Path) -> None:
    board = stripped_board(tmp_path, BOARD)

    def run(name: str, hooks: StrategyHooks | None) -> list[int]:
        be = OfflineBackend(board, tmp_path / name / "assembly.yaml", None, None)
        asm = Assembler(be, hooks=hooks)
        asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
        asm.auto(400)
        return [*be.placement.x.tolist(), *be.placement.y.tolist(), *be.placement.rot.tolist()]

    far = StrategyHooks(target=lambda c: (900_000_000, 900_000_000, RADIUS))
    assert run("far", far) == run("none", None)


def test_the_option_is_checked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    board = stripped_board(tmp_path, BOARD)
    for i, extra in enumerate((["--candidates", "0"], ["--candidates", "9"], ["--candidates-lns"])):
        assert main(["assemble", str(board), "--out", str(tmp_path / f"o{i}"), *extra]) == 2
    assert "--candidates" in capsys.readouterr().err


def test_a_whole_call_keeps_the_best_and_the_copies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("copperlint_native")
    board = stripped_board(tmp_path, BOARD)
    before = board.read_bytes()
    out = tmp_path / "out"
    assert main(["assemble", str(board), "--out", str(out), "--candidates", "2"]) in (0, 1)
    assert board.read_bytes() == before
    rep = json.loads((out / "assembly-report.json").read_text("utf-8"))
    rows = rep["candidates"]["rows"]
    assert [r["index"] for r in rows] == [0, 1]
    routed = [r for r in rows if "same_as" not in r]
    assert all(r["route"] is not None for r in routed), rows
    kept = rep["candidates"]["chosen"]
    best = min(
        routed,
        key=lambda r: (
            r["stopped"] != "done", r["route"]["hard"], r["route"]["open"], r["route"]["soft"], r["index"]
        ),
    )  # fmt: skip
    assert kept == best["index"]
    folder = out / "candidates" / str(kept)
    assert (out / board.name).read_bytes() == (folder / board.name).read_bytes()
    assert (folder / f"{board.stem}.routed.kicad_pcb").is_file()
    a, b = load_board(out / board.name), load_board(folder / f"{board.stem}.routed.kicad_pcb")
    assert a.placement.x.tolist() == b.placement.x.tolist()
    text = capsys.readouterr().out
    assert (
        "<- kept" in text and "candidates routed" in (out / "assembly-report.md").read_text("utf-8").lower()
    )
