"""Fanout: every accepted stub and via passes the exact check; no via in an SMD pad unless allowed."""

from __future__ import annotations

import dataclasses
import random

import pytest
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.solver.route.fanout import FanoutNet, FanoutResult, fanout
from copperlint.solver.wire import Obstacles, WireRules

COPPER = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTLINE = rect(0, 0, 40, 30)
GND = FanoutNet("GND", 1, nm(0.2), nm(0.6), nm(0.3))


def r0402(ref: str, at: tuple[float, float], top: str = "GND", bottom: str = "VIN", rot: int = 0) -> PartSpec:
    return PartSpec(
        ref,
        [PadSpec("1", (-0.5, 0), top, (0.5, 0.55)), PadSpec("2", (0.5, 0), bottom, (0.5, 0.55))],
        at=at,
        rot_deg=rot,
    )


def r0603(ref: str, at: tuple[float, float]) -> PartSpec:
    return PartSpec(
        ref,
        [PadSpec("1", (-0.8, 0), "GND", (0.8, 0.95)), PadSpec("2", (0.8, 0), "VIN", (0.8, 0.95))],
        at=at,
    )


def sot23(ref: str, at: tuple[float, float]) -> PartSpec:
    return PartSpec(
        ref,
        [
            PadSpec("1", (-0.95, 1.0), "GND", (0.6, 1.0)),
            PadSpec("2", (0.95, 1.0), "S1", (0.6, 1.0)),
            PadSpec("3", (0.0, -1.0), "S2", (0.6, 1.0)),
        ],
        at=at,
    )


def qfn32(ref: str, at: tuple[float, float]) -> PartSpec:
    pads: list[PadSpec] = []
    n = 1
    for side in range(4):
        for k in range(8):
            off = (k - 3.5) * 0.5
            x, y, size = {
                0: (-2.45, off, (0.8, 0.25)),
                1: (off, 2.45, (0.25, 0.8)),
                2: (2.45, -off, (0.8, 0.25)),
                3: (-off, -2.45, (0.25, 0.8)),
            }[side]
            net = "GND" if n % 4 == 1 else f"S{n}"
            pads.append(PadSpec(str(n), (x, y), net, size))
            n += 1
    pads.append(PadSpec("33", (0, 0), "GND", (3.2, 3.2)))
    return PartSpec(ref, pads, at=at)


def board(
    parts: list[PartSpec], keys: dict[str, str] | None = None
) -> tuple[BoardStatic, Placement, Routing]:
    """Footprint keys come from ``keys`` (default: the reference); rows are sorted by key, as a model
    needs, so a different key map gives a different row order for the same board."""
    static, pl, rt = BoardSpec(parts=parts, copper=COPPER, outline=OUTLINE, core_mm=0.2).build()
    fps = [dataclasses.replace(f, fp_uuid=(keys or {}).get(f.ref, f"id-{f.ref}")) for f in static.footprints]
    order = sorted(range(len(fps)), key=lambda i: fps[i].key)
    new = Placement(
        x=pl.x[order],
        y=pl.y[order],
        rot=pl.rot[order],
        side=pl.side[order],
        locked=pl.locked[order],
        outline=pl.outline,
    )
    return dataclasses.replace(static, footprints=tuple(fps[i] for i in order)), new, rt


def run(
    static: BoardStatic,
    pl: Placement,
    rt: Routing,
    allow: frozenset[PadRef] = frozenset(),
    nets: tuple[FanoutNet, ...] = (GND,),
) -> tuple[FanoutResult, CopperModel, WireRules]:
    rules = WireRules()
    model = CopperModel(static, pl, rt)
    obs = Obstacles(static, pl, rt, model, rules)
    return fanout(static, pl, obs, nets, via_in_pad=allow, origin=(0, 0)), model, rules


def gnd_pads(static: BoardStatic, *, smd_only: bool = True) -> set[tuple[str, str]]:
    return {(f.ref, p.number) for f in static.footprints for p in f.pads if p.net == "GND"}


def got(static: BoardStatic, res: FanoutResult) -> set[tuple[str, str]]:
    return {(static.footprints[r.fp].ref, static.footprints[r.fp].pads[r.pad].number) for r in res.pads}


def assert_exact(
    static: BoardStatic, pl: Placement, rt: Routing, res: FanoutResult, allow: frozenset[PadRef]
) -> None:
    rules = WireRules()
    for i, v in enumerate(res.vias):
        rest = Routing(res.tracks, (), res.vias[:i] + res.vias[i + 1 :], ())
        obs = Obstacles(static, pl, rest, CopperModel(static, pl, rest), rules)
        assert v.net is not None
        assert obs.via_blocker(v.at, v.size, v.drill, (0, 1, 2, 3), v.net, allow) is None
    for i, t in enumerate(res.tracks):
        rest = Routing(res.tracks[:i] + res.tracks[i + 1 :], (), res.vias, ())
        model = CopperModel(static, pl, rest)
        obs = Obstacles(static, pl, rest, model, rules)
        layer = model.layer_of(t.layer)
        assert layer is not None and t.net is not None
        pads = set(model.net_pads(t.net))
        assert obs.blocker(layer, (t.start, t.end), t.width, t.net, pads, own_net_holes=True) is None


