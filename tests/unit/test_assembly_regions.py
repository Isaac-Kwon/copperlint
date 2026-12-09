"""Staged assembly honours plan regions: a connector in a corner region and two in an edge band (the band set
on their block only, so the leaves inherit it) end inside them, with their courtyards; a block split or
dissolved on the way keeps its region; a region too small for its parts is said so, never placed outside."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, FIXTURES, copper_freed, stripped_text

from copperlint.assembling import Assembler, AssemblyError
from copperlint.solver.place.fence import clip_box
from copperlint.solver.place.geom import Shapes, outline_box

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.memory import MemoryBackend  # noqa: E402

# n0183to2k: outline box [100, 60, 160, 120] mm (board frame, y down)
CORNER = {"id": "tb_tl", "domain": "power", "polygon_mm": [[100, 60], [130, 60], [130, 80], [100, 80]]}
BAND = {"id": "rj_e", "domain": None, "edge_band": {"edge": "E", "depth_mm": 22}}


def _backend(tmp_path: Path) -> MemoryBackend:
    src = FIXTURES["n0183to2k"]
    out = tmp_path / src.name
    out.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    return MemoryBackend.load(out)


def _seeded(be: MemoryBackend) -> dict[str, str]:
    """Cluster id by seed reference (the proposal: J1 with D1 and D4, J4 with D2, J5 and J3 alone)."""
    out: dict[str, str] = {}
    for c in (be.read_plan() or {})["clusters"]:
        ref = (c.get("seed") or {}).get("ref")
        if isinstance(ref, str):
            out[ref] = str(c["id"])
    return out


def _regroup(asm: Assembler, ops: list[dict[str, Any]]) -> None:
    res = asm.propose(start=None, replace=False, ops=ops, expected=None, dry_run=False)
    assert res["written"] and all(r["ok"] for r in res["results"]), res["results"]


def _box_mm(be: MemoryBackend, ref: str) -> tuple[float, float, float, float]:
    snap = be.snapshot()
    r = next(i for i, fp in enumerate(snap.static.footprints) if fp.ref == ref)
    pl = snap.placement
    b = Shapes(snap.static).both(r, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r]))
    assert b is not None
    ox, oy = snap.static.origin
    return ((b[0] + ox) / 1e6, (b[1] + oy) / 1e6, (b[2] + ox) / 1e6, (b[3] + oy) / 1e6)


def test_connectors_end_inside_their_corner_and_edge_regions(tmp_path: Path) -> None:
    be = _backend(tmp_path)
    start_hard = be.snapshot().hard
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    ids = _seeded(be)
    _regroup(
        asm,
        [
            {"op": "set_region", "region": CORNER},
            {"op": "set_region", "region": BAND},
            {"op": "add", "id": "rj", "kind": "block", "children": [ids["J4"], ids["J5"]]},
            {"op": "set", "cluster": ids["J1"], "fields": {"region": "tb_tl"}},
            {"op": "set", "cluster": "rj", "fields": {"region": "rj_e"}},
        ],
    )
    doc = be.read_plan() or {}
    leaf = next(c for c in doc["clusters"] if c["id"] == ids["J4"])
    assert leaf["region"] is None  # inherited, not written
    res = asm.auto(400)
    assert res["stopped"] == "done", res
    assert res["rolled_back"] == 0
    assert be.snapshot().hard <= start_hard
    x0, y0, x1, y1 = _box_mm(be, "J1")
    assert 100 <= x0 and 60 <= y0 and x1 <= 130 and y1 <= 80, (x0, y0, x1, y1)
    for ref in ("J4", "J5"):
        x0, y0, x1, y1 = _box_mm(be, ref)
        assert 138 <= x0 and x1 <= 160 and 60 <= y0 and y1 <= 120, (ref, x0, y0, x1, y1)
    summary = asm.summary()["regions"]
    assert summary["outside"] == 0 and summary["parts"] >= 3, summary
    # the block's region held through a split, if the run split it: every leaf left is still in the band
    plan = asm._load(repair=False)  # pyright: ignore[reportPrivateUsage]
    assert plan is not None
    for c in plan.plan.clusters:
        if any(m.ref in ("J4", "J5", "D2") for m in c.members):
            assert plan.plan.region_of(c.id) == "rj_e"
    for ref in ("D1", "D4", "D2"):  # the other members of the regioned leaves keep to the regions too
        assert ref not in {w["ref"] for w in summary["worst"]}


def test_dissolving_a_regioned_block_keeps_its_children_and_own_members_in_the_region(tmp_path: Path) -> None:
    be = _backend(tmp_path)
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    ids = _seeded(be)
    _regroup(
        asm,
        [
            {"op": "set_region", "region": BAND},
            {"op": "move_members", "members": ["J3"], "to": None},  # its leaf, emptied, dissolves
            {"op": "add", "id": "rj", "kind": "block", "members": ["J3"], "children": [ids["J4"], ids["J5"]]},
            {"op": "set", "cluster": "rj", "fields": {"region": "rj_e"}},
        ],
    )
    ctx = asm._load(repair=False)  # pyright: ignore[reportPrivateUsage]
    assert ctx is not None
    rj = ctx.plan.cluster("rj")
    assert rj is not None
    after = asm._edit_structure(ctx, rj, "split", None)  # pyright: ignore[reportPrivateUsage]
    by = {c.id: c for c in after.plan.clusters}
    assert "rj" not in by
    for leaf in rj.children:
        assert by[leaf].parent is None and by[leaf].region == "rj_e"
    own = [c for c in after.plan.clusters if c.id.startswith("rj-own")]
    assert len(own) == 1 and [m.ref for m in own[0].members] == ["J3"]
    assert after.plan.region_of(own[0].id) == "rj_e"


def test_a_region_too_small_for_its_part_is_said_so_and_nothing_lands_outside(tmp_path: Path) -> None:
    """J5 (16 x 19 mm) in a 10 x 10 mm corner: the floor finds no site and says so, the leaf is skipped, and
    the fill leaves J5 where it is (beside the board) and waits for a person rather than place it outside."""
    be = _backend(tmp_path)
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    tiny = {"id": "tiny", "domain": None, "polygon_mm": [[150, 110], [160, 110], [160, 120], [150, 120]]}
    rj = _seeded(be)["J5"]
    _regroup(
        asm,
        [{"op": "set_region", "region": tiny}, {"op": "set", "cluster": rj, "fields": {"region": "tiny"}}],
    )
    notes: list[str] = []
    stopped = None
    for _ in range(400):
        card = asm.card()
        if card["status"] != "ready":
            break
        if card["step_id"].startswith(f"fl:{rj}"):
            notes.append(card["note"])
        res = asm.auto(1)
        if res["stopped"] not in ("max_steps", "done"):
            stopped = res["stopped"]
            break
    assert notes and all("no site inside region tiny" in n for n in notes), notes
    card = asm.card()
    assert stopped == "needs_person" and card["phase"] == "fill", (stopped, card)
    assert "no room in region tiny" in card["note"] and card["default"] == "accept"
    # every path sees it: the card, needs_person() (the daemon's event and the chat read it) and the answer
    assert card["needs_person"] is True and asm.needs_person()
    with pytest.raises(AssemblyError) as exc:
        asm.answer(card["step_id"], "accept", source="policy")
    assert exc.value.code == "needs_person"
    summary = asm.summary()["regions"]
    assert [w["ref"] for w in summary["worst"]] == ["J5"]
    x0, _, _, _ = _box_mm(be, "J5")
    assert x0 > 160  # still beside the board, not somewhere else on it
    assert asm.answer(card["step_id"], "accept", source="person")["result"] == "committed"
    assert _box_mm(be, "J5")[0] > 160


def _tabbed(be: MemoryBackend, ref: str) -> int:
    """Give ``ref`` an edge tab (4 x 3 mm, pointing out of the board); its row."""
    from dataclasses import replace

    r = next(i for i, fp in enumerate(be.static.footprints) if fp.ref == ref)
    tab = ((-2_000_000, 0), (-2_000_000, 3_000_000), (2_000_000, 3_000_000), (2_000_000, 0))
    fps = list(be.static.footprints)
    fps[r] = replace(fps[r], edge_tab=tab)
    be.static = replace(be.static, footprints=tuple(fps))
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    return r


def test_an_edge_part_no_step_moves_does_not_make_the_fill_wait(tmp_path: Path) -> None:
    """J3 (an edge tab) in a region away from every edge: the anchor step says no edge inside takes it. Its
    cluster skipped, J3 goes to the fill, which never moves an edge part: the fill does not call the region
    full for it (no answer could change it), and the summary still lists J3 outside."""
    be = _backend(tmp_path)
    _tabbed(be, "J3")
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    mid = {"id": "mid", "domain": None, "polygon_mm": [[120, 80], [140, 80], [140, 100], [120, 100]]}
    j3 = _seeded(be)["J3"]
    _regroup(
        asm, [{"op": "set_region", "region": mid}, {"op": "set", "cluster": j3, "fields": {"region": "mid"}}]
    )
    notes: list[str] = []
    stopped = None
    for _ in range(200):
        card = asm.card()
        if card["status"] != "ready":
            break
        notes.append(card["note"])
        if card["step_id"].startswith(f"st:{j3}:"):
            assert asm.answer(card["step_id"], "skip", source="person")["result"] == "skipped"
            continue
        stopped = asm.auto(1)["stopped"]
        if stopped not in ("max_steps", "done"):
            break
    assert stopped == "done", (stopped, notes[-1])
    assert any("J3: no board edge inside region mid" in n for n in notes)
    assert not any("no room in region" in n for n in notes)
    assert [w["ref"] for w in asm.summary()["regions"]["worst"]] == ["J3"]


def test_the_anchor_step_puts_an_edge_tab_on_the_edge_inside_its_region(tmp_path: Path) -> None:
    """An edge connector (here J3 given an edge tab) is snapped onto the board edge; with a region it goes on
    the edge inside the region (the bottom-left end), counted with what of it lies on the board."""
    be = _backend(tmp_path)
    r = _tabbed(be, "J3")
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    end = {"id": "pcie_bl", "domain": None, "polygon_mm": [[100, 105], [125, 105], [125, 120], [100, 120]]}
    _regroup(
        asm,
        [
            {"op": "set_region", "region": end},
            {"op": "set", "cluster": _seeded(be)["J3"], "fields": {"region": "pcie_bl"}},
        ],
    )
    card = asm.card()
    assert card["phase"] == "anchor"
    out = asm.answer(card["step_id"], "accept", source="policy")
    assert out["result"] == "committed"
    snap = be.snapshot()
    pl = snap.placement
    b = Shapes(snap.static).both(r, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r]))
    assert b is not None
    on = clip_box(b, outline_box(pl.outline))  # what of it lies on the board
    assert on is not None
    ox, oy = snap.static.origin
    x0, y0, x1, y1 = (on[0] + ox) / 1e6, (on[1] + oy) / 1e6, (on[2] + ox) / 1e6, (on[3] + oy) / 1e6
    assert 100 <= x0 and x1 <= 125 and 105 <= y0 and y1 <= 120, (x0, y0, x1, y1)
    assert "J3" not in {w["ref"] for w in asm.summary()["regions"]["worst"]}


def _placed(tmp_path: Path, *, routed: bool) -> MemoryBackend:
    """The placed fixture with U3 locked (routing dropped unless ``routed``: copper freezes its parts)."""
    from dataclasses import replace

    import numpy as np

    from copperlint.core.model import Routing

    src = FIXTURES["n0183to2k"]
    out = tmp_path / src.name
    out.write_text(src.read_text(encoding="utf-8"), encoding="utf-8", newline="")
    be = MemoryBackend.load(out)
    # fully routed, copper holds every part with a net and the run stops at once: free R1 to keep it going
    be.routing = copper_freed(be.static, be.placement, be.routing, "R1") if routed else Routing()
    lk = be.placement.locked.copy()
    lk[next(i for i, fp in enumerate(be.static.footprints) if fp.ref == "U3")] = True
    be.placement = replace(be.placement, locked=np.asarray(lk))
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    return be


# a zone around U3 that leaves out the west side, where its decaps would go by themselves
ZONE = {"id": "zone", "domain": None, "polygon_mm": [[149, 82], [160, 82], [160, 98], [149, 98]]}


def _zone_on_u3(be: MemoryBackend) -> Assembler:
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    _regroup(
        asm,
        [
            {"op": "set_region", "region": ZONE},
            {"op": "set", "cluster": _seeded(be)["U3"], "fields": {"region": "zone"}},
        ],
    )
    return asm


def test_a_pinned_seed_s_member_outside_the_region_is_brought_in(tmp_path: Path) -> None:
    """U3 locked inside the zone, its decap C5 placed 6.9 mm outside it: the cluster is built in place around
    the pinned seed, fenced, so the build moves C5 into the zone (no HARD rule sees it outside) and keeps C6
    in it (unfenced, the build puts C6 west of U3, out of the zone)."""
    be = _placed(tmp_path, routed=False)
    asm = _zone_on_u3(be)
    u3 = next(i for i, fp in enumerate(be.static.footprints) if fp.ref == "U3")
    start = be.snapshot().placement
    assert [w["ref"] for w in asm.summary()["regions"]["worst"]] == ["C5"]
    card = asm.card()
    assert card["step_id"].startswith("st:") and "built in place" in card["note"]
    res = asm.auto(1)
    assert res["committed"] == 1, res
    for ref in ("C5", "C6"):
        x0, y0, x1, y1 = _box_mm(be, ref)
        assert 149 <= x0 and x1 <= 160 and 82 <= y0 and y1 <= 98, (ref, x0, y0, x1, y1)
    pl = be.snapshot().placement
    assert _pose_of(pl, u3) == _pose_of(start, u3)  # the locked seed never moves
    assert asm.summary()["regions"]["outside"] == 0


def _to_stage(asm: Assembler, cid: str) -> dict[str, Any]:
    """Run the default policy up to the stage card of cluster ``cid`` (every seed its copper holds is pinned,
    so the roots go in plan order) and return that card."""
    for _ in range(100):
        card = asm.card()
        if card["status"] != "ready" or card["step_id"].startswith(f"st:{cid}:"):
            return card
        assert asm.auto(1)["stopped"] in ("max_steps", "done")
    raise AssertionError(f"no stage card of {cid}")


def test_a_member_its_copper_holds_outside_the_region_is_said_so(tmp_path: Path) -> None:
    """With the board's routing, C5 is held by its copper: the stage cannot move it and says it stays out."""
    be = _placed(tmp_path, routed=True)
    asm = _zone_on_u3(be)
    card = _to_stage(asm, _seeded(be)["U3"])
    assert "stays out of its region: C5 6.9 mm outside zone" in card["note"], card
    assert "C5" in card["copper_held"], card
    assert asm.auto(1)["committed"] == 1


