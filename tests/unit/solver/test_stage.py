"""Sub-board frame and cluster staging."""

from __future__ import annotations

import random
from dataclasses import replace
from typing import Any

import numpy as np
import pytest
from assemble_helpers import FAB, RULESET, fixture_board, ic_cluster
from hard_boards import MM
from place_boards import synth

from copperlint.pipeline import load_intent
from copperlint.rules.engine import lint
from copperlint.solver.assemble import stage
from copperlint.solver.assemble.body import ChildBody, make_rel
from copperlint.solver.assemble.stage import NoStagingSpace, StageRequest, stage_cluster
from copperlint.solver.assemble.subboard import local_lint, strip_frozen_intent, sub_board
from copperlint.solver.place import PlaceConfig, place
from copperlint.solver.place.geom import Shapes, boxes_overlap, outline_box
from copperlint.solver.place.objective import Objective

GLOBAL_RULES = {
    "AREA",
    "CROSS",
    "HPWL",
    "SIDE",
    "VIA-IN-PAD",
    "ESD-RETURN",
    "ESD-FIRST",
    "PLACE-SPREAD",
    "PROX-PLANE-HOME",  # the nearest IC of a rail may lie outside the cluster
}
"""Board-wide, net-wide or routing rules: their findings depend on parts or copper outside the cluster."""


def _ids(body: dict, keys: set[str], skip: set[str]) -> set[tuple[str, tuple[str, ...], str | None]]:  # type: ignore[type-arg]
    return {
        (v["rule"], tuple(v["ids"]), v.get("discriminator"))
        for v in body["violations"]
        if v["rule"] not in skip and v["ids"] and set(v["ids"]) <= keys
    }


@pytest.mark.parametrize("name", ["n0183to2k/n0183to2k", "i2c-moisture-sensor/i2c-moist-sensor", None])
def test_cluster_local_lint_equals_full_findings_of_members(name: str | None) -> None:
    if name is None:
        static, pl, rt, facts = synth(30, 7)
    else:
        static, pl, rt, facts = fixture_board(name)
    intent = load_intent(None)
    full = lint(static, pl, rt, intent, FAB, RULESET, facts=facts)["body"]
    n = len(static.footprints)
    rng = random.Random(11)
    box = outline_box(pl.outline)
    compared = 0
    for _ in range(20):
        rows = sorted(rng.sample(range(n), min(n, rng.randint(3, 10))))
        keys = {static.footprints[r].key for r in rows}
        sb = sub_board(static, pl, facts, rows, box)
        sub = lint(
            sb.static, sb.placement, sb.routing, strip_frozen_intent(intent), FAB, RULESET, facts=sb.facts
        )["body"]
        skip = GLOBAL_RULES | {"HARD-ANCHOR", "HARD-EDGE-TAB", "HARD-KEEPOUT"}
        want = _ids(full, keys, skip)
        assert _ids(sub, keys, skip) == want
        compared += len(want)
    if name is None:
        assert compared > 0


def test_sub_board_cuts_nets_and_keeps_net_kinds() -> None:
    static, pl, rt, facts = synth(20, 2)
    rows = [0, 1, 2]
    sb = sub_board(static, pl, facts, rows, (0, 0, 10 * MM, 10 * MM))
    assert [fp.key for fp in sb.static.footprints] == [static.footprints[r].key for r in rows]
    count: dict[str, int] = {}
    for fp in sb.static.footprints:
        for p in fp.pads:
            if p.net:
                count[p.net] = count.get(p.net, 0) + 1
    assert all(c >= 2 for c in count.values())
    assert sb.static.nets == static.nets
    assert not sb.static.rule_areas
    assert {c["id"] for c in sb.facts["components"]} == {fp.key for fp in sb.static.footprints}


def test_a_part_whose_nets_all_leave_the_cluster_still_counts_its_overlaps() -> None:
    """Cutting the nets must not leave a part with no net at all: it would read as a marker, which
    HARD-OVERLAP exempts, and a stage would pass a body whose parts overlap on the board."""
    static, pl, rt, facts = synth(30, 7)
    nets = [{p.net for p in fp.pads if p.net} for fp in static.footprints]
    a, b = next(
        (i, j)
        for i in range(len(nets))
        for j in range(i + 1, len(nets))
        if nets[i] and nets[j] and not nets[i] & nets[j] and static.footprints[i].courtyard_mount
        and static.footprints[j].courtyard_mount
    )  # fmt: skip
    x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
    x[b], y[b], rot[b] = x[a], y[a], rot[a]
    side = pl.side.copy()
    side[b] = side[a]
    stacked = replace(pl, x=x, y=y, rot=rot, side=side)
    intent = load_intent(None)
    keys = {static.footprints[a].key, static.footprints[b].key}

    def overlaps(body: dict) -> set[tuple[str, ...]]:  # type: ignore[type-arg]
        return {
            tuple(v["ids"])
            for v in body["violations"]
            if v["rule"] == "HARD-OVERLAP" and set(v["ids"]) <= keys
        }

    full = overlaps(lint(static, stacked, rt, intent, FAB, RULESET, facts=facts)["body"])
    assert full
    sb = sub_board(static, stacked, facts, [a, b], outline_box(pl.outline))
    assert all(any(p.net for p in fp.pads) for fp in sb.static.footprints)
    sub = lint(sb.static, sb.placement, sb.routing, strip_frozen_intent(intent), FAB, RULESET, facts=sb.facts)
    assert overlaps(sub["body"]) == full


