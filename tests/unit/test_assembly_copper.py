"""The staged assembly never moves a part its copper holds (a track or arc end, or a via, on one of its pads:
the placer's ``routed_copper`` rule), on any path: anchor, stage (in place, beside, fresh), floor, fill,
refine with its whole-board repair from a lifted start, the region fences, and the commit itself. The card
and the summary name such parts, so a person sees why they stay."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, FIXTURES, copper_freed, stripped_text

from copperlint.assembling import Assembler, AssemblyError
from copperlint.core.geometry import pad_center_on_board
from copperlint.core.model import Routing, Track
from copperlint.solver.place.constraints import copper_attached

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.assembly.memory import MemoryBackend  # noqa: E402

Pose = tuple[int, int, int]


FREED = {"n0183to2k": "R1", "i2c-moisture-sensor": "R9"}
"""Both fixtures are fully routed: copper holds every part with a net, so the run would stop at once
(``copper``). The tests remove the tracks on one part's pads, leaving a part the run may move."""


def _routed(name: str, intent: dict[str, Any] | None = None, *, free: bool = True) -> MemoryBackend:
    """The fixture as found, with its routing (less the copper on the ``FREED`` part's pads)."""
    be = MemoryBackend.load(FIXTURES[name], None, intent)
    if free:
        be.routing = copper_freed(be.static, be.placement, be.routing, FREED[name])
        be._snap = None  # pyright: ignore[reportPrivateUsage]
    return be


def _start(
    be: MemoryBackend, placement: str = "trusted", ops: list[dict[str, Any]] | None = None
) -> Assembler:
    asm = Assembler(be)
    params = {**FAST_PARAMS, "params": {**FAST_PARAMS["params"], "placement": placement}}
    res = asm.propose(
        start="proposal", replace=False, ops=[params, *(ops or [])], expected=None, dry_run=False
    )
    assert res["written"]
    return asm


def _copper(be: MemoryBackend) -> list[int]:
    return sorted(copper_attached(be.static, be.placement, be.routing))


def _poses(be: MemoryBackend, rows: list[int]) -> dict[int, Pose]:
    pl = be.placement
    return {r: (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r])) for r in rows}


def _moved(be: MemoryBackend, before: dict[int, Pose]) -> list[str]:
    after = _poses(be, list(before))
    return [be.static.footprints[r].ref for r in before if after[r] != before[r]]


def _row(be: MemoryBackend, ref: str) -> int:
    return next(i for i, fp in enumerate(be.static.footprints) if fp.ref == ref)


def _walk(asm: Assembler, stop: Any, limit: int = 300) -> dict[str, Any]:
    """Run the default policy one step at a time until ``stop(card)`` holds; that card."""
    for _ in range(limit):
        card = asm.card()
        if card["status"] != "ready" or stop(card):
            return card
        assert asm.auto(1)["stopped"] in ("max_steps", "done")
    raise AssertionError("the walk did not reach the card")


def _skip_to(asm: Assembler, phase: str) -> dict[str, Any]:
    """Answer skip to every step (as a person) up to the first card of ``phase``."""
    for _ in range(300):
        card = asm.card()
        if card["status"] != "ready" or card["phase"] == phase:
            return card
        assert asm.answer(card["step_id"], "skip", source="person")["result"] == "skipped"
    raise AssertionError(f"no {phase} card")


@pytest.mark.parametrize("placement", ["trusted", "untrusted"])
@pytest.mark.parametrize("name", ["i2c-moisture-sensor", "n0183to2k"])
def test_a_full_run_leaves_every_part_its_copper_holds(name: str, placement: str) -> None:
    """The routed fixtures (one part freed): a full run with the default policy moves none of the parts their
    copper holds (21 of 24 on the sensor, 36 of 41 on n0183to2k), and the summary names them."""
    be = _routed(name)
    cu = _copper(be)
    assert len(cu) >= 20
    before = _poses(be, cu)
    asm = _start(be, placement)
    res = asm.auto(400)
    assert res["stopped"] == "done", res
    assert _moved(be, before) == []
    held = asm.summary()["copper_held"]
    assert held["parts"] == len(cu) and len(held["refs"]) == 10