def test_an_untrusted_stage_never_lifts_a_member_its_copper_holds(tmp_path: Path) -> None:
    """An untrusted placement stages every movable member fresh, but with the board's routing C5 is held by
    its copper (as in the trusted build above): the stage leaves it where it is, and locked U3 too."""
    be = _placed(tmp_path, routed=True)
    asm = _zone_on_u3(be)
    _regroup(asm, [{"op": "params", "params": {"placement": "untrusted"}}])
    c5, u3 = (next(i for i, fp in enumerate(be.static.footprints) if fp.ref == ref) for ref in ("C5", "U3"))
    start = be.snapshot().placement
    card = _to_stage(asm, _seeded(be)["U3"])
    assert card["step_id"].startswith("st:") and card["cluster"]["id"] == _seeded(be)["U3"], card
    assert "C5" in card["copper_held"], card
    assert asm.auto(1)["committed"] == 1
    pl = be.snapshot().placement
    assert _pose_of(pl, c5) == _pose_of(start, c5) and _pose_of(pl, u3) == _pose_of(start, u3)


def test_a_part_its_copper_holds_outside_the_region_does_not_make_the_fill_wait(tmp_path: Path) -> None:
    """U3's cluster skipped, its parts go to the fill; C5, held by its copper outside the zone, is a part the
    fill never moves, so the fill does not call the zone full for it (no answer could change it)."""
    be = _placed(tmp_path, routed=True)
    asm = _zone_on_u3(be)
    u3c = _seeded(be)["U3"]
    seen = False
    for _ in range(200):
        card = asm.card()
        if card["status"] != "ready":
            break
        if card["step_id"].startswith(f"st:{u3c}:"):
            assert asm.answer(card["step_id"], "skip", source="person")["result"] == "skipped"
            continue
        if card["phase"] == "fill":
            seen = True
            assert not card["needs_person"] and "no room in region" not in card["note"], card["note"]
            break
        assert asm.auto(1)["stopped"] in ("max_steps", "done")
    assert seen


