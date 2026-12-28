"""The compact step (whole bodies move toward the board's parts) and the floor order parameter."""

from __future__ import annotations

import copy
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
from copperlint.solver.place.fence import row_box
from copperlint.solver.place.geom import Shapes

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.memory import MemoryBackend  # noqa: E402

NAME = "i2c-moisture-sensor"
MM = 1_000_000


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


@pytest.fixture(scope="module")
def at_compact(tmp_path_factory: pytest.TempPathFactory) -> tuple[Assembler, Any, set[int]]:
    """The assembler, board and plan of a run at its compact step, with the largest body shifted 60 mm aside
    so that the step has a reason to move it; the last item is that body's rows."""
    seen: list[tuple[Assembler, Any]] = []
    real = Assembler._prepare_compact  # pyright: ignore[reportPrivateUsage]

    def spy(self: Assembler, ctx: Any, step_id: str, n: int) -> Any:
        seen.append((self, replace(ctx, doc=copy.deepcopy(ctx.doc))))
        return real(self, ctx, step_id, n)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(Assembler, "_prepare_compact", spy)
        _run(tmp_path_factory.mktemp("compact"), {})
    asm, ctx = seen[0]
    snap = ctx.snap
    rel = max((b["rel"] for b in ctx.doc["progress"]["bodies"].values()), key=len)
    rows = {snap.static.index[k] for k in rel if k in snap.static.index}
    x = snap.placement.x.copy()
    for r in rows:
        x[r] += 60 * MM
    snap = replace(snap, placement=replace(snap.placement, x=x))
    return asm, replace(ctx, snap=snap), rows


def _compact(asm: Assembler, ctx: Any) -> Any:
    return asm._prepare_compact(ctx, "co:board:1", 1)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("kind", ["locked", "held", "anchored", "edge_tab"])
def test_a_body_with_a_fixed_member_does_not_move(
    at_compact: tuple[Assembler, Any, set[int]], kind: str
) -> None:
    asm, ctx, rows = at_compact
    snap = ctx.snap
    assert rows <= set(_compact(asm, ctx).poses)
    row = min(rows)
    if kind == "locked":
        locked = snap.placement.locked.copy()
        locked[row] = True
        snap = replace(snap, placement=replace(snap.placement, locked=locked))
    elif kind == "held":
        snap = replace(snap, frozen=frozenset({row}))
    elif kind == "anchored":
        anchor = {"id": "a1", "status": "approved", "provenance": {"by": "human"},
                  "component": snap.static.footprints[row].ref}  # fmt: skip
        snap = replace(snap, intent={**snap.intent, "anchors": [anchor]})
    else:
        fps = list(snap.static.footprints)
        fps[row] = replace(fps[row], edge_tab=((0, 0), (MM, MM), (2 * MM, 0)))
        snap = replace(snap, static=replace(snap.static, footprints=tuple(fps)))
    got = _compact(asm, replace(ctx, snap=snap))
    assert not rows & set(got.rows)
    assert not rows & set(got.poses)


def test_a_move_out_of_its_region_is_rejected(
    at_compact: tuple[Assembler, Any, set[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    asm, ctx, _ = at_compact
    free = _compact(asm, ctx)
    assert free.poses
    pl = ctx.snap.placement
    shapes = Shapes(ctx.snap.static)
    # every part of a body gets a region that is exactly the box it stands in
    regions = {
        f"g{r}": (
            SimpleNamespace(polygon=None),
            row_box(shapes, r, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r])),
        )
        for r in free.rows
    }
    monkeypatch.setattr(asm, "_regions", lambda _ctx: regions)
    held = replace(ctx, plan=replace(ctx.plan, row_region={r: f"g{r}" for r in free.rows}))
    assert not _compact(asm, held).poses


def test_a_resumed_plan_with_the_fill_done_gets_no_compact_step(tmp_path: Path) -> None:
    board = tmp_path / FIXTURES[NAME].name
    board.write_text(stripped_text(FIXTURES[NAME].read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = MemoryBackend.load(board)
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    for _ in range(200):
        asm.auto(1)
        doc = be.read_plan() or {}
        if doc["progress"].get("fill") == "done":
            break
    assert doc["progress"]["fill"] == "done" and doc["progress"].get("refine") != "done"
    # as a plan written before the step existed: nothing says whether it ran
    del doc["progress"]["compact"]
    doc["progress"]["log"] = [e for e in doc["progress"]["log"] if not e["step_id"].startswith("co")]
    be.write_plan(doc)
    assert Assembler(be).auto(200)["stopped"] == "done"
    prog = (be.read_plan() or {})["progress"]
    assert "compact" not in prog
    assert not [e for e in prog["log"] if e["step_id"].startswith("co")]


def test_new_params_round_trip_and_leave_default_hashes_alone() -> None:
    assert "work" not in DEFAULT.to_doc() and "floor_order" not in DEFAULT.to_doc()["place"]
    assert from_doc({"place": {"floor_order": "plan"}}).hash_form() == DEFAULT.hash_form()
    for p in (
        replace(DEFAULT, place_floor_order="connected"),
        replace(DEFAULT, work_compact_budget=7),
        replace(DEFAULT, place_part_gap_nm=0),
    ):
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
    monkeypatch.setattr(Assembler, "_floor_first", staticmethod(lambda _p, _s, _prog=None: {}))
    order = Assembler._root_order(plan, snap)  # pyright: ignore[reportPrivateUsage]
    assert order["two"] < order["one"]
    plan.params = DEFAULT
    assert Assembler._root_order(plan, snap) == {}  # pyright: ignore[reportPrivateUsage]
