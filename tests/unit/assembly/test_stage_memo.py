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
    # an answer with any entry that is not a distinct quarter 0..3 is refused whole (never trimmed to its
    # good entries: (0, 5) is not (0,))
    for bad in ((), (1, 1), (0, 5), (4,), (2, -1), (0, 2, 9)):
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


def test_the_floor_memo_keeps_no_time_capped_candidates() -> None:
    from types import SimpleNamespace

    memo = StageMemo()
    memo.put_floor("cut", (SimpleNamespace(time_capped=True),))
    assert memo.get_floor("cut") is None and len(memo) == 0
    memo.put_floor("ok", (SimpleNamespace(time_capped=False),))
    assert memo.get_floor("ok") is not None and len(memo) == 1 and memo.hits == 1


def _to_floor(asm: Assembler) -> dict[str, Any]:
    for _ in range(6):
        card = asm.card()
        if card["status"] != "ready" or card["phase"] == "floor":
            return card
        asm.answer(card["step_id"], "accept", source="person")
    return asm.card()


def test_floor_skip_drops_the_best_clean_site_and_renumbers(tmp_path: Path) -> None:
    _, plain = _asm(tmp_path, "s0")
    _, hooked = _asm(tmp_path, "s1", hooks=StrategyHooks(floor_skip=lambda c: 1 if c.id == "one" else 0))
    a, b = _to_floor(plain), _to_floor(hooked)
    assert a["phase"] == b["phase"] == "floor" and a["step_id"] == b["step_id"]

    def site(c: dict[str, Any]) -> tuple[Any, ...]:
        return (tuple(c["at_mm"]), c["rot_deg"])

    clean = [i for i, c in enumerate(a["candidates"]) if c["new_hard"] == 0 and c["d"]["hard"] <= 0]
    assert clean
    rest = [site(c) for i, c in enumerate(a["candidates"]) if i != clean[0]]
    assert [site(c) for c in b["candidates"]][: len(rest)] == rest
    assert [c["i"] for c in b["candidates"]] == list(range(len(b["candidates"])))


def test_a_board_variant_lifts_every_root_and_places_it_again(tmp_path: Path) -> None:
    from copperlint.daemon import variants as dv
    from copperlint.solver.place.geom import outline_box
    from copperlint.solver.variants.plan import Run

    be, asm = _asm(tmp_path, "lift")
    assert asm.auto(200)["stopped"] == "done"
    snap, doc = be.snapshot(), be.read_plan()
    start = dv.prepare_scope(snap, doc, "board")
    assert start.roots == ("one", "two") and start.kept == ()
    prog = start.doc["progress"]
    assert prog["redo_scope"] == "board" and set(prog["redo"]) == {"one", "two"}
    assert not {"compact", "fill", "refine"} & set(prog)
    x1 = outline_box(snap.placement.outline)[2]
    idx = snap.static.index
    for cid in start.roots:
        body, was = prog["bodies"][cid], cast(Any, doc)["progress"]["bodies"][cid]
        rows = [idx[k] for k in body["rel"]]
        assert all(int(start.snap.placement.x[r]) > x1 for r in rows)  # beside the outline
        dx = int(start.snap.placement.x[rows[0]]) - int(snap.placement.x[rows[0]])
        assert body["frame"] == [was["frame"][0] + dx, *was["frame"][1:]]  # the body moved with them
    assert start.snap.state_hash != snap.state_hash
    memo = StageMemo()
    for kind in ("floor_order", "seed", "rotations", "nearest_site"):
        res = dv.run_one(start, Run(0, kind, (("round", 0),), 7), {"state_hash": "x"}, memo, lambda: False)
        assert res.status == "ready", res.error
        assert res.final is not None
        assert all(int(res.final.x[idx[k]]) <= x1 for c in start.roots for k in prog["bodies"][c]["rel"])
        assert res.statuses in ({}, {"one": "placed", "two": "placed"})
    assert memo.hits > 0  # the strategies that keep the plan's seed share floor results


def test_a_pick_inside_a_root_keeps_the_roots_body_so_no_part_is_held(tmp_path: Path) -> None:
    """A cluster inside a root is staged in place and the root's body is rebased: the run carries that body,
    so after the pick a load does not take the pick's own moves for a person's."""
    from copperlint.daemon import variants as dv
    from copperlint.solver.assemble.body import rigid_poses
    from copperlint.solver.variants.plan import Run

    be, asm = _asm(tmp_path, "nested")
    doc = be.read_plan()
    assert doc is not None
    one, two = doc["clusters"]
    doc["clusters"] = [
        {"id": "blk", "kind": "digital", "members": [], "order": 0},
        {**one, "parent": "blk"},
        {**two, "parent": "blk"},
    ]
    # packed tight, C2 has free room for the 1 mm move below
    doc["params"]["place"]["part_gap_mm"] = 0
    be.write_plan(model.normalize(doc, be.static))
    assert asm.auto(200)["stopped"] == "done"
    doc = be.read_plan()
    assert doc is not None and set(doc["progress"]["bodies"]) == {"blk"}
    # an earlier step left C2 1 mm off where staging "one" puts it (the root's body agrees with the board)
    idx = be.static.index
    key = {fp.ref: fp.key for fp in be.static.footprints}
    r = idx[key["C2"]]
    pl = be.placement
    pose = (int(pl.x[r]) + 1_000_000, int(pl.y[r]), int(pl.rot[r]))
    assert be.commit({r: pose}, "earlier step", [], be.snapshot().state_hash).committed
    Assembler._rebase(doc["progress"], be.snapshot(), {r: pose})  # pyright: ignore[reportPrivateUsage]
    be.write_plan(doc)
    ctx = Assembler(be)._load()  # pyright: ignore[reportPrivateUsage]
    assert ctx is not None and not ctx.doc["progress"].get("held")

    start = dv.prepare_scope(be.snapshot(), be.read_plan(), "one")
    assert start.nested and not dv.prepare_scope(be.snapshot(), be.read_plan(), "blk").nested  # one run
    run = Run(0, "floor_order", (("round", 0),), 7)
    res = dv.run_one(start, run, {"state_hash": "x"}, None, lambda: False)
    assert res.status == "ready", res.error
    assert set(res.moves) == {key["C2"]}
    assert set(res.bodies) == {"blk"}  # the root's rebased body, though "blk" is outside the scope's subtree
    # the pick: the moves in one commit, then the plan file gets the run's bodies and statuses
    moved = {idx[k]: tuple(v) for k, v in res.moves.items()}
    assert be.commit(moved, "variant", [], be.snapshot().state_hash).committed  # type: ignore[arg-type]
    after = be.read_plan()
    assert after is not None
    after["progress"]["bodies"].update(res.bodies)
    for c in after["clusters"]:
        c["status"] = res.statuses.get(c["id"], c["status"])
    be.write_plan(after)
    ctx = Assembler(be)._load()  # pyright: ignore[reportPrivateUsage]
    assert ctx is not None
    assert not ctx.doc["progress"].get("held")
    body = ctx.doc["progress"]["bodies"]["blk"]
    assert not body.get("dropped")
    want = rigid_poses(tuple(body["frame"]), {idx[k]: tuple(v) for k, v in body["rel"].items()})  # type: ignore[arg-type]
    assert want[r] == tuple(res.moves[key["C2"]])
