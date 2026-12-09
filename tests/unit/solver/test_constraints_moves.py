"""Frozen reasons, grid and rotation sets, groups from facts, and the move generators."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
from hard_boards import MM, Part, build, row, smd_pad, tht_pad
from place_boards import synth
from placer_helpers import FAB, RULESET, approved, with_locks

from copperlint.core.model import Arc, Outline, Pad, Routing, StackLayer, StackUp, Track, Via, ViaKind
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.constraints import build_constraints, copper_attached, copper_contacts
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.groups import derive
from copperlint.solver.place.moves import Mover
from copperlint.solver.place.objective import Objective


def objective(static, pl, rt, facts=None, intent=None, **cfg):  # type: ignore[no-untyped-def]
    config = PlaceConfig(**cfg)
    obj = Objective.create(static, pl, rt, intent or {}, FAB, RULESET, facts or {}, config)
    cons = build_constraints(static, pl, rt, intent or {}, facts or {}, config)
    return obj, cons, Mover(obj, cons, Shapes(static), ())


def test_frozen_reasons_follow_the_spec_order() -> None:
    parts = [Part(f"P{i}", MM, MM, i * 3 * MM, 0) for i in range(6)]
    static, pl, rt = build(parts)
    r = {f"P{i}": row(static, f"P{i}") for i in range(6)}
    pl = with_locks(pl, {r["P0"]})
    intent = {
        "locks": [approved(id="l1", components=["P1"])],
        "anchors": [approved(id="a1", component="P2", at_mm=[1.0, 1.0])],
    }
    facts = {"components": [{"id": static.footprints[r["P3"]].key, "ref": "P3", "role": "mechanical"}]}
    cons = build_constraints(static, pl, rt, intent, facts, PlaceConfig(held=("P4",)))
    assert cons.reasons[r["P0"]] == ("locked",)
    assert cons.reasons[r["P1"]] == ("intent_lock",)
    assert cons.reasons[r["P2"]] == ("anchor",)
    assert cons.reasons[r["P3"]] == ("mechanical",)
    assert cons.reasons[r["P4"]] == ("held",)
    assert cons.reasons[r["P5"]] == ()
    allowed = build_constraints(static, pl, rt, intent, facts, PlaceConfig(move_mechanical=True))
    assert allowed.reasons[r["P3"]] == ()


def test_parts_with_copper_attached_are_frozen_unless_asked() -> None:
    pad = replace(smd_pad("1", 0, 0), net="N")
    static, pl, _ = build([Part("A", MM, MM, 0, 0, pads=(pad,)), Part("B", MM, MM, 5 * MM, 0, pads=(pad,))])
    rt = Routing(tracks=(Track((0, 0), (2 * MM, 0), 200_000, "F.Cu", "N"),))
    assert build_constraints(static, pl, rt, {}, {}, PlaceConfig()).reasons[row(static, "A")] == (
        "routed_copper",
    )
    assert build_constraints(static, pl, rt, {}, {}, PlaceConfig()).reasons[row(static, "B")] == ()
    assert build_constraints(static, pl, rt, {}, {}, PlaceConfig(move_routed=True)).reasons[0] == ()


def _held(pads: tuple[Pad, ...], rt: Routing, side: int = 0) -> bool:
    static, pl, _ = build([Part("A", MM, MM, 0, 0, pads=pads, side=side)])
    return copper_attached(static, pl, rt) == {0}


def test_only_copper_of_the_pads_own_net_holds_a_part() -> None:
    """A track end, an arc end or a via on a pad holds the part only on the pad's net: other-net and netless
    copper, or a pad without a net, does not (stray copper never freezes a part placed over it)."""
    pad = replace(smd_pad("1", 0, 0), net="N")
    end = (Track((0, 0), (2 * MM, 0), 200_000, "F.Cu", "N"),)
    assert _held((pad,), Routing(tracks=end))
    assert not _held((pad,), Routing(tracks=(replace(end[0], net="N2"),)))
    assert not _held((pad,), Routing(tracks=(replace(end[0], net=None),)))
    assert not _held((replace(pad, net=None),), Routing(tracks=end))
    arc = Arc((2 * MM, 0), (MM, MM), (0, 0), 200_000, "F.Cu", "N")
    assert _held((pad,), Routing(arcs=(arc,)))
    assert not _held((pad,), Routing(arcs=(replace(arc, net="N2"),)))
    via = Via((0, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), net="N")
    assert _held((pad,), Routing(vias=(via,)))
    assert not _held((pad,), Routing(vias=(replace(via, net=None),)))
    passing = (Track((-2 * MM, 0), (2 * MM, 0), 200_000, "F.Cu", "N"),)  # crosses the pad, ends outside
    assert not _held((pad,), Routing(tracks=passing))


def test_a_track_end_holds_an_smd_pad_only_on_its_copper_layer() -> None:
    """A top SMD pad is held by an F.Cu track end, not a B.Cu one; a bottom part's pad (library F.Cu) is on
    B.Cu. A through-hole pad and a via span every layer."""
    pad = replace(smd_pad("1", 0, 0), net="N")
    top = Routing(tracks=(Track((0, 0), (2 * MM, 0), 200_000, "F.Cu", "N"),))
    bot = Routing(tracks=(Track((0, 0), (2 * MM, 0), 200_000, "B.Cu", "N"),))
    inner = Routing(tracks=(Track((0, 0), (2 * MM, 0), 200_000, "In1.Cu", "N"),))
    assert _held((pad,), top) and not _held((pad,), bot) and not _held((pad,), inner)
    assert _held((pad,), bot, side=1) and not _held((pad,), top, side=1)
    tht = replace(tht_pad("1", 0, 0), net="N")
    assert _held((tht,), top) and _held((tht,), bot) and _held((tht,), inner)
    via = Routing(vias=(Via((0, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), net="N"),))
    assert _held((pad,), via) and _held((pad,), via, side=1)


def test_a_blind_via_holds_a_pad_only_on_a_layer_it_reaches() -> None:
    """A blind or buried via spans its start to end layer: an F.Cu to In1.Cu via holds a top SMD pad, not a
    bottom one; an In1.Cu to In2.Cu via holds neither, but a through-hole pad. With a layer the stack-up does
    not know, the via spans every layer."""
    copper = tuple(StackLayer(n, "copper") for n in ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"))
    pad = replace(smd_pad("1", 0, 0), net="N")
    tht = replace(tht_pad("1", 0, 0), net="N")

    def held(p: Pad, layers: tuple[str, str], side: int = 0) -> bool:
        static, pl, _ = build([Part("A", MM, MM, 0, 0, pads=(p,), side=side)])
        static = replace(static, stackup=StackUp(copper, 1_600_000))
        via = Via((0, 0), 600_000, 300_000, layers, ViaKind.BLIND_BURIED, net="N")
        return copper_attached(static, pl, Routing(vias=(via,))) == {0}

    assert held(pad, ("F.Cu", "In1.Cu")) and not held(pad, ("F.Cu", "In1.Cu"), side=1)
    assert held(pad, ("In2.Cu", "B.Cu"), side=1) and not held(pad, ("In2.Cu", "B.Cu"))
    assert not held(pad, ("In1.Cu", "In2.Cu")) and held(tht, ("In1.Cu", "In2.Cu"))
    assert held(pad, ("In1.Cu", "In9.Cu"))


def test_copper_contacts_name_the_copper_that_holds_each_part() -> None:
    """``copper_contacts`` gives each held row the tracks, arcs and vias that hold it, by what they are."""
    pad = replace(smd_pad("1", 0, 0), net="N")
    static, pl, _ = build([Part("A", MM, MM, 0, 0, pads=(pad,)), Part("B", MM, MM, 5 * MM, 0, pads=(pad,))])
    t = Track((0, 0), (2 * MM, 0), 200_000, "F.Cu", "N")
    v = Via((0, 0), 600_000, 300_000, ("F.Cu", "B.Cu"), net="N")
    out = copper_contacts(static, pl, Routing(tracks=(t,), vias=(v,)))
    a = row(static, "A")
    assert out == {
        a: frozenset({("track", 0, 0, 2 * MM, 0, "F.Cu", "N"), ("via", 0, 0, "F.Cu", "B.Cu", "N")}),
    }


def test_grid_snaps_half_even_and_rotation_set_keeps_the_family() -> None:
    static, pl, rt = build([Part("A", MM, MM, 0, 0, rot=45_000)])
    cons = build_constraints(static, pl, rt, {}, {}, PlaceConfig())
    assert cons.grid == 100_000
    assert cons.snap_x(150_000) == 200_000 and cons.snap_x(250_000) == 200_000  # half to even
    assert cons.rot_sets[0] == (45_000, 135_000, 225_000, 315_000)
    intent = {"board": {"placement_grid_mm": 0.25, "grid_origin_mm": [0.05, 0.0], "rotation_step_deg": 45}}
    cons2 = build_constraints(static, pl, rt, intent, {}, PlaceConfig())
    assert cons2.grid == 250_000 and cons2.snap_x(300_000) == 300_000 and len(cons2.rot_sets[0]) == 8
    intent3 = {"groups": [approved(id="g", components=["A"], allowed_rot_deg=[270, 90])]}
    assert build_constraints(static, pl, rt, intent3, {}, PlaceConfig()).rot_sets[0] == (90_000, 270_000)


def test_translate_snaps_and_refuses_frozen_rows() -> None:
    static, pl, rt = build([Part("A", MM, MM, 0, 0), Part("B", MM, MM, 5 * MM, 0, locked=True)])
    obj, cons, mover = objective(static, pl, rt)
    mv = mover.translate(0, 149_999, 20_000)
    assert mv is not None and (mv.x[0], mv.y[0]) == (100_000, 0)
    assert mover.translate(1, MM, 0) is None
    assert mover.rotate(0, 90_000) is not None and mover.rotate(0, 45_000) is None


def test_swap_needs_same_footprint_and_side() -> None:
    static, pl, rt, facts = synth(10, 1)
    obj, cons, mover = objective(static, pl, rt, facts)
    caps = [i for i, f in enumerate(static.footprints) if f.lib_id.startswith("Capacitor")]
    mv = mover.swap(caps[0], caps[1])
    assert mv is not None and mv.rows == tuple(sorted(caps[:2]))
    ic = next(i for i, f in enumerate(static.footprints) if f.ref == "U1")
    assert mover.swap(ic, caps[0]) is None
    turned = mover.swap(caps[0], caps[1], turn=True)
    assert turned is not None and turned.rot[0] != mv.rot[0]


def test_group_move_keeps_relative_poses() -> None:
    from copperlint.solver.place.groups import Group

    parts = [
        Part("L", MM, MM, 0, 0),
        Part("S1", MM, MM, 2 * MM, 0, rot=90_000),
        Part("S2", MM, MM, 0, 2 * MM),
    ]
    static, pl, rt = build(parts)
    obj, cons, mover = objective(static, pl, rt)
    g = Group("g", "intent", row(static, "L"), (0, 1, 2))
    rows = {static.footprints[i].ref: i for i in range(3)}
    mv = mover.group_move(g, 333_333, 0)
    assert mv is not None
    d = mv.x[rows["L"]] - 0
    assert d == 300_000 and all(mv.x[i] - obj.pose(i)[0] == d for i in range(3))
    turned = mover.group_move(g, 0, 0, 90_000)
    assert turned is not None
    assert (turned.x[rows["S1"]], turned.y[rows["S1"]]) == (
        0,
        -2 * MM,
    )  # offset (2, 0) turns counter-clockwise on screen to (0, -2)
    assert turned.rot[rows["S1"]] == 180_000


def test_adjacent_candidates_touch_the_target_on_the_pin_side() -> None:
    ic = Part("U1", 4 * MM, 4 * MM, 10 * MM, 10 * MM, pads=(smd_pad("1", 2 * MM, 0),))
    cap = Part("C1", MM, MM, 20 * MM, 20 * MM)
    static, pl, rt = build([cap, ic], Outline(np.array([[0, 0]]) if False else build([ic])[1].outline.outer))
    obj, cons, mover = objective(static, pl, rt)
    cands = mover.adjacent_candidates(row(static, "C1"), row(static, "U1"), "1")
    assert cands
    first = cands[0]
    # pin 1 is east of the IC origin: the cap's courtyard touches the IC's east edge (x = 12 mm), centred on y
    assert first.x[0] - MM // 2 == 12 * MM and first.y[0] == 10 * MM


def test_groups_from_facts_and_first_group_wins() -> None:
    ic = lambda ref, x: Part(ref, 4 * MM, 4 * MM, x, 0, pads=(smd_pad("1", 0, 0), smd_pad("2", MM, 0)))  # noqa: E731
    cap = Part("C1", MM, MM, 3 * MM, 0, pads=(smd_pad("1", 0, 0),))
    static, pl, rt = build([ic("U1", 0), ic("U2", 6 * MM), cap])
    u1, u2, c1 = (static.footprints[row(static, r)] for r in ("U1", "U2", "C1"))
    facts = {
        "decap_candidates": [
            {
                "component": {"id": c1.key, "ref": "C1"},
                "class": "decap",
                "pins": [{"id": u2.key, "ref": "U2", "pad": "1"}, {"id": u1.key, "ref": "U1", "pad": "1"}],
            }
        ],
        "crystals": [],
    }
    cons = build_constraints(static, pl, rt, {}, facts, PlaceConfig())
    poses = [(int(pl.x[i]), int(pl.y[i]), int(pl.rot[i]), int(pl.side[i])) for i in range(3)]
    groups, notes = derive(static, facts, cons, poses, 4 * MM)
    ids = [g.id for g in groups]
    assert ids == sorted(ids) and len(groups) == 1  # the cap joined exactly one group
    assert groups[0].id == f"decap:{min(u1.key, u2.key)}" and groups[0].members.count(row(static, "C1")) == 1
    assert notes  # the other IC lost it, and the log says so