def _pose_of(pl: Any, r: int) -> tuple[int, int, int]:
    return (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]))


def test_merging_a_regioned_group_into_another_says_which_parts_leave_the_region(tmp_path: Path) -> None:
    be = _backend(tmp_path)
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    ids = _seeded(be)
    _regroup(
        asm,
        [
            {"op": "set_region", "region": CORNER},
            {"op": "set", "cluster": ids["J1"], "fields": {"region": "tb_tl"}},
        ],
    )
    for _ in range(40):
        card = asm.card()
        if card["step_id"].startswith(f"st:{ids['J1']}:"):
            break
        asm.auto(1)
    todo = [
        c["id"] for c in (be.read_plan() or {})["clusters"] if c["status"] == "todo" and c["id"] != ids["J1"]
    ]
    assert todo
    out = asm.answer(card["step_id"], "merge_into", into=todo[0], source="person")
    assert out["result"] == "edited"
    assert out.get("region_lost") == ["D1", "D4", "J1"], out


def test_two_edge_tabs_in_one_region_get_two_sites(tmp_path: Path) -> None:
    """J4 and J5 (both given edge tabs) held by one corner region: the anchor step puts them on two edge
    sites inside it that do not overlap, rather than both on the one nearest site."""
    from copperlint.solver.place.geom import boxes_overlap

    be = _backend(tmp_path)
    rows = [_tabbed(be, "J4"), _tabbed(be, "J5")]
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[FAST_PARAMS], expected=None, dry_run=False)
    end = {"id": "pcie_bl", "domain": None, "polygon_mm": [[100, 105], [125, 105], [125, 120], [100, 120]]}
    ids = _seeded(be)
    _regroup(
        asm,
        [
            {"op": "set_region", "region": end},
            *({"op": "set", "cluster": ids[ref], "fields": {"region": "pcie_bl"}} for ref in ("J4", "J5")),
        ],
    )
    card = asm.card()
    assert card["phase"] == "anchor"
    assert asm.answer(card["step_id"], "accept", source="policy")["result"] == "committed"
    snap = be.snapshot()
    pl = snap.placement
    shapes = Shapes(snap.static)
    boxes = [shapes.both(r, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r])) for r in rows]
    assert boxes[0] is not None and boxes[1] is not None
    assert not boxes_overlap(boxes[0], boxes[1])
    worst = {w["ref"] for w in asm.summary()["regions"]["worst"]}
    assert not worst & {"J4", "J5"}, worst


def test_the_fill_and_refine_runs_are_fenced(tmp_path: Path) -> None:
    """The whole-board runs of the fill and the refine (``_scoped_place``) fence every part a region holds:
    C5, outside the zone of its group, is brought in, and nothing a region holds ends outside it."""
    be = _placed(tmp_path, routed=False)
    asm = _zone_on_u3(be)
    ctx = asm._load(repair=False)  # pyright: ignore[reportPrivateUsage]
    assert ctx is not None
    keys = [fp.key for fp in ctx.snap.static.footprints]
    res, new_hard = asm._scoped_place(  # pyright: ignore[reportPrivateUsage]
        ctx, mode="improve", scope=keys, tethers=(), budget=20_000, cap_s=30.0, seed=1
    )
    assert new_hard == 0
    assert asm._outside(ctx, res.placement) == {}  # pyright: ignore[reportPrivateUsage]
    c5 = next(i for i, fp in enumerate(ctx.snap.static.footprints) if fp.ref == "C5")
    assert c5 in res.moved