def mixed_parts() -> list[PartSpec]:
    return [
        r0402("C1", (5, 5)),
        r0402("C2", (9, 5), rot=90),
        r0603("C3", (5, 10)),
        sot23("Q1", (12, 10)),
        qfn32("U1", (25, 15)),
        r0402("C4", (30, 25), top="S3"),
    ]


def mixed_board() -> tuple[BoardStatic, Placement, Routing]:
    return board(mixed_parts())


def test_ground_pads_of_common_packages_get_an_outward_via() -> None:
    static, pl, rt = mixed_board()
    res, model, _ = run(static, pl, rt)
    # the exposed pad is boxed in by the perimeter pads and not allowed a via of its own: the one miss
    assert [
        (static.footprints[m.pad.fp].ref, static.footprints[m.pad.fp].pads[m.pad.pad].number)
        for m in res.misses
    ] == [("U1", "33")]
    smd = gnd_pads(static) - {("U1", "33")}
    assert got(static, res) == smd
    assert len(res.vias) == len(smd)
    for v in res.vias:
        assert v.layers == ("F.Cu", "B.Cu") and v.net == "GND"
    # the 0402 ground pad (4.5, 5) is outward to the left: its via sits beyond the pad along x
    c1 = next(v for v in res.vias if abs(v.at[1] - nm(5)) < nm(0.1) and v.at[0] < nm(4.5))
    assert c1.at[0] < nm(4.5 - 0.25 - 0.3)
    assert all(t.layer == "F.Cu" for t in res.tracks)


def test_every_accepted_item_passes_the_exact_check() -> None:
    static, pl, rt = mixed_board()
    res, _, _ = run(static, pl, rt)
    assert res.vias
    assert_exact(static, pl, rt, res, frozenset())


def test_no_via_in_an_smd_pad() -> None:
    static, pl, rt = mixed_board()
    res, model, _ = run(static, pl, rt)
    for v in res.vias:
        for row, fp in enumerate(static.footprints):
            for j in range(len(fp.pads)):
                pc = model.pad(PadRef(row, j))
                if pc.smd:
                    assert pc.ring.contains(v.at) < 0, (fp.ref, fp.pads[j].number)


def test_pad_on_the_plane_layer_needs_no_fanout() -> None:
    static, pl, rt = mixed_board()
    res, _, _ = run(static, pl, rt, nets=(FanoutNet("GND", 0, nm(0.2), nm(0.6), nm(0.3)),))
    assert res.vias == () and res.misses == ()


def test_via_in_pad_only_when_allowed() -> None:
    static, pl, rt = board([qfn32("U1", (20, 15))])
    row = 0
    ep = next(j for j, p in enumerate(static.footprints[row].pads) if p.number == "33")
    res, model, _ = run(static, pl, rt)
    assert all(model.pad(PadRef(row, ep)).ring.contains(v.at) < 0 for v in res.vias)
    allow = frozenset({PadRef(row, ep)})
    res2, model2, _ = run(static, pl, rt, allow)
    centre = model2.pad(PadRef(row, ep)).center
    assert any(v.at == centre for v in res2.vias)
    assert_exact(static, pl, rt, res2, allow)


def test_blocked_pad_is_a_miss_with_a_reason() -> None:
    # a cap with the ground pad boxed in on every side by foreign pads
    boxed = PartSpec(
        "C9",
        [PadSpec("1", (0, 0), "GND", (0.5, 0.5))]
        + [
            PadSpec(str(2 + i), p, f"X{i}", (1.5, 1.5))
            for i, p in enumerate([(-1.2, 0), (1.2, 0), (0, -1.2), (0, 1.2)])
        ],
        at=(10, 10),
    )
    static, pl, rt = board([boxed])
    res, _, _ = run(static, pl, rt)
    assert res.vias == () and len(res.misses) == 1
    assert res.misses[0].reason == "no fanout via"


def test_region_net_via_stays_inside_its_region() -> None:
    from copperlint.copper import Ring

    region = Ring(rect(0, 0, 20, 30))
    net = FanoutNet("GND", 1, nm(0.2), nm(0.6), nm(0.3), region, "p1", nm(0.2))
    static, pl, rt = board([r0402("C1", (10, 10)), r0402("C2", (25, 10))])
    res, model, _ = run(static, pl, rt, nets=(net,))
    for v in res.vias:
        assert v.at[0] <= nm(20) - nm(0.2) - nm(0.3)
    # C2's ground pad at x = 24.5 lies outside the region: it is a miss with the region reason
    assert any(m.reason == "no fanout inside region p1" for m in res.misses)