def test_a_cluster_packed_against_its_slot_is_improved_with_room_around_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster(6, 7)
    req = StageRequest(rows, ic, seed=1)
    res = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req)
    assert "improved with room around it" in res.notes
    assert res.local_key == (0, 0, 0.0)
    assert res.slot_box is not None
    assert not boxes_overlap(res.slot_box, outline_box(pl.outline))
    b, s = res.body_box, res.slot_box
    assert s[0] <= b[0] and s[1] <= b[1] and b[2] <= s[2] and b[3] <= s[3]
    assert stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req) == res
    # with no free area for the larger slot the first packing stands, a capacitor short of its pin
    find, calls = stage._find_slot, []  # pyright: ignore[reportPrivateUsage]

    def once(*args: Any) -> Any:
        calls.append(1)
        if len(calls) > 1:
            raise NoStagingSpace("full")
        return find(*args)

    monkeypatch.setattr(stage, "_find_slot", once)
    first = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req)
    assert set(first.local_by_rule) == {"PROX-DECAP"} and first.local_key > res.local_key


def test_stage_ic_decaps_and_crystal_beside_a_50mm_board() -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster()
    req = StageRequest(rows, ic, seed=1)
    res = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req)
    assert res.at == "beside"
    assert res.local_key[0] == 0 and res.local_key[1] == 0
    ob = outline_box(pl.outline)
    slot = res.slot_box
    assert slot is not None
    assert not boxes_overlap(slot, ob)
    shapes = Shapes(static)
    for r in range(len(static.footprints)):
        if r in rows:
            continue
        b = shapes.both(r, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r]))
        assert b is None or not boxes_overlap(slot, b)
    for r in rows:
        b = shapes.pads_placed(r, *res.poses[r], int(pl.side[r]))  # the outline rule judges pads
        assert b is not None and slot[0] <= b[0] and b[2] <= slot[2] and slot[1] <= b[1] and b[3] <= slot[3]
    # the same sub-board through the plain scratch placer: local PROX cost no worse
    sb = sub_board(static, pl, facts, rows, slot, strict=False)
    cfg = PlaceConfig(mode="scratch", seed=1, max_candidates=req.budget, drift_check="off")
    base = place(sb.static, sb.placement, sb.routing, strip_frozen_intent({}), FAB, RULESET, sb.facts, cfg)
    obj = Objective.create(sb.static, base.placement, sb.routing, {}, FAB, RULESET, sb.facts, PlaceConfig())
    _, by_rule = local_lint(obj, [static.footprints[r].key for r in rows])
    for rule in ("PROX-DECAP", "PROX-CRIT"):
        assert res.local_by_rule.get(rule, (0, 0, 0.0))[2] <= by_rule.get(rule, (0, 0, 0.0))[2] + 1e-9
    # deterministic per seed
    again = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req)
    assert dict(again.poses) == dict(res.poses) and again.local_key == res.local_key
    other = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, replace(req, seed=2))
    assert other.local_key[0] == 0


def test_in_place_keeps_a_locked_seed_and_frozen_satellites() -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster()
    sat = [r for r in rows if r != ic]
    frozen_sat = sat[0]
    locked = np.zeros(pl.n, dtype=np.bool_)
    locked[ic] = True
    locked[frozen_sat] = True
    pl = replace(pl, locked=locked)
    res = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, StageRequest(rows, ic, seed=1))
    assert res.at == "in_place" and res.slot_box is None
    for r in (ic, frozen_sat):
        assert res.poses[r] == (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]))
    assert set(res.fixed_rows) == {ic, frozen_sat}
    moved = [r for r in sat if res.poses[r] != (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]))]
    assert moved
    # nothing outside the cluster moved: poses cover members only
    assert set(res.poses) == set(rows)


def test_held_seed_is_in_place_and_movable_seed_on_the_board_is_beside() -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster()
    held = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, StageRequest(rows, ic, frozen=(ic,)))
    assert held.at == "in_place" and held.poses[ic] == (int(pl.x[ic]), int(pl.y[ic]), int(pl.rot[ic]))
    on_board = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, StageRequest(rows, ic))
    assert on_board.at == "beside"


def test_beside_leaves_frozen_members_out_of_the_body() -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster()
    sat = [r for r in rows if r != ic]
    res = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, StageRequest(rows, ic, frozen=(sat[0],)))
    assert res.at == "beside" and res.fixed_rows == (sat[0],)
    assert res.poses[sat[0]] == (int(pl.x[sat[0]]), int(pl.y[sat[0]]), int(pl.rot[sat[0]]))


