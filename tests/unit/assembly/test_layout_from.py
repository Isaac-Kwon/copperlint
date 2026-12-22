"""``layout_from``: a cluster takes the arrangement of another cluster's counterparts (a search restriction,
no score term). The plan contract (validation, plan hash), the shape arithmetic, and the run on a fixture
board: the copy keeps the source's shape exactly (turned as one rigid piece), the walk waits for the source,
a retry stages freely."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from assembly_support import FAST_PARAMS, FIXTURES, stripped_text  # noqa: E402

from bench.assembly.memory import MemoryBackend  # noqa: E402
from copperlint.assembling import Assembler  # noqa: E402
from copperlint.core.geometry import rotate  # noqa: E402
from copperlint.intent.assembly import edits, model, plancheck  # noqa: E402
from copperlint.solver.assemble.stage import layout_lead_rot, layout_rel  # noqa: E402

from .boards import build, cap, res, sym  # noqa: E402

ACTOR = "human:ui"


# --------------------------------------------------------------------------- the contract


def _doc(*clusters: dict[str, Any], params: dict[str, Any] | None = None) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": model.SCHEMA,
        "board": {"file": "b.kicad_pcb"},
        "clusters": list(clusters),
    }
    if params is not None:
        doc["params"] = params
    return doc


def _cl(cid: str, ref: str, parent: str | None = None, **kw: Any) -> dict[str, Any]:
    key = sym("A", ref)
    return {
        "id": cid, "kind": "digital", "parent": parent, "members": [{"id": key, "ref": ref}],
        "seed": {"id": key, "ref": ref}, **kw,
    }  # fmt: skip


def _bad(doc: dict[str, Any]) -> str:
    with pytest.raises(model.PlanError) as exc:
        model.validate(doc)
    assert exc.value.code == "invalid_plan"
    return exc.value.path


def test_layout_from_is_checked() -> None:
    lay = {"cluster": "b"}
    model.validate(_doc(_cl("a", "C1", layout_from=lay), _cl("b", "C2")))
    assert _bad(_doc(_cl("a", "C1", layout_from={"cluster": "nope"}))) == "clusters[0].layout_from.cluster"
    assert _bad(_doc(_cl("a", "C1", layout_from={"cluster": "a"}))) == "clusters[0].layout_from.cluster"
    assert _bad(_doc(_cl("a", "C1", layout_from={"cluster": "b", "rot_deg": 45}), _cl("b", "C2"))).endswith(
        "rot_deg"
    )
    assert _bad(_doc(_cl("a", "C1", layout_from={"cluster": "b", "by": "offset"}), _cl("b", "C2"))).endswith(
        "offset"
    )
    assert _bad(_doc(_cl("a", "C1", layout_from={"cluster": "b", "mirror": "z"}), _cl("b", "C2"))).endswith(
        "mirror"
    )


def test_a_source_above_below_or_in_a_cycle_is_refused() -> None:
    up = _doc(_cl("p", "C1"), _cl("k", "C2", parent="p", layout_from={"cluster": "p"}))
    down = _doc(_cl("p", "C1", layout_from={"cluster": "k"}), _cl("k", "C2", parent="p"))
    cycle = _doc(
        _cl("a", "C1", layout_from={"cluster": "b"}),
        _cl("b", "C2", layout_from={"cluster": "c"}),
        _cl("c", "C3", layout_from={"cluster": "a"}),
    )
    for doc in (up, down, cycle):
        assert _bad(doc).endswith("layout_from.cluster")


def test_plan_hash_changes_only_when_layout_from_is_present() -> None:
    plain = _doc(_cl("a", "C1"), _cl("b", "C2"))
    h0 = model.plan_hash(plain)
    explicit = copy.deepcopy(plain)
    explicit["clusters"][0]["layout_from"] = None
    assert model.plan_hash(explicit) == h0  # absent and null read alike
    with_lay = copy.deepcopy(plain)
    with_lay["clusters"][0]["layout_from"] = {"cluster": "b"}
    h1 = model.plan_hash(with_lay)
    assert h1 != h0
    spelled = copy.deepcopy(with_lay)
    spelled["clusters"][0]["layout_from"] = {"cluster": "b", "rot_deg": 0, "mirror": "none", "by": "sheet"}
    assert model.plan_hash(spelled) == h1  # defaults spelled out hash alike
    turned = copy.deepcopy(with_lay)
    turned["clusters"][0]["layout_from"]["rot_deg"] = 90
    assert model.plan_hash(turned) != h1


def test_params_variants_stay_out_of_the_plan_hash() -> None:
    plain = _doc(_cl("a", "C1"))
    asked = _doc(
        _cl("a", "C1"), params={"variants": {"n": 4, "strategies": ["seed", "rotations"], "route_top_k": 2}}
    )
    assert model.plan_hash(plain) == model.plan_hash(asked)
    assert model.doc_hash(plain) != model.doc_hash(asked)
    out = model.normalize(asked)
    assert out["params"]["variants"] == {"n": 4, "strategies": ["seed", "rotations"], "route_top_k": 2}
    assert out["plan_hash"] == model.plan_hash(plain)
    assert "variants" not in model.normalize(plain)["params"]
    for bad in ({"n": 1}, {"n": 9}, {"route_top_k": 4}, {"strategies": ["Seed!"]}, {"extra": 1}):
        with pytest.raises(model.PlanError):
            model.validate(_doc(_cl("a", "C1"), params={"variants": bad}))


def test_layout_from_is_a_person_s_field() -> None:
    static, _facts, intent = build([cap("C1", "N1", sheet="A"), cap("C2", "N1", sheet="A")])
    doc = model.normalize(_doc(_cl("a", "C1"), _cl("b", "C2")), static)
    op = {"op": "set", "cluster": "a", "fields": {"layout_from": {"cluster": "b", "mirror": "x"}}}
    _, rows = edits.apply_ops(doc, [op], static, intent, "agent:claude-code-1a2b3c4d")
    assert rows[0]["error"]["code"] == "person_only"
    out, rows = edits.apply_ops(doc, [op], static, intent, ACTOR)
    assert rows[0]["ok"], rows
    a = next(c for c in out["clusters"] if c["id"] == "a")
    assert a["layout_from"] == {"cluster": "b", "rot_deg": 0, "mirror": "x", "by": "sheet"}
    cleared, rows = edits.apply_ops(
        out, [{"op": "set", "cluster": "a", "fields": {"layout_from": None}}], static, intent, ACTOR
    )
    assert rows[0]["ok"] and "layout_from" not in next(c for c in cleared["clusters"] if c["id"] == "a")
    assert cleared["plan_hash"] == model.normalize(_doc(_cl("a", "C1"), _cl("b", "C2")), static)["plan_hash"]
    assert "layout_from" in edits.DIFF_FIELDS and "layout_from" in edits.SET_FIELDS


def test_plan_check_names_parts_without_a_counterpart() -> None:
    parts = [
        cap("C1", "N1", sheet="A"), res("R1", "N1", "GND", sheet="A"),
        cap("C3", "N1", sheet="B"),
    ]  # fmt: skip
    static, _facts, _intent = build(parts)
    pairs = plancheck.layout_pairs(
        static, [static.index[sym("A", "C1")], static.index[sym("A", "R1")]], {"by": "offset", "offset": 2}
    )
    assert pairs == {static.index[sym("A", "C1")]: static.index[sym("B", "C3")]}


# --------------------------------------------------------------------------- the arithmetic


def test_layout_rel_by_hand() -> None:
    lead = (10_000_000, 20_000_000, 0)
    poses = {0: lead, 1: (12_000_000, 21_000_000, 90_000), 2: (9_000_000, 18_000_000, 270_000)}
    plain = layout_rel(0, poses)
    assert plain == {0: (0, 0, 0), 1: (2_000_000, 1_000_000, 90_000), 2: (-1_000_000, -2_000_000, 270_000)}
    # a lead at 0 reflected across x: the lead frame turns half a turn, parts keep their reflected places
    mx = layout_rel(0, poses, mirror="x")
    for r in (1, 2):
        dx, dy = poses[r][0] - lead[0], poses[r][1] - lead[1]
        ex, ey = rotate((-dx, dy), -180_000)
        assert mx[r] == (ex, ey, ((180_000 - poses[r][2]) - 180_000) % 360_000)
    # a turn is never in rel (the lead's start rotation carries it), so rel is the same for any rot_deg
    assert layout_lead_rot(0) == 0
    assert layout_lead_rot(0, rot_deg=90) == 90_000
    assert layout_lead_rot(30_000, "x") == 150_000
    assert layout_lead_rot(30_000, "x", 90) == 240_000
    assert layout_lead_rot(30_000, "y", 270) == (330_000 + 270_000) % 360_000


# --------------------------------------------------------------------------- the run


def _scenario(tmp_path: Path, **lay: Any) -> tuple[MemoryBackend, Assembler, dict[str, str]]:
    src = FIXTURES["i2c-moisture-sensor"]
    board = tmp_path / src.name
    board.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = MemoryBackend.load(board)
    be.actor = ACTOR
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    doc = be.read_plan()
    assert doc is not None
    key = {fp.ref: fp.key for fp in be.static.footprints}

    def cl(cid: str, refs: list[str], **kw: Any) -> dict[str, Any]:
        return {
            "id": cid, "kind": "digital", "members": [{"id": key[r], "ref": r} for r in refs],
            "seed": {"id": key[refs[0]], "ref": refs[0]}, **kw,
        }  # fmt: skip

    # C1 and C2 stand as the source; C3 and C4 are their counterparts (reference number + 2), R2 has none
    lay = {"cluster": "src", "by": "offset", "offset": 2, **lay}
    doc["clusters"] = [
        cl("src", ["C1", "C2"], order=1),
        cl("dst", ["C3", "C4", "R2"], order=0, layout_from=lay),
    ]
    doc["progress"] = {}
    be.write_plan(model.normalize(doc, be.static))
    return be, asm, key


def _answer(asm: Assembler, answer: str = "accept") -> dict[str, Any]:
    card = asm.card()
    assert card["status"] == "ready", card
    index = 0 if answer == "choose" else None
    return asm.answer(card["step_id"], answer, index=index, source="person")


def _pose(be: MemoryBackend, key: str) -> tuple[int, int, int]:
    pl, r = be.placement, be.static.index[key]
    return int(pl.x[r]), int(pl.y[r]), int(pl.rot[r])


def _expect(
    be: MemoryBackend, key: dict[str, str], lay: dict[str, Any], src: dict[str, tuple[int, int, int]]
) -> tuple[dict[str, tuple[int, int, int]], int]:
    """Where the copy's parts stand, worked out by hand from the source poses ``src`` (C1 lead, C2): reflect
    across x (``x`` to ``-x``, rotation to ``180 - rotation``), turn by ``rot_deg`` with the board's own
    rotation (``core.geometry.rotate``), and put the lead C3 where it stands. ``rot_deg`` is the copy's start
    orientation: the stage may turn the copy further as one rigid piece, so that extra turn is read from the
    lead C3 and applied to the whole copy; it is returned with the poses, and each caller pins it to the value
    the deterministic stage gives today. Nothing here comes from ``layout_rel``."""
    (x1, y1, r1), (x2, y2, r2) = src["C1"], src["C2"]
    dx, dy = x2 - x1, y2 - y1
    if lay.get("mirror", "none") == "x":
        dx, r1, r2 = -dx, (180_000 - r1) % 360_000, (180_000 - r2) % 360_000
    start = lay.get("rot_deg", 0) * 1000
    x3, y3, r3 = _pose(be, key["C3"])
    extra = (r3 - r1 - start) % 360_000
    turn = start + extra
    ox, oy = rotate((dx, dy), turn)
    return {
        "C3": (x3, y3, (r1 + turn) % 360_000),
        "C4": (x3 + ox, y3 + oy, (r2 + turn) % 360_000),
    }, extra


def _src(be: MemoryBackend, key: dict[str, str]) -> dict[str, tuple[int, int, int]]:
    return {r: _pose(be, key[r]) for r in ("C1", "C2")}


def test_the_walk_waits_for_the_source_and_the_copy_keeps_the_source_shape(tmp_path: Path) -> None:
    be, asm, key = _scenario(tmp_path)
    # dst comes first in the plan order, but it takes its layout from src: src is staged first
    assert asm.card()["step_id"] == "st:src:1"
    _answer(asm)
    card = asm.card()
    assert card["step_id"] == "st:dst:1"
    assert "layout from" in card["note"]
    _answer(asm)
    want, extra = _expect(be, key, {}, _src(be, key))
    # rot_deg is the copy's start orientation (an open owner decision): on this board, with this seed, the
    # stage turns the whole copy half a turn further. If rot_deg becomes the final orientation, this is 0.
    assert extra == 180_000
    for ref, pose in want.items():
        assert _pose(be, key[ref]) == pose  # to the nm
    assert asm.card()["phase"] == "floor" or asm.card()["step_id"].startswith("st:")


def test_a_turned_and_mirrored_copy_keeps_its_shape_through_the_floor(tmp_path: Path) -> None:
    lay = {"rot_deg": 90, "mirror": "x"}
    be, asm, key = _scenario(tmp_path, **lay)
    _answer(asm)
    card = asm.card()
    assert card["step_id"] == "st:dst:1"
    src = _src(be, key)
    _answer(asm)  # dst staged with the transformed arrangement
    assert asm.card()  # the stage step ended
    want, extra = _expect(be, key, lay, src)
    # rot_deg 90 mirrored across x ends with no further turn: the copy stands as asked. This also tells
    # mirror x from mirror y (mirror x plus a half turn), which the shape check alone cannot.
    assert extra == 0
    for ref, pose in want.items():
        assert _pose(be, key[ref]) == pose  # a rigid copy: the lead turned with the rest
    assert card["local"]["hard"] == 0
    for _ in range(2):  # the two floors, one for each root
        card = asm.card()
        assert card["phase"] == "floor", card
        _answer(asm, "choose")
    # the floor moves the copy as one piece: its shape, seen from its lead, stays as worked out
    (x3, y3, r3), (x4, y4, r4) = _pose(be, key["C3"]), _pose(be, key["C4"])
    (w3x, w3y, w3r), (w4x, w4y, w4r) = want["C3"], want["C4"]
    shape = rotate((x4 - x3, y4 - y3), -r3)
    assert shape == rotate((w4x - w3x, w4y - w3y), -w3r)
    assert (r4 - r3) % 360_000 == (w4r - w3r) % 360_000
    doc = be.read_plan()
    assert doc is not None and doc["plan_hash"] == model.plan_hash(doc)


def test_a_waiting_child_holds_its_parent_back(tmp_path: Path) -> None:
    be, asm, key = _scenario(tmp_path)
    doc = be.read_plan()
    assert doc is not None

    def cl(cid: str, refs: list[str], **kw: Any) -> dict[str, Any]:
        return {
            "id": cid, "kind": "digital" if refs else "block",
            "members": [{"id": key[r], "ref": r} for r in refs],
            "seed": {"id": key[refs[0]], "ref": refs[0]} if refs else None, **kw,
        }  # fmt: skip

    # the copy sits inside a block, its source is a later root: the block waits with its child
    doc["clusters"] = [
        cl("blk", [], order=0),
        cl(
            "dst",
            ["C3", "C4", "R2"],
            parent="blk",
            layout_from={"cluster": "src", "by": "offset", "offset": 2},
        ),
        cl("src", ["C1", "C2"], order=1),
    ]
    doc["progress"] = {}
    be.write_plan(model.normalize(doc, be.static))
    assert asm.card()["step_id"] == "st:src:1"
    _answer(asm)
    assert asm.card()["step_id"] == "st:dst:1"
    _answer(asm)
    assert asm.card()["step_id"] == "st:blk:1"


def test_a_retry_stages_without_the_copy(tmp_path: Path) -> None:
    be, asm, key = _scenario(tmp_path)
    _answer(asm)
    _answer(asm, "retry")
    card = asm.card()
    assert card["step_id"] == "st:dst:2"
    assert "layout not kept" in card["note"]


def test_a_skipped_source_stages_the_copy_freely(tmp_path: Path) -> None:
    be, asm, key = _scenario(tmp_path)
    _answer(asm, "skip")  # src skipped
    card = asm.card()
    assert card["step_id"] == "st:dst:1"
    assert "layout source skipped" in card["note"]


def test_nothing_else_left_the_waiting_cluster_goes_anyway(tmp_path: Path) -> None:
    be, asm, key = _scenario(tmp_path)
    doc = be.read_plan()
    assert doc is not None
    doc["clusters"] = [c for c in doc["clusters"] if c["id"] != "src"]
    # the source is gone: the plan no longer loads with that layout_from; point it at a todo cluster instead
    doc["clusters"].append(
        {"id": "src", "kind": "digital", "members": [{"id": key["R1"], "ref": "R1"}],
         "seed": {"id": key["R1"], "ref": "R1"}, "status": "todo"}
    )  # fmt: skip
    be.write_plan(model.normalize(doc, be.static))
    out = asm.auto(40)
    assert out["stopped"] in ("done", "needs_person")


def test_a_staged_copy_does_not_wait_for_its_source() -> None:
    from types import SimpleNamespace

    from copperlint.assembling import _layout_waits

    def cl(cid: str, status: str, src: str | None) -> Any:
        return SimpleNamespace(
            id=cid, status=status, layout_from=SimpleNamespace(cluster=src) if src else None
        )

    clusters = {
        c.id: c
        for c in (cl("src", "todo", None), cl("todo_copy", "todo", "src"), cl("done_copy", "staged", "src"))
    }
    plan: Any = SimpleNamespace(cluster=clusters.get)
    assert _layout_waits(plan, clusters["todo_copy"]) is True
    assert _layout_waits(plan, clusters["done_copy"]) is False
    assert _layout_waits(plan, clusters["src"]) is False