def test_distance_limit() -> None:
    static, pl, rt = board([r0402("C1", (10, 10))])
    rules = WireRules()
    model = CopperModel(static, pl, rt)
    obs = Obstacles(static, pl, rt, model, rules)
    res = fanout(static, pl, obs, (GND,), max_nm=nm(0.1), origin=(0, 0))
    assert res.vias == () and len(res.misses) == 1


def key(res: FanoutResult) -> tuple[object, ...]:
    return (
        sorted((t.start, t.end, t.width, t.layer, t.uuid) for t in res.tracks),
        sorted((v.at, v.size, v.uuid) for v in res.vias),
        sorted((m.net, m.reason) for m in res.misses),
    )


def test_result_does_not_depend_on_row_order() -> None:
    static, pl, rt = mixed_board()
    base, _, _ = run(static, pl, rt)
    rng = random.Random(7)
    seen = {tuple(f.ref for f in static.footprints)}
    for _ in range(6):
        labels = [f"k{i}" for i in range(6)]
        rng.shuffle(labels)
        keys = {p.ref: lab for p, lab in zip(mixed_parts(), labels, strict=True)}
        s2, p2, r2 = board(mixed_parts(), keys)
        seen.add(tuple(f.ref for f in s2.footprints))
        res, _, _ = run(s2, p2, r2)
        assert key(res) == key(base)
    assert len(seen) > 1  # the rows really were reordered


def test_bottom_side_and_odd_rotation() -> None:
    top = r0402("C1", (10, 10), rot=33)
    bot = dataclasses.replace(r0402("C2", (20, 10), rot=340), bottom=True)
    static, pl, rt = board([top, bot])
    res, _, _ = run(static, pl, rt)
    assert res.misses == () and len(res.vias) == 2
    assert {t.layer for t in res.tracks} == {"F.Cu", "B.Cu"}
    assert_exact(static, pl, rt, res, frozenset())


def test_other_region_is_excluded_and_repeated_net_rejected() -> None:
    from copperlint.copper import Ring

    other = Ring(rect(0, 0, 40, 10.8))  # covers the 0402 at y = 10 and its vias above and below
    net = FanoutNet("GND", 1, nm(0.2), nm(0.6), nm(0.3), exclude=(other,))
    static, pl, rt = board([r0402("C1", (10, 12))])
    res, _, _ = run(static, pl, rt, nets=(net,))
    assert res.vias and all(v.at[1] > nm(10.8) + nm(0.3) for v in res.vias)
    with pytest.raises(ValueError):
        run(static, pl, rt, nets=(GND, GND))


def test_items_are_added_to_the_obstacles() -> None:
    static, pl, rt = board([r0402("C1", (10, 10))])
    model = CopperModel(static, pl, rt)
    obs = Obstacles(static, pl, rt, model, WireRules())
    before = len(obs.items)
    res = fanout(static, pl, obs, (GND,), origin=(0, 0))
    assert len(obs.items) == before + len(res.tracks) + 2 * len(res.vias)


def two_rows(ref: str, at: tuple[float, float], per_row: int) -> PartSpec:
    """Two rows of pins 6 mm apart, every pad of the first column on GND."""
    pads = [
        PadSpec(
            f"{r * per_row + k + 1}", (-3.0 + 6.0 * r, k * 1.27), "GND" if k == 1 else f"S{r}{k}", (1.5, 0.6)
        )
        for r in range(2)
        for k in range(per_row)
    ]
    return PartSpec(ref, pads, at=at)


@pytest.mark.parametrize(("per_row", "inside"), [(8, True), (7, False)])
def test_vias_of_a_many_pin_part_go_under_its_body(per_row: int, inside: bool) -> None:
    static, pl, rt = board([two_rows("U1", (20, 10), per_row)])
    res, model, _ = run(static, pl, rt)
    assert len(res.vias) == 2 and not res.misses
    assert_exact(static, pl, rt, res, frozenset())
    by_id = {v.uuid: v for v in res.vias}
    for ref in res.pads:
        pad, via = model.pad(ref).center, by_id[res.via_of[ref]].at
        middle = int(pl.x[0])
        assert (abs(via[0] - middle) < abs(pad[0] - middle)) is inside


def test_a_blocked_inner_side_falls_back_to_the_outside() -> None:
    wall = PartSpec("X1", [PadSpec("1", (0, 0), "S9", (4.0, 12.0))], at=(20, 14))
    static, pl, rt = board([two_rows("U1", (20, 10), 8), wall])
    res, _, _ = run(static, pl, rt)
    assert len(res.vias) == 2 and not res.misses
    assert_exact(static, pl, rt, res, frozenset())