def test_parent_stage_with_a_child_body_keeps_the_child_rigid() -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster()
    child_rows = tuple(r for r in rows if r != ic)[:3]
    lead = child_rows[0]
    child = ChildBody(
        "c1", lead, child_rows, make_rel(pl, lead, child_rows), {r: 500_000 for r in child_rows}
    )
    req = StageRequest(rows, ic, children=(child,), seed=1, tether_permille=0)
    res = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req)
    d = [
        (res.poses[a][0] - res.poses[lead][0]) ** 2 + (res.poses[a][1] - res.poses[lead][1]) ** 2
        for a in child_rows
    ]
    d0 = [(int(pl.x[a]) - int(pl.x[lead])) ** 2 + (int(pl.y[a]) - int(pl.y[lead])) ** 2 for a in child_rows]
    assert d == d0


def test_no_slot_fits_outside_the_coordinate_limits() -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster()
    far = 1 << 40
    with pytest.raises(NoStagingSpace):
        stage_cluster(
            static, pl, rt, {}, FAB, RULESET, facts, StageRequest(rows, ic, slot_origin_nm=(far, far))
        )


def test_a_child_whose_rows_are_all_frozen_is_left_where_it_is() -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster()
    child_rows = tuple(r for r in rows if r != ic)[:2]
    child = ChildBody("c1", child_rows[0], child_rows, make_rel(pl, child_rows[0], child_rows), {})
    req = StageRequest(rows, ic, children=(child,), seed=1, frozen=child_rows)
    res = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req)
    assert res.at == "beside" and set(child_rows) <= set(res.fixed_rows)
    for r in child_rows:
        assert res.poses[r] == (int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]))


def test_a_packing_that_adds_hard_findings_in_place_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """In place the satellites are first packed next to the seed. A packing that stacks them (and a run too
    short to undo it) must not reach the board: the stage is built without the packing, or the parts are
    left as they are, so the board's HARD count does not rise (the step's gate would roll it back); a held
    member stays where it is."""
    from copperlint.rules.base import Move
    from copperlint.solver.place import initial

    def stack(obj, cons, mover, groups, rec):  # type: ignore[no-untyped-def]
        rows: list[int] = []
        at: list[tuple[int, int, int, int]] = []
        for g in groups:
            x, y, rot, side = obj.pose(g.lead)
            for r in g.members:
                if r != g.lead and not cons.frozen(r):
                    rows.append(r)
                    at.append((x, y, rot, side))
        if rows:
            obj.apply(Move(tuple(rows), *(tuple(a[k] for a in at) for k in range(4))))
        return len(rows)

    monkeypatch.setattr(initial, "pack_groups", stack)
    (static, pl, rt, facts), rows, ic = ic_cluster()
    held = next(r for r in rows if r != ic)
    req = StageRequest(rows, ic, at="in_place", seed=1, budget=1, frozen=(held,))
    before = lint(static, pl, rt, {}, FAB, RULESET, facts=facts)["body"]["summary"]["hard"]
    res = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req)
    x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
    for r, q in res.poses.items():
        x[r], y[r], rot[r] = q
    after = lint(static, replace(pl, x=x, y=y, rot=rot), rt, {}, FAB, RULESET, facts=facts)["body"]["summary"]
    assert after["hard"] <= before
    assert any("without packing" in n or "left as it is" in n for n in res.notes)
    assert res.poses[held] == (int(pl.x[held]), int(pl.y[held]), int(pl.rot[held]))


@pytest.mark.parametrize("fresh", [False, True])
def test_members_of_a_pinned_seed_are_built_next_to_it(fresh: bool) -> None:
    """Members still off the board of a cluster whose lead cannot move are placed around the lead, never in a
    slot beside the board (a body's offsets taken there would keep them that far from the lead for good)."""
    (static, pl, rt, facts), rows, ic = ic_cluster()
    sat = [r for r in rows if r != ic]
    ob = outline_box(pl.outline)
    locked = np.zeros(pl.n, dtype=np.bool_)
    locked[ic] = True
    x = pl.x.copy()
    x[sat] += 3 * (ob[2] - ob[0])
    pl = replace(pl, x=x, locked=locked)
    req = StageRequest(rows, ic, seed=1, fresh=fresh)
    res = stage_cluster(static, pl, rt, {}, FAB, RULESET, facts, req)
    assert res.at == "in_place" and res.local_key[0] == 0
    assert res.poses[ic] == (int(pl.x[ic]), int(pl.y[ic]), int(pl.rot[ic]))
    shapes = Shapes(static)

    def box(r: int) -> tuple[int, int, int, int]:
        b = shapes.both(r, *res.poses[r], int(pl.side[r]))
        assert b is not None
        return b

    lead = box(ic)
    for r in sat:
        b = box(r)
        gap = max(b[0] - lead[2], lead[0] - b[2], b[1] - lead[3], lead[1] - b[3], 0)
        assert gap <= 8 * MM, static.footprints[r].ref