def test_the_anchor_step_leaves_an_anchored_part_its_copper_holds() -> None:
    """J3 (held by its copper) and H1 (a mounting hole, no copper) anchored elsewhere: the anchor step puts H1
    on its anchor, leaves J3 where it is and names it on the card."""
    anchors = [
        {"id": "A_J3", "status": "approved", "by": "human", "component": "J3", "at_mm": [130, 90]},
        {"id": "A_H1", "status": "approved", "by": "human", "component": "H1", "at_mm": [130, 100]},
    ]
    be = _routed("n0183to2k", {"anchors": anchors})
    j3, h1 = _row(be, "J3"), _row(be, "H1")
    assert j3 in _copper(be) and h1 not in _copper(be)
    before = _poses(be, [j3, h1])
    asm = _start(be)
    card = asm.card()
    assert card["phase"] == "anchor", card
    assert asm.answer(card["step_id"], "accept", source="policy")["result"] == "committed"
    assert _moved(be, before) == ["H1"]
    assert card.get("copper_held") == ["J3"], card
    assert "J3: anchor A_J3 not applied, its tracks hold it" in card["note"], card


def test_a_stage_in_place_leaves_copper_members_out_of_the_body_and_the_floor_leaves_them() -> None:
    """The sensor as found (trusted): a leaf is built in place around its seed; the members their copper holds
    stay out of the staged body, so placing the body on the floor leaves them where they are."""
    be = _routed("i2c-moisture-sensor")
    cu = _copper(be)
    before = _poses(be, cu)
    asm = _start(be)
    stage = _walk(asm, lambda c: c["phase"] == "stage" and c["cluster"]["parts"] >= 2)
    cid = stage["cluster"]["id"]
    assert asm.answer(stage["step_id"], "accept", source="policy")["result"] == "committed"
    body = (be.read_plan() or {})["progress"]["bodies"][cid]
    floor = _walk(asm, lambda c: c["phase"] == "floor")
    _walk(asm, lambda c: c["phase"] in ("fill", "refine"))
    assert _moved(be, before) == []
    keys = {be.static.footprints[r].key for r in cu}
    assert not (set(body["rel"]) - {body["lead"]}) & keys, body
    assert stage.get("copper_held") and floor.get("copper_held"), (stage, floor)


def _stripped_with_track_on(tmp_path: Path, ref: str) -> MemoryBackend:
    """n0183to2k with every part beside the board and one short track starting on ``ref``'s first pad."""
    src = FIXTURES["n0183to2k"]
    path = tmp_path / src.name
    path.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = MemoryBackend.load(path)
    r = _row(be, ref)
    pl = be.placement
    pad = be.static.footprints[r].pads[0]
    x, y = (
        int(v) for v in pad_center_on_board(pad, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r]))
    )
    layer = "B.Cu" if int(pl.side[r]) else "F.Cu"  # the pad's own copper layer
    be.routing = Routing(tracks=(Track((x, y), (x + 1_000_000, y), 250_000, layer, pad.net),))
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    return be


def test_a_stage_beside_leaves_a_member_its_copper_holds(tmp_path: Path) -> None:
    """Every part beside the board (trusted), one track on C5's pad: U3's leaf is staged beside the board,
    but C5, held by its copper, stays where it is, out of the body, and the card says so."""
    be = _stripped_with_track_on(tmp_path, "C5")
    c5 = _row(be, "C5")
    assert _copper(be) == [c5]
    before = _poses(be, [c5])
    asm = _start(be)
    card = _walk(asm, lambda c: c["phase"] == "stage" and "C5" in [m[0] for m in c["cluster"]["members"]])
    cid = card["cluster"]["id"]
    assert asm.answer(card["step_id"], "accept", source="policy")["result"] == "committed"
    assert _moved(be, before) == []
    assert be.static.footprints[c5].key not in (be.read_plan() or {})["progress"]["bodies"][cid]["rel"]
    assert card.get("copper_held") == ["C5"], card


