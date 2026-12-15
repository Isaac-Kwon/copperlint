"""A done ``person_inside`` group is one rigid body for the floor (HP-AC3) and a hand body is repaired by
its own rule, never by dropping the person's parts."""

from __future__ import annotations

from pathlib import Path

import pytest

from copperlint.assembling import AssemblyError
from copperlint.intent.assembly import edits
from copperlint.solver.assemble.body import make_rel

from .test_hand_run import BLOCK, LEAF, _put_on_board, make, pose, rows_of, set_placement, status


def _dissolve_block(be, asm) -> None:  # type: ignore[no-untyped-def]
    """The leaf becomes a top-level cluster: its floor step moves it on its own."""
    doc = be.read_plan()
    out, res = edits.apply_ops(doc, [{"op": "remove", "cluster": BLOCK}], be.static, be.intent, "human:ui")
    assert res[0]["ok"], res
    be.write_plan(out)


def _compact_layout(be, rows: list[int]) -> None:  # type: ignore[no-untyped-def]
    """The person's layout of the group, built tight beside the board."""
    pl = be.placement
    x, y = pl.x.copy(), pl.y.copy()
    bx, by = int(pl.x[rows[0]]), int(pl.y[rows[0]])
    for k, r in enumerate(rows):
        x[r], y[r] = bx + (0 if k == 0 else 8_000_000), by + (0 if k == 0 else (k * 4_000_000 - 6_000_000))
    be.placement = type(pl)(x, y, pl.rot, pl.side, pl.locked, pl.outline)
    be._snap = None  # pyright: ignore[reportPrivateUsage]


def _rel(be, rows: list[int]):  # type: ignore[no-untyped-def]
    lead = rows[0]
    return make_rel(be.placement, lead, rows)


def test_a_done_inside_group_moves_as_one_rigid_piece_and_fill_and_refine_leave_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import copperlint.assembling as engine

    seen: list[tuple[set[int], set[int]]] = []
    real = engine.body_candidates

    def spy(*args, **kw):  # type: ignore[no-untyped-def]
        req = args[7]
        seen.append((set(req.body.rows), set(req.frozen)))
        return real(*args, **kw)

    monkeypatch.setattr(engine, "body_candidates", spy)
    be, asm = make(tmp_path)
    _dissolve_block(be, asm)
    set_placement(be, LEAF, "person_inside")
    assert asm.auto(200)["stopped"] == "needs_person" and asm.card()["phase"] == "hand"
    mine = rows_of(be, LEAF)
    _compact_layout(be, mine)
    start_rel = _rel(be, mine)  # the person's layout, as it lies beside the board
    out = asm.hand_done(LEAF, anyway=True, login="ann")
    assert out["status"] == "staged" and out["placement"] == "person_inside" and out["hold"] == []
    doc = be.read_plan()
    assert doc is not None and doc["progress"]["bodies"][LEAF]["hand"] == "inside"
    assert status(be)[LEAF] == "staged"
    assert asm.auto(200)["stopped"] == "done"
    assert status(be)[LEAF] == "placed"
    # moved (the floor took it onto the board) and kept the person's layout, to the nm at quarter turns
    assert any(pose(be, r) != (0, 0, 0) for r in mine)
    end_rel = _rel(be, mine)
    quarter = int(be.placement.rot[mine[0]]) % 90_000 == 0
    for r in mine:
        d = max(abs(a - b) for a, b in zip(start_rel[r][:2], end_rel[r][:2], strict=True))
        assert d == 0 if quarter else d <= 1
        assert start_rel[r][2] == end_rel[r][2]
    # the stored body follows the committed poses (the run's own moves are never taken for a person's)
    final = be.read_plan()
    assert final is not None and not final["progress"].get("held")
    assert final["progress"]["bodies"][LEAF]["hand"] == "inside"
    assert not [e for e in final["progress"]["log"] if e["result"] == "hand_rebased"]
    # every other body's floor, retries included, keeps the person's layout in its frozen set
    others = [(rows, frozen) for rows, frozen in seen if not set(mine) & rows]
    assert others and all(set(mine) <= frozen for _rows, frozen in others)
    assert any(set(mine) & rows and not set(mine) & frozen for rows, frozen in seen)  # its own floor moves it


