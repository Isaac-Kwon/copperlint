"""Reference-plane lookup, plane coverage and loop polygons."""

from __future__ import annotations

from fractions import Fraction

from synth import BoardSpec, PadSpec, PartSpec, nm, poly, rect, trk, zone

from copperlint.core.model import PadKind, PadShape, Zone

FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTLINE = rect(-5, -10, 25, 10)  # 30 x 20 mm


def sig_board(zones: list[Zone], **kw: object) -> BoardSpec:
    return BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "SIG")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "SIG")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net="SIG")],
        zones=zones,
        copper=FOUR,
        plane_nets=("GND", "V33"),
        outline=OUTLINE,
        **kw,  # type: ignore[arg-type]
    )


def test_adjacent_layers_and_heights() -> None:
    m = sig_board([]).model()
    assert [m.adjacent_layers(i) for i in range(4)] == [(1,), (0, 2), (1, 3), (2,)]
    assert m.z_default
    assert m.z == (0, 533_333, 1_066_667, 1_600_000)  # equal spacing, half to even


def test_cover_full_plane_no_gap() -> None:
    m = sig_board([zone("In1.Cu", "GND", rect(-5, -10, 25, 10))]).model()
    assert m.plane_coverage(1) == 1 and m.plane_coverage(0) == 0
    prof = m.reference_profile((0, 0), (nm(10), 0), 0)
    assert prof.qualifying == (1,) and prof.uncovered == () and prof.covered == ((Fraction(0), Fraction(1)),)
    assert [c.net for c in prof.covers] == ["GND"]


def test_slot_two_islands_same_net_measured_exactly() -> None:
    zs = [zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))]
    m = sig_board(zs).model()
    prof = m.reference_profile((0, 0), (nm(10), 0), 0)
    assert prof.uncovered == ((Fraction(49, 100), Fraction(51, 100)),)
    gap_nm = (prof.uncovered[0][1] - prof.uncovered[0][0]) * nm(10)
    assert gap_nm == nm(0.2)
    # the two islands at the gap ends are different islands of the same net
    ends = sorted({c.island for c in prof.covers})
    assert len(ends) == 2 and {c.net for c in prof.covers} == {"GND"}


def test_split_between_two_nets() -> None:
    zs = [zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10)), zone("In1.Cu", "V33", rect(5.1, -10, 25, 10))]
    m = sig_board(zs).model()
    prof = m.reference_profile((0, 0), (nm(10), 0), 0)
    assert prof.uncovered == ((Fraction(49, 100), Fraction(51, 100)),)
    assert {c.net for c in prof.covers} == {"GND", "V33"}


def test_void_length_limits() -> None:
    # a rectangular hole 0.999 / 1.001 mm long under the track, joined to the outer ring by a bridge
    def holed(length: float) -> BoardSpec:
        x0, x1 = 5 - length / 2, 5 + length / 2
        ring = poly(
            (-5, -10), (25, -10), (25, 10), (-5, 10), (-5, 2), (x0, 2), (x0, 1), (x1, 1), (x1, -1),
            (x0, -1), (x0, 2), (-5, 2),
        )  # fmt: skip
        return sig_board([zone("In1.Cu", "GND", ring)])

    for length in (0.999, 1.001):
        m = holed(length).model()
        prof = m.reference_profile((0, 0), (nm(10), 0), 0)
        ((t0, t1),) = prof.uncovered
        assert (t1 - t0) * nm(10) == nm(length)
    # island at both ends of the gap is the same one: a void, not a slot
    prof = holed(1.001).model().reference_profile((0, 0), (nm(10), 0), 0)
    assert len({c.island for c in prof.covers}) == 1


def test_inner_track_covered_if_either_neighbour_has_plane() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "SIG")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "SIG")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net="SIG", layer="In1.Cu")],
        zones=[
            zone("F.Cu", "GND", rect(-5, -10, 25, 10)),
            zone("In2.Cu", "GND", rect(-5, -10, 4, 10), rect(6, -10, 25, 10)),
        ],
        copper=FOUR,
        plane_nets=("GND",),
        outline=OUTLINE,
    )
    prof = spec.model().reference_profile((0, 0), (nm(10), 0), 1)
    assert prof.qualifying == (0, 2) and prof.uncovered == ()
    # without the full F.Cu plane the In2 gap shows
    spec.zones.pop(0)
    prof = spec.model().reference_profile((0, 0), (nm(10), 0), 1)
    assert prof.qualifying == (2,) and prof.uncovered == ((Fraction(2, 5), Fraction(3, 5)),)