def test_the_floor_never_moves_a_body_whose_lead_its_copper_holds() -> None:
    """The sensor as found, untrusted: a leaf is staged fresh beside the board around a seed its copper holds;
    the floor puts the body back around the seed where it stands instead of moving the seed."""
    be = _routed("i2c-moisture-sensor")
    cu = _copper(be)
    before = _poses(be, cu)
    asm = _start(be, "untrusted")
    floors: list[dict[str, Any]] = []
    for _ in range(300):
        card = asm.card()
        if card["status"] != "ready" or card["phase"] in ("fill", "refine"):
            break
        if card["phase"] == "floor":
            floors.append(card)
        assert asm.auto(1)["stopped"] in ("max_steps", "done")
        assert _moved(be, before) == [], card["step_id"]
    assert len(floors) >= 2 and all(c.get("copper_held") for c in floors)


def test_the_fill_names_and_leaves_the_loose_parts_their_copper_holds() -> None:
    """Every cluster skipped, the sensor's parts go to the fill: the card names those their copper holds and
    the fill leaves them where they are."""
    be = _routed("i2c-moisture-sensor")
    cu = _copper(be)
    before = _poses(be, cu)
    asm = _start(be)
    card = _skip_to(asm, "fill")
    assert card["phase"] == "fill", card
    assert asm.answer(card["step_id"], "accept", source="policy")["result"] == "committed"
    assert _moved(be, before) == []
    assert len(card.get("copper_held", ())) == 12  # the first 12 of 22


def test_the_refine_repair_from_a_lifted_start_leaves_parts_their_copper_holds() -> None:
    """The sensor as found has HARD findings (VIA-IN-PAD) among parts their copper holds, so the refine tries
    its repairs, the last one a scratch run with every movable part lifted off the board: the parts their
    copper holds are never lifted, and the card names them."""
    be = _routed("i2c-moisture-sensor")
    cu = _copper(be)
    assert be.snapshot().hard > 0
    before = _poses(be, cu)
    asm = _start(be)
    card = _skip_to(asm, "fill")
    assert asm.answer(card["step_id"], "skip", source="person")["result"] == "skipped"
    card = asm.card()
    assert card["phase"] == "refine", card
    prep = asm._prep  # pyright: ignore[reportPrivateUsage]
    assert prep is not None
    assert not set(prep.poses) & set(cu), sorted(prep.poses)
    assert asm.answer(card["step_id"], "accept", source="policy")["result"] == "committed"
    assert _moved(be, before) == []
    assert card.get("copper_held"), card


def test_a_fence_never_pulls_a_part_its_copper_holds_into_its_region() -> None:
    """C1, held by its copper, lies outside the region its leaf names: no step brings it in (the fence of a
    run from a lifted start would see it as a stray to move); the summary lists it outside and as copper."""
    be = _routed("i2c-moisture-sensor")
    c1 = _row(be, "C1")
    assert c1 in _copper(be)
    before = _poses(be, _copper(be))
    asm = _start(be)
    leaf = next(
        c["id"] for c in (be.read_plan() or {})["clusters"] if any(m.get("ref") == "C1" for m in c["members"])
    )
    corner = {"id": "far", "domain": None, "polygon_mm": _far_corner(be, c1)}
    ops = [
        {"op": "set_region", "region": corner},
        {"op": "set", "cluster": leaf, "fields": {"region": "far"}},
    ]
    res = asm.propose(start=None, replace=False, expected=None, dry_run=False, ops=ops)
    assert all(r["ok"] for r in res["results"]), res["results"]
    assert "C1" in {w["ref"] for w in asm.summary()["regions"]["worst"]}
    out = asm.auto(400)
    assert out["stopped"] in ("done", "needs_person"), out
    if out["stopped"] == "needs_person":  # the fill waits: what fits is placed, the rest stays
        card = asm.card()
        assert asm.answer(card["step_id"], "accept", source="person")["result"] == "committed"
        assert asm.auto(400)["stopped"] == "done"
    assert _moved(be, before) == []
    summary = asm.summary()
    assert "C1" in {w["ref"] for w in summary["regions"]["worst"]}
    assert summary["copper_held"]["parts"] == len(before)