def test_done_inside_acts_as_person_when_its_top_cluster_is_placed_already(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person_inside"})
    asm.auto(200)
    doc = be.read_plan()
    assert doc is not None
    mine = rows_of(be, LEAF)
    _put_on_board(be, mine)  # a person group needs its parts on the board
    for c in doc["clusters"]:
        if c["id"] == BLOCK:
            c["status"] = "placed"  # no floor step will run for it again
    key = be.static.footprints[mine[0]].key
    x, y, rot = pose(be, mine[0])
    doc["progress"]["bodies"][BLOCK] = {"lead": key, "frame": [x, y, rot], "rel": {key: [0, 0, 0]}}
    be.write_plan(doc)
    out = asm.hand_done(LEAF, anyway=True)
    assert out["acted_as"] == "person" and out["status"] == "placed" and out["release"] == []
    assert sorted(out["hold"]) == sorted(be.static.footprints[r].key for r in mine)
    final = be.read_plan()
    assert final is not None and final["progress"]["hand"][LEAF]["acted_as"] == "person"
    assert final["progress"]["bodies"][LEAF]["hand"] == "person"


def test_done_inside_releases_the_holds_the_person_made(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person_inside"})
    asm.auto(200)
    mine = rows_of(be, LEAF)
    snap = be.snapshot()
    import dataclasses

    be._snap = dataclasses.replace(snap, frozen=frozenset(mine[:2]))  # pyright: ignore[reportPrivateUsage]
    out = asm.hand_done(LEAF, anyway=True)
    keys = {r: be.static.footprints[r].key for r in mine}
    assert sorted(out["release"]) == sorted(keys[r] for r in mine[:2])
    assert out["released"] and out["hold"] == []


def test_a_hand_body_follows_a_rigid_move_and_is_rebuilt_after_a_reshape(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person"})
    asm.auto(200)
    mine = rows_of(be, LEAF)
    # the person built the group on the board in KiCad
    pl = be.placement
    x, y = pl.x.copy(), pl.y.copy()
    for k, r in enumerate(mine):
        x[r], y[r] = 0, k * 9_000_000
    be.placement = type(pl)(x, y, pl.rot, pl.side, pl.locked, pl.outline)
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    asm.hand_done(LEAF, anyway=True)

    def body() -> dict:  # type: ignore[type-arg]
        ctx = asm._load()  # pyright: ignore[reportPrivateUsage]
        assert ctx is not None
        return ctx.doc["progress"]["bodies"][LEAF]

    frame0 = list(body()["frame"])
    lead = be.static.index[body()["lead"]]
    others = [r for r in mine if r != lead]
    # the whole group moved by one rigid shift: only the frame follows, no part is dropped
    pl = be.placement
    x, y = pl.x.copy(), pl.y.copy()
    for r in mine:
        x[r] += 2_000_000
    be.placement = type(pl)(x, y, pl.rot, pl.side, pl.locked, pl.outline)
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    b = body()
    assert (
        b["frame"] == [frame0[0] + 2_000_000, frame0[1], frame0[2]]
        and b["lead"] == be.static.footprints[lead].key
    )
    assert not b.get("dropped") and set(b["rel"]) == {be.static.footprints[r].key for r in mine}
    # one part moved on its own: the person reshaped the group, rel is rebuilt from the poses
    pl = be.placement
    x, y = pl.x.copy(), pl.y.copy()
    x[others[-1]] += 3_000_000
    be.placement = type(pl)(x, y, pl.rot, pl.side, pl.locked, pl.outline)
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    ctx = asm._load()  # pyright: ignore[reportPrivateUsage]
    assert ctx is not None
    b2 = ctx.doc["progress"]["bodies"][LEAF]
    assert (
        b2["rel"][be.static.footprints[others[-1]].key][0]
        == b["rel"][be.static.footprints[others[-1]].key][0] + 3_000_000
    )
    assert not ctx.doc["progress"].get("held") and ctx.doc["progress"]["log"][-1]["result"] == "hand_rebased"
    assert asm.auto(200)["stopped"] == "done"  # and the run goes on with it as it is
    with pytest.raises(AssemblyError):
        asm.hand_state("no-such", "open")


def test_a_person_inside_group_under_an_ai_parent_keeps_its_poses_through_the_parents_settle(
    tmp_path: Path,
) -> None:
    be, asm = make(tmp_path, **{LEAF: "person_inside"})
    mine = rows_of(be, LEAF)
    assert asm.auto(200)["stopped"] == "needs_person"
    _compact_layout(be, mine)
    start = _rel(be, mine)
    asm.hand_done(LEAF, anyway=True)
    assert asm.auto(200)["stopped"] == "done"
    end = _rel(be, mine)
    quarter = int(be.placement.rot[mine[0]]) % 90_000 == 0
    for r in mine:
        d = max(abs(a - b) for a, b in zip(start[r][:2], end[r][:2], strict=True))
        assert d == 0 if quarter else d <= 1
        assert start[r][2] == end[r][2]


def test_rebase_never_saves_a_changed_shape_of_a_done_inside_body_silently(tmp_path: Path) -> None:
    from copperlint.assembling import Assembler

    be, _asm = make(tmp_path)
    snap = be.snapshot()
    mine = rows_of(be, LEAF)
    lead, other = mine[0], mine[1]
    keys = {r: be.static.footprints[r].key for r in mine}
    rel = make_rel(snap.placement, lead, mine)
    body = {
        "lead": keys[lead], "frame": [*pose(be, lead)], "hand": "inside",
        "rel": {keys[r]: list(v) for r, v in rel.items()},
    }  # fmt: skip
    prog = {"bodies": {LEAF: body}, "log": []}
    x0, y0, r0 = pose(be, lead)
    rigid = {r: (pose(be, r)[0] + 5_000_000, pose(be, r)[1], pose(be, r)[2]) for r in mine}
    Assembler._rebase(prog, snap, rigid)  # pyright: ignore[reportPrivateUsage]
    assert body["rel"] == {keys[r]: list(v) for r, v in rel.items()} and not prog["log"]
    assert body["frame"][0] == x0 + 5_000_000
    bent = dict(rigid)
    bent[other] = (bent[other][0] + 3_000_000, bent[other][1], bent[other][2])
    Assembler._rebase(prog, snap, bent)  # pyright: ignore[reportPrivateUsage]
    assert prog["log"][-1]["result"] == "hand_rebased"
    assert body["rel"][keys[other]][0] == rel[other][0] + 3_000_000


def test_done_inside_refuses_a_locked_member(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person_inside"})
    mine = rows_of(be, LEAF)
    pl = be.placement
    locked = pl.locked.copy()
    locked[mine[1]] = True
    be.placement = type(pl)(pl.x, pl.y, pl.rot, pl.side, locked, pl.outline)
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(AssemblyError) as exc:
        asm.hand_done(LEAF, anyway=True)
    assert exc.value.code == "hand_incomplete" and exc.value.details == {
        "refs": [be.static.footprints[mine[1]].ref]
    }
    assert status(be)[LEAF] == "todo"


def test_a_reopened_inside_group_under_a_staged_parent_is_placed_where_it_stands(tmp_path: Path) -> None:
    be, asm = make(tmp_path, **{LEAF: "person_inside"})
    mine = rows_of(be, LEAF)
    doc = be.read_plan()
    assert doc is not None
    for c in doc["clusters"]:
        if c["id"] == BLOCK:
            c["status"] = "staged"  # its parent was staged while the group was open again
    key = be.static.footprints[mine[0]].key
    x, y, rot = pose(be, mine[0])
    doc.setdefault("progress", {}).setdefault("bodies", {})[BLOCK] = {
        "lead": key, "frame": [x, y, rot], "rel": {key: [0, 0, 0]},
    }  # fmt: skip
    be.write_plan(doc)
    with pytest.raises(AssemblyError) as exc:  # still beside the board: no floor step would carry it
        asm.hand_done(LEAF, anyway=True)
    assert exc.value.code == "hand_incomplete"
    _put_on_board(be, mine)
    out = asm.hand_done(LEAF, anyway=True)
    assert out["acted_as"] == "person" and out["status"] == "placed"


def test_an_empty_hand_group_can_be_done(tmp_path: Path) -> None:
    from copperlint.intent.assembly import model

    be, asm = make(tmp_path)
    doc = be.read_plan()
    assert doc is not None
    doc["clusters"].append(
        {
            "id": "ghost",
            "kind": "glue",
            "parent": None,
            "domain": None,
            "placement": "person",
            "members": [{"id": "fp:deadbeef"}],
            "seed": {"id": "fp:deadbeef"},
        }  # fmt: skip
    )
    be.write_plan(model.normalize(doc, be.static))
    out = asm.hand_done("ghost")
    assert out["status"] == "skipped" and status(be)["ghost"] == "skipped"