def test_low_coverage_layer_does_not_qualify() -> None:
    m = sig_board([zone("In1.Cu", "GND", rect(-5, -10, 25, -2))]).model()  # 8/20 = 40 %
    assert m.plane_coverage(1) == Fraction(2, 5)
    prof = m.reference_profile((0, 0), (nm(10), 0), 0)
    assert prof.qualifying == () and prof.uncovered == () and prof.covered == ()
    # the threshold is a parameter
    prof = m.reference_profile((0, 0), (nm(10), 0), 0, min_coverage=Fraction(1, 4))
    assert prof.qualifying == (1,) and prof.uncovered == ((Fraction(0), Fraction(1)),)


def test_hatched_and_unfilled_planes_are_unknown() -> None:
    hatched = zone("In1.Cu", "GND", rect(-5, -10, 25, 10), hatched=True)
    m = sig_board([hatched]).model()
    assert m.ref_unknown(1)
    prof = m.reference_profile((0, 0), (nm(10), 0), 0)
    assert prof.unknown == (1,) and prof.qualifying == () and prof.uncovered == ()
    unfilled = Zone(layers=("In1.Cu",), outline=rect(-5, -10, 25, 10), net="GND")
    m = sig_board([unfilled]).model()
    assert m.ref_unknown(1) and m.unfilled_zones == (0,)
    # a zone the file calls filled but that holds no polygons is no copper, not unknown
    empty = Zone(layers=("In1.Cu",), outline=rect(-5, -10, 25, 10), net="GND", is_filled=True)
    m = sig_board([empty]).model()
    assert not m.ref_unknown(1) and m.unfilled_zones == () and m.plane_coverage(1) == 0
    # a non-plane net's unfilled zone does not matter
    other = Zone(layers=("In1.Cu",), outline=rect(-5, -10, 25, 10), net="SIG")
    assert not sig_board([other]).model().ref_unknown(1)


def test_teardrop_zones_are_never_planes() -> None:
    td = zone("In1.Cu", "GND", rect(-5, -10, 25, 10), teardrop=True)
    m = sig_board([td]).model()
    assert m.islands_on(1) == [] and m.teardrop_zones == (0,)


def test_reference_profile_translation_invariant() -> None:
    zs = [zone("In1.Cu", "GND", rect(-5, -10, 4.9, 10), rect(5.1, -10, 25, 10))]
    m = sig_board(zs).model()
    a = m.reference_profile((0, 0), (nm(10), 0), 0)
    b = m.reference_profile((0, nm(2)), (nm(10), nm(2)), 0)
    assert a.uncovered == b.uncovered


# ----------------------------------------------------------------------------- loops

MM2 = 10**12


def rect_loop_board() -> BoardSpec:
    """C1.1 (0,0) -A- U1.VIN (10,0); U1.SW (10,5) -B- C1.2 (0,5): a 10 x 5 mm loop."""
    return BoardSpec(
        parts=[
            PartSpec("C1", [PadSpec("1", (0, 0), "A"), PadSpec("2", (0, 5), "B")], at=(0, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "A"), PadSpec("2", (0, 5), "B")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net="A"), trk(10, 5, 0, 5, net="B")],
    )


def test_loop_rectangle_routed_equals_placement_and_orientation_free() -> None:
    m = rect_loop_board().model()
    c1, c2 = m.find_pads("C1", "1")[0], m.find_pads("C1", "2")[0]
    u1, u2 = m.find_pads("U1", "1")[0], m.find_pads("U1", "2")[0]
    res = m.loop_polygon([c1, u1, u2, c2])
    assert res.complete and res.area2 == 50 * MM2
    assert [h.kind for h in res.hops] == ["copper", "part", "copper", "part"]
    est = m.loop_polygon([c1, u1, u2, c2], copper=False)
    assert est.complete and est.area2 == 50 * MM2
    assert m.loop_polygon([c2, u2, u1, c1]).area2 == 50 * MM2  # reversed
    assert m.loop_polygon([u1, u2, c2, c1]).area2 == 50 * MM2  # cyclic shift


def test_loop_figure_eight_cancels() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec(
                "U1", [PadSpec(str(i + 1), p, "N") for i, p in enumerate([(0, 0), (10, 5), (10, 0), (0, 5)])]
            ),
        ],
    )
    m = spec.model()
    pads = [m.find_pads("U1", str(i))[0] for i in (1, 2, 3, 4)]
    # one footprint: every hop is a straight 'part' hop; order 1,2,3,4 = (0,0),(10,5),(10,0),(0,5)
    assert m.loop_polygon(pads).area2 == 0
    assert m.loop_polygon([pads[0], pads[2], pads[1], pads[3]]).area2 == 50 * MM2