def _far_corner(be: MemoryBackend, row: int) -> list[list[float]]:
    """A 6 x 6 mm square in the outline box corner farthest from ``row`` (mm, file frame)."""
    from copperlint.solver.place.geom import outline_box

    x0, y0, x1, y1 = outline_box(be.placement.outline)
    ox, oy = be.static.origin
    x, y = int(be.placement.x[row]), int(be.placement.y[row])
    cx = x0 if x > (x0 + x1) // 2 else x1 - 6_000_000
    cy = y0 if y > (y0 + y1) // 2 else y1 - 6_000_000
    pts = [(cx, cy), (cx + 6_000_000, cy), (cx + 6_000_000, cy + 6_000_000), (cx, cy + 6_000_000)]
    return [[(px + ox) / 1e6, (py + oy) / 1e6] for px, py in pts]


def test_the_commit_never_moves_a_part_its_copper_holds() -> None:
    """A floor candidate that names a member its copper holds at another pose (as a stored body from before
    could): the commit leaves the part where it is."""
    be = _routed("n0183to2k")
    asm = _start(be)
    card = _walk(asm, lambda c: c["phase"] == "floor")
    prep = asm._prep  # pyright: ignore[reportPrivateUsage]
    assert prep is not None and prep.candidates
    cu = [r for r in _copper(be) if r not in prep.candidates[0].poses] or _copper(be)
    r = cu[0]
    before = _poses(be, [r])
    c0 = prep.candidates[0]
    x, y, rot = before[r]
    prep.candidates = (replace(c0, poses={**c0.poses, r: (x + 5_000_000, y, rot)}), *prep.candidates[1:])
    assert asm.answer(card["step_id"], "choose", index=0, source="policy")["result"] == "committed"
    assert _moved(be, before) == []


@pytest.mark.parametrize("name", ["i2c-moisture-sensor", "n0183to2k"])
def test_a_board_its_copper_holds_whole_stops_with_copper(name: str) -> None:
    """The fixtures as found are fully routed: copper holds every part with a net (the rest are holes and
    logos). The run has nothing to move, so the card is blocked with ``copper`` and a plain note instead of
    walking empty steps to done; ``auto`` stops with ``copper``, a step answer is refused, nothing moves."""
    be = _routed(name, free=False)
    cu = _copper(be)
    before = _poses(be, list(range(be.placement.n)))
    asm = _start(be)
    card = asm.card()
    assert card["status"] == "blocked" and card["blocked"] == "copper", card
    n = len(cu)
    assert card["note"] == (
        f"{n} parts stay where their tracks hold them; remove those tracks in KiCad to let them move"
    )
    assert card["copper_held"] == sorted(be.static.footprints[r].ref for r in cu)[:12]
    res = asm.auto(400)
    assert res["stopped"] == "copper" and res["steps"] == 0, res
    assert asm.summary()["blocked"] == "copper"
    with pytest.raises(AssemblyError) as exc:
        asm.answer("st:x:1", "accept", source="policy")
    assert "blocked: copper" in exc.value.message
    assert _moved(be, before) == []


def test_an_anchor_step_runs_before_the_copper_stop() -> None:
    """Fully routed, with mounting hole H1 anchored elsewhere: the anchor step still puts H1 on its anchor
    (it has no copper), then the run stops with ``copper``."""
    anchors = [{"id": "A_H1", "status": "approved", "by": "human", "component": "H1", "at_mm": [130, 100]}]
    be = _routed("n0183to2k", {"anchors": anchors}, free=False)
    asm = _start(be)
    card = asm.card()
    assert card["phase"] == "anchor" and card["status"] == "ready", card
    res = asm.auto(400)
    assert res["stopped"] == "copper" and res["committed"] == 1, res


def _stripped(tmp_path: Path) -> MemoryBackend:
    src = FIXTURES["n0183to2k"]
    path = tmp_path / src.name
    path.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    return MemoryBackend.load(path)


