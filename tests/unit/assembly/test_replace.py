"""``replace_cluster`` and the ``restage`` answer: a placed cluster is placed again without moving anything
outside it (a root: a new floor step; a cluster inside a root, or ``restage``: staged again where it stands),
``progress.redo`` marks the work and the plan hash never moves."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from assembly_support import FAST_PARAMS, FIXTURES, stripped_text  # noqa: E402

from bench.assembly.memory import MemoryBackend  # noqa: E402
from copperlint.assembling import Assembler, AssemblyError  # noqa: E402
from copperlint.intent.assembly import edits, model  # noqa: E402

ACTOR = "human:ui"


def _board(tmp_path: Path) -> tuple[MemoryBackend, Assembler, dict[str, str]]:
    src = FIXTURES["i2c-moisture-sensor"]
    board = tmp_path / src.name
    board.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = MemoryBackend.load(board)
    be.actor = ACTOR
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    return be, asm, {fp.ref: fp.key for fp in be.static.footprints}


def _plan(be: MemoryBackend, key: dict[str, str], shape: list[tuple[str, str | None, list[str]]]) -> None:
    doc = be.read_plan()
    assert doc is not None
    doc["clusters"] = [
        {
            "id": cid, "kind": "block" if any(p == cid for _, p, _ in shape) else "digital", "parent": parent,
            "members": [{"id": key[r], "ref": r} for r in refs],
            "seed": {"id": key[refs[0]], "ref": refs[0]} if refs else None,
        }
        for cid, parent, refs in shape
    ]  # fmt: skip
    doc["progress"] = {}
    be.write_plan(model.normalize(doc, be.static))


def _run_until_placed(asm: Assembler, be: MemoryBackend, ids: tuple[str, ...]) -> None:
    for _ in range(40):
        doc = be.read_plan()
        assert doc is not None
        if all(c["status"] == "placed" for c in doc["clusters"] if c["id"] in ids):
            return
        card = asm.card()
        asm.answer(
            card["step_id"],
            "choose" if card["phase"] == "floor" else "accept",
            index=0 if card["phase"] == "floor" else None,
            source="person",
        )
    raise AssertionError("not placed")


def _poses(be: MemoryBackend) -> dict[str, tuple[int, int, int]]:
    pl = be.placement
    return {fp.key: (int(pl.x[i]), int(pl.y[i]), int(pl.rot[i])) for i, fp in enumerate(be.static.footprints)}


def _replace(
    be: MemoryBackend, cid: str, actor: str = ACTOR, **kw: Any
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    doc = be.read_plan()
    assert doc is not None
    op = {"op": "replace_cluster", "cluster": cid, **kw}
    out, rows = edits.apply_ops(doc, [op], be.static, be.intent, actor)
    if rows[0]["ok"]:
        be.write_plan(out)
    return out, rows


def _status(be: MemoryBackend) -> dict[str, str]:
    doc = be.read_plan()
    assert doc is not None
    return {c["id"]: c["status"] for c in doc["clusters"]}


def _two_roots(tmp_path: Path) -> tuple[MemoryBackend, Assembler, dict[str, str]]:
    be, asm, key = _board(tmp_path)
    pl = be.placement
    locked = pl.locked.copy()
    locked[be.static.index[key["C4"]]] = True  # a member of "two" locked in KiCad
    be.placement = type(pl)(pl.x, pl.y, pl.rot, pl.side, locked, pl.outline)
    _plan(be, key, [("one", None, ["C1", "C2"]), ("two", None, ["C3", "C4"]), ("three", None, ["R1", "R2"])])
    _run_until_placed(asm, be, ("one", "two", "three"))
    return be, asm, key


def test_a_root_gets_a_new_floor_step_and_nothing_outside_it_moves(tmp_path: Path) -> None:
    be, asm, key = _two_roots(tmp_path)
    before, hash_before = _poses(be), model.plan_hash(be.read_plan() or {})
    _, rows = _replace(be, "two")
    assert rows[0]["ok"] and rows[0]["redo"] == "floor"
    assert _status(be)["two"] == "staged" and _status(be)["one"] == "placed"
    doc = be.read_plan()
    assert doc is not None and doc["progress"]["redo"] == {"two": {"how": "floor", "n": 1}}
    assert doc["plan_hash"] == hash_before  # the plan part is untouched
    card = asm.card()
    assert card["step_id"] == "fl:two:1" and card["redo"] == "floor"
    asm.answer(card["step_id"], "choose", index=0, source="person")
    after = _poses(be)
    mine = {key["C3"]}
    assert {k: v for k, v in after.items() if k not in mine} == {
        k: v for k, v in before.items() if k not in mine
    }
    assert after[key["C4"]] == before[key["C4"]]  # the locked member stays
    doc = be.read_plan()
    assert doc is not None and _status(be)["two"] == "placed" and "redo" not in doc["progress"]
    assert doc["plan_hash"] == hash_before


def test_a_cluster_inside_a_root_is_staged_again_where_it_stands(tmp_path: Path) -> None:
    be, asm, key = _board(tmp_path)
    _plan(
        be,
        key,
        [
            ("blk", None, []),
            ("a", "blk", ["C1", "C2"]),
            ("b", "blk", ["C3", "C4"]),
            ("c", None, ["R1", "R2"]),
        ],
    )
    _run_until_placed(asm, be, ("blk", "a", "b", "c"))
    before = _poses(be)
    doc = be.read_plan()
    assert doc is not None
    hash_before = doc["plan_hash"]
    _, rows = _replace(be, "a")
    assert rows[0]["ok"] and rows[0]["redo"] == "stage"
    assert _status(be)["a"] == "todo" and _status(be)["blk"] == "placed"
    card = asm.card()
    assert card["step_id"] == "st:a:1"
    asm.answer(card["step_id"], "accept", source="person")
    st = _status(be)
    assert st["a"] == "placed" and st["blk"] == "placed"
    after = _poses(be)
    mine = {key["C1"], key["C2"]}
    assert {k: v for k, v in after.items() if k not in mine} == {
        k: v for k, v in before.items() if k not in mine
    }
    doc = be.read_plan()
    assert doc is not None and "redo" not in doc["progress"] and doc["plan_hash"] == hash_before
    # the root's body follows the committed poses: the run does not take its own move for a person's
    body = doc["progress"]["bodies"]["blk"]
    assert (
        "a" not in doc["progress"]["bodies"] and not body.get("dropped") and not doc["progress"].get("held")
    )
    asm.card()  # a load repairs nothing
    doc = be.read_plan()
    assert doc is not None and not doc["progress"].get("held")


def test_restage_of_a_root_stages_its_subtree_again(tmp_path: Path) -> None:
    be, asm, key = _two_roots(tmp_path)
    before = _poses(be)
    _, rows = _replace(be, "two", restage=True)
    assert rows[0]["ok"] and rows[0]["redo"] == "stage"
    assert _status(be)["two"] == "todo"
    doc = be.read_plan()
    assert doc is not None and "two" not in doc["progress"]["bodies"]
    assert asm.card()["step_id"] == "st:two:1"
    _run_until_placed(asm, be, ("two",))
    after = _poses(be)
    mine = {key["C3"]}
    assert {k: v for k, v in after.items() if k not in mine} == {
        k: v for k, v in before.items() if k not in mine
    }


def test_the_restage_answer_drops_the_staged_body(tmp_path: Path) -> None:
    be, asm, key = _board(tmp_path)
    _plan(be, key, [("one", None, ["C1", "C2"]), ("two", None, ["C3", "C4"])])
    card = asm.card()
    asm.answer(card["step_id"], "accept", source="person")  # one staged
    card = asm.card()  # the run floors a root as soon as its subtree is staged
    assert card["phase"] == "floor"
    with pytest.raises(AssemblyError) as exc:
        asm.answer(card["step_id"], "restage", source="model")
    assert exc.value.code == "invalid_answer"
    out = asm.answer(card["step_id"], "restage", source="person")
    assert out["result"] == "edited"
    st = _status(be)
    assert st[card["cluster"]["id"]] == "todo"
    doc = be.read_plan()
    assert doc is not None and card["cluster"]["id"] not in doc["progress"]["bodies"]
    assert "redo" not in doc["progress"]  # a first run: nothing was placed before, so the floor stays free
    assert asm.card()["phase"] in ("stage", "floor")


def test_restage_after_a_replace_counts_the_redo(tmp_path: Path) -> None:
    be, asm, key = _two_roots(tmp_path)
    _replace(be, "two")
    card = asm.card()
    assert card["step_id"] == "fl:two:1" and card["redo"] == "floor"
    asm.answer(card["step_id"], "restage", source="person")
    doc = be.read_plan()
    assert doc is not None and doc["progress"]["redo"] == {"two": {"how": "stage", "n": 2}}
    assert asm.card()["step_id"] == "st:two:1"


def test_a_replaced_block_with_children_rebases_the_root_body(tmp_path: Path) -> None:
    be, asm, key = _board(tmp_path)
    _plan(
        be,
        key,
        [
            ("top", None, []),
            ("mid", "top", []),
            ("m1", "mid", ["C1", "C2"]),
            ("m2", "mid", ["C3", "C4"]),
            ("c", None, ["R1", "R2"]),
        ],
    )
    _run_until_placed(asm, be, ("top", "mid", "m1", "m2", "c"))
    before = _poses(be)
    _, rows = _replace(be, "mid")
    assert rows[0]["ok"] and rows[0]["redo"] == "stage"
    _run_until_placed(asm, be, ("top", "mid", "m1", "m2"))
    after = _poses(be)
    mine = {key[r] for r in ("C1", "C2", "C3", "C4")}
    assert {k: v for k, v in after.items() if k not in mine} == {
        k: v for k, v in before.items() if k not in mine
    }
    asm.card()  # a load repairs nothing: the run's own moves were stored in the root's body
    doc = be.read_plan()
    assert doc is not None and "redo" not in doc["progress"]
    assert not doc["progress"].get("held") and not doc["progress"]["bodies"]["top"].get("dropped")


def test_replace_is_refused_where_it_does_not_fit(tmp_path: Path) -> None:
    be, _asm, key = _board(tmp_path)
    _plan(be, key, [("one", None, ["C1", "C2"]), ("two", None, ["C3", "C4"])])
    _, rows = _replace(be, "one")
    assert rows[0]["error"]["code"] == "invalid_plan" and "not placed" in rows[0]["error"]["message"]
    doc = be.read_plan()
    assert doc is not None
    doc["clusters"][0]["status"] = "placed"
    be.write_plan(doc)
    _, rows = _replace(be, "one", actor="agent:claude-code-1a2b3c4d")
    assert rows[0]["error"]["code"] == "person_only"
    _, rows = _replace(be, "nope")
    assert not rows[0]["ok"]
    set_hand = {"op": "set", "cluster": "one", "fields": {"placement": "person"}}
    doc = be.read_plan()
    assert doc is not None
    out, res = edits.apply_ops(doc, [set_hand], be.static, be.intent, ACTOR)
    assert res[0]["ok"]
    out["clusters"][0]["status"] = "placed"
    be.write_plan(out)
    _, rows = _replace(be, "one")
    assert rows[0]["error"]["code"] == "hand_group"


def test_the_redo_path_is_deterministic(tmp_path: Path) -> None:
    runs: list[dict[str, tuple[int, int, int]]] = []
    for k in range(2):
        (tmp_path / f"r{k}").mkdir()
        be, asm, _key = _two_roots(tmp_path / f"r{k}")
        _replace(be, "two")
        card = asm.card()
        asm.answer(card["step_id"], "choose", index=0, source="person")
        runs.append(_poses(be))
    assert runs[0] == runs[1]