def test_loop_vertical_return_under_the_forward_path() -> None:
    def tht(n: str, at: tuple[float, float]) -> PadSpec:
        return PadSpec(n, at, "G", kind=PadKind.THT, shape=PadShape.CIRCLE, size=(1.0, 1.0), drill=0.4)

    # each part carries a signal pad and a return pad at the same place; forward on F.Cu, return on In1.Cu
    spec = BoardSpec(
        parts=[
            PartSpec("X1", [PadSpec("1", (0, 0), "A"), tht("2", (0, 0))]),
            PartSpec("X2", [PadSpec("1", (10, 0), "A"), tht("2", (10, 0))]),
        ],
        tracks=[trk(0, 0, 10, 0, net="A"), trk(0, 0, 10, 0, net="G", layer="In1.Cu")],
        copper=FOUR,
        core_mm=0.2,
        copper_mm=0.0,
    )
    m = spec.model()
    assert not m.z_default and m.z[1] == nm(0.2)
    a1, g1 = m.find_pads("X1", "1")[0], m.find_pads("X1", "2")[0]
    a2, g2 = m.find_pads("X2", "1")[0], m.find_pads("X2", "2")[0]
    res = m.loop_polygon([a1, a2, g2, g1])
    assert res.complete
    assert [h.kind for h in res.hops] == ["copper", "part", "copper", "part"]
    assert res.area2 == nm(10) * nm(0.2)  # 2.000 mm2 exactly
    assert res.area_vector2[0] == 0 and res.area_vector2[2] == 0  # the loop is vertical: xy part is zero


def test_loop_unrouted_hop_is_incomplete() -> None:
    spec = rect_loop_board()
    spec.tracks.pop(0)  # net A no longer routed
    m = spec.model()
    c1, c2 = m.find_pads("C1", "1")[0], m.find_pads("C1", "2")[0]
    u1, u2 = m.find_pads("U1", "1")[0], m.find_pads("U1", "2")[0]
    res = m.loop_polygon([c1, u1, u2, c2])
    assert not res.complete and res.area2 == 0
    assert [h.kind for h in res.hops] == ["unconnected", "part", "copper", "part"]
    # placement estimate still works
    assert m.loop_polygon([c1, u1, u2, c2], copper=False).area2 == 50 * MM2


def test_loop_routed_detour_adds_area() -> None:
    spec = rect_loop_board()
    spec.tracks[0] = trk(0, 0, 0, -3, net="A")
    spec.tracks.insert(1, trk(0, -3, 10, -3, net="A"))
    spec.tracks.insert(2, trk(10, -3, 10, 0, net="A"))
    m = spec.model()
    c1, c2 = m.find_pads("C1", "1")[0], m.find_pads("C1", "2")[0]
    u1, u2 = m.find_pads("U1", "1")[0], m.find_pads("U1", "2")[0]
    res = m.loop_polygon([c1, u1, u2, c2])
    assert res.complete and res.area2 == (50 + 30) * MM2
    # the placement estimate does not see the detour
    assert m.loop_polygon([c1, u1, u2, c2], copper=False).area2 == 50 * MM2


def test_loop_with_via_steps_and_pin_with_several_pads() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("C1", [PadSpec("1", (0, 0), "A"), PadSpec("2", (0, 5), "B")], at=(0, 0)),
            PartSpec(
                "U1",
                [PadSpec("1", (0, 0), "A"), PadSpec("2", (0, 2), "A"), PadSpec("3", (0, 5), "B")],
                at=(10, 0),
            ),
        ],
        tracks=[trk(0, 0, 10, 0, net="A"), trk(10, 5, 0, 5, net="B")],
    )
    m = spec.model()
    c1, c2 = m.find_pads("C1", "1")[0], m.find_pads("C1", "2")[0]
    vin = [m.find_pads("U1", "1")[0], m.find_pads("U1", "2")[0]]  # one pin token, two pads
    sw = m.find_pads("U1", "3")[0]
    res = m.loop_polygon([c1, vin, sw, c2], copper=False)
    # centroid of the two VIN pads is (10, 1): trapezoid (0,0) (10,1) (10,5) (0,5)
    assert res.area2 == (50 - 5) * MM2