def test_stray_copper_on_the_board_never_holds_a_part_placed_over_it(tmp_path: Path) -> None:
    """Every part beside the board and a grid of stray stubs on it (no net, or a net no pad has): the run
    places parts over them, and none becomes held by that copper (it would be frozen for every later step)."""
    from copperlint.solver.place.geom import outline_box

    be = _stripped(tmp_path)
    x0, y0, x1, y1 = outline_box(be.placement.outline)
    step = 2_000_000
    stubs: list[Track] = []
    for k, y in enumerate(range(y0 + step, y1, step)):
        for j, x in enumerate(range(x0 + step, x1, step)):
            net = None if (j + k) % 2 else "stray"
            layer = "F.Cu" if j % 2 else "B.Cu"
            stubs.append(Track((x, y), (x + 300_000, y), 200_000, layer, net))
    be.routing = Routing(tracks=tuple(stubs))
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    asm = _start(be)
    res = asm.auto(400)
    assert res["stopped"] == "done", res
    assert res["committed"] >= 10
    assert _copper(be) == [] and "copper_held" not in asm.summary()


def test_another_net_s_copper_never_holds_a_part_placed_over_it(tmp_path: Path) -> None:
    """Every part beside the board except U3, back at its pose with a +5V stub on its pad (on the pad's
    layer): U3 is held and stays, the run places the rest around it, and no other part becomes held (before,
    the floor put J1's GND through-hole pad over the +5V stub and J1 was frozen for every later step)."""
    src = MemoryBackend.load(FIXTURES["n0183to2k"])
    be = _stripped(tmp_path)
    u3 = _row(be, "U3")
    pl = be.placement
    x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
    x[u3], y[u3], rot[u3] = src.placement.x[u3], src.placement.y[u3], src.placement.rot[u3]
    be.placement = replace(pl, x=x, y=y, rot=rot)
    pl = be.placement
    pad = be.static.footprints[u3].pads[0]
    px, py = (
        int(v)
        for v in pad_center_on_board(pad, int(pl.x[u3]), int(pl.y[u3]), int(pl.rot[u3]), int(pl.side[u3]))
    )
    layer = "B.Cu" if int(pl.side[u3]) else "F.Cu"
    be.routing = Routing(tracks=(Track((px, py), (px + 200_000, py), 200_000, layer, pad.net),))
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    assert _copper(be) == [u3]
    before = _poses(be, [u3])
    asm = _start(be, "untrusted")
    for _ in range(300):
        card = asm.card()
        if card["status"] != "ready":
            break
        assert asm.auto(1)["stopped"] in ("max_steps", "done")
        assert _copper(be) == [u3], card["step_id"]
    assert asm.card()["status"] == "done"
    assert _moved(be, before) == []


def test_a_part_the_run_put_onto_copper_of_its_nets_is_not_held_but_a_track_drawn_to_it_holds_it() -> None:
    """n0183to2k with R9's tracks removed: the fill puts R9's pads onto J6's track ends of the same nets. The
    run made that contact, so the copper does not hold R9 (before, the run was left blocked on ``copper``
    before the refine); the parts held at the start stay held and never move. A track a person then draws to
    R9's pad holds it again: copper then holds every part, so the run stops with ``copper``, moving
    nothing."""
    be = _routed("n0183to2k", free=False)
    be.routing = copper_freed(be.static, be.placement, be.routing, "R9")
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    r9 = _row(be, "R9")
    cu = _copper(be)
    assert r9 not in cu
    before = _poses(be, cu)
    asm = _start(be)
    card = _walk(asm, lambda c: c["phase"] == "refine")
    assert card["status"] == "ready" and card["phase"] == "refine", card
    assert r9 in _copper(be), "the fill no longer puts R9 onto copper: pick another case"
    assert "R9" not in card.get("copper_held", []), card
    assert asm.summary()["copper_held"]["parts"] == len(cu)
    assert _moved(be, before) == []
    doc = be.read_plan() or {}
    on = doc["progress"]["on_copper"]
    assert list(on) == [be.static.footprints[r9].key], on
    # moved by hand (1 nm, still on the same copper), R9 is held: the record is for the pose the run committed
    from copperlint.assembling import _run_copper  # pyright: ignore[reportPrivateUsage]

    snap = replace(be.snapshot(), run_copper=_run_copper(doc))
    assert r9 not in snap.copper_held
    nudged = be.placement.x.copy()
    nudged[r9] += 1
    snap = replace(snap, placement=replace(be.placement, x=nudged))
    assert r9 in snap.copper_held
    # a person draws a track from R9's first pad: R9 is held again
    pl = be.placement
    pad = be.static.footprints[r9].pads[0]
    x, y = (
        int(v)
        for v in pad_center_on_board(pad, int(pl.x[r9]), int(pl.y[r9]), int(pl.rot[r9]), int(pl.side[r9]))
    )
    layer = "B.Cu" if int(pl.side[r9]) else "F.Cu"
    drawn = Track((x, y), (x + 1_000_000, y), 250_000, layer, pad.net)
    be.routing = replace(be.routing, tracks=(*be.routing.tracks, drawn))
    be._snap = None  # pyright: ignore[reportPrivateUsage]
    assert asm.summary()["copper_held"]["parts"] == len(cu) + 1
    held = _poses(be, [*cu, r9])
    # R9 was the one part copper did not hold: now it holds every part, so the run stops
    card = asm.card()
    assert card["status"] == "blocked" and card["blocked"] == "copper", card
    assert card["note"].startswith(f"{len(cu) + 1} parts stay where their tracks hold them"), card
    assert asm.auto(10)["stopped"] == "copper"
    assert _moved(be, held) == []


def test_a_track_drawn_while_a_card_waits_gives_a_new_card_id_and_refuses_the_old_one(tmp_path: Path) -> None:
    """The card id is keyed by the board state, whose hash covers the routing: a track drawn on a member of
    the waiting step (the part is now held by its copper) gives the same step a new card id. An answer to the
    card from before the track is refused as stale; the new card names the part, and its answer leaves it."""
    from copperlint.assemble_cli import OfflineBackend

    src = FIXTURES["n0183to2k"]
    path = tmp_path / src.name
    path.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    be = OfflineBackend(path, tmp_path / "out" / "assembly.yaml", None, None)
    asm = Assembler(be)
    params = {**FAST_PARAMS, "params": {**FAST_PARAMS["params"], "placement": "trusted"}}
    assert asm.propose(start="proposal", replace=False, ops=[params], expected=None, dry_run=False)["written"]
    old = _walk(asm, lambda c: c["phase"] == "stage" and "C5" in [m[0] for m in c["cluster"]["members"]])
    assert "C5" not in old.get("copper_held", [])
    r = next(i for i, fp in enumerate(be.static.footprints) if fp.ref == "C5")
    pl = be.placement
    pad = be.static.footprints[r].pads[0]
    x, y = (
        int(v) for v in pad_center_on_board(pad, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r]))
    )
    layer = "B.Cu" if int(pl.side[r]) else "F.Cu"  # the pad's own copper layer
    be.routing = Routing(tracks=(Track((x, y), (x + 1_000_000, y), 250_000, layer, pad.net),))
    be._report = None  # pyright: ignore[reportPrivateUsage]
    new = asm.card()
    assert new["step_id"] == old["step_id"] and new["card_id"] != old["card_id"]
    assert new.get("copper_held") == ["C5"], new
    with pytest.raises(AssemblyError) as err:
        asm.answer(old["step_id"], "accept", source="person", expected_card=old["card_id"])
    assert err.value.code == "stale_state" and err.value.details == {"current_card": new["card_id"]}
    before = {r: (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]))}
    out = asm.answer(new["step_id"], "accept", source="person", expected_card=new["card_id"])
    assert out["result"] == "committed", out
    after = be.placement
    assert {r: (int(after.x[r]), int(after.y[r]), int(after.rot[r]))} == before
