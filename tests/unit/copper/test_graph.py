"""Connectivity graph and path queries on synthetic routed boards (exact values, nm)."""

from __future__ import annotations

from synth import (
    BoardSpec,
    P,  # noqa: I001
    PadSpec,
    PartSpec,
    nm,
    pad_of,
    poly,
    rect,
    trk,
    via,
    zone,
)

from copperlint.copper import polyline_length
from copperlint.core.model import Arc, PadKind, PadShape, Track, ViaKind


def line_board(**kw: object) -> BoardSpec:
    """R1.2 at (0, 0) and R2.1 at (10, 0), both net N; no copper."""
    return BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
        ],
        **kw,  # type: ignore[arg-type]
    )


def test_unrouted_then_routed() -> None:
    spec = line_board()
    m = spec.model()
    g = m.net("N")
    a, b = pad_of(m, "R1", "1"), pad_of(m, "R2", "1")
    assert g.routing_state() == "unrouted" and not g.is_fully_routed()
    assert g.shortest_path(a, b) is None
    links = g.missing_links()
    assert [(link.a, link.b, link.distance) for link in links] == [(a, b, nm(10))]
    spec.tracks.append(trk(0, 0, 10, 0))
    m2 = spec.model()
    g2 = m2.net("N")
    assert g2.routing_state() == "fully_connected" and g2.missing_links() == []
    path = g2.shortest_path(a, b)
    assert path is not None
    assert path.length == nm(10) and path.via_count == 0 and path.layers == (0,)
    assert [(p.x, p.y, p.layer) for p in path.points] == [(0, 0, 0), (nm(10), 0, 0)]
    assert path.min_width == nm(0.2) and path.track_length == nm(10)
    assert g2.total_length() == nm(10)
    assert g2.distances_from(a)[g2.pad_nodes[b][0]] == nm(10)
    # the same pair the other way round
    back = g2.shortest_path(b, a)
    assert back is not None and back.length == nm(10) and back.src == b and back.dst == a


def test_partly_connected_and_components() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
            PartSpec("R3", [PadSpec("1", (0, 0), "N")], at=(10, 10)),
        ],
        tracks=[trk(0, 0, 10, 0), trk(20, 20, 25, 20)],
    )
    m = spec.model()
    g = m.net("N")
    assert g.routing_state() == "partly_connected"
    groups = g.pad_components()
    assert [len(x) for x in groups] == [2, 1]
    comps = g.components()
    assert len(comps) == 3  # two with pads and one floating track
    assert comps[0].track_length == nm(10) and comps[2].pads == ()
    assert [(x.a, x.b, x.distance) for x in g.missing_links()] == [
        (pad_of(m, "R2", "1"), pad_of(m, "R3", "1"), nm(10))
    ]
    assert m.routing_summary()["partly_connected"] == ["N"]


def test_end_inside_pad_and_straight_traversal() -> None:
    # R2 pad is 2 x 2 mm; the track ends 0.6 mm left of its centre, inside the pad
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N", size=(2, 2))], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 9.4, 0)],
    )
    m = spec.model()
    path = m.net("N").shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert path is not None
    assert [s.kind for s in path.steps] == ["track", "pad"]
    assert path.length == nm(10)
    # just outside the pad (and further than half the width from its edge): not connected
    spec.tracks[0] = trk(0, 0, 8.89, 0)
    m = spec.model()
    assert m.net("N").shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1")) is None


def test_track_touching_limit_by_width() -> None:
    # a 0.2 mm track ends 0.1 mm from the pad edge: its round end touches the pad
    for end, ok in ((8.9, True), (8.899, False)):
        spec = BoardSpec(
            parts=[
                PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
                PartSpec("R2", [PadSpec("1", (0, 0), "N", size=(2, 2))], at=(10, 0)),
            ],
            tracks=[trk(0, 0, end, 0)],
        )
        m = spec.model()
        got = m.net("N").shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
        assert (got is not None) is ok, end


def test_track_crossing_pad_connects_through_foot() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
            PartSpec("R3", [PadSpec("1", (0, 0), "N")], at=(5, 0.1)),
        ],
        tracks=[
            trk(0, 0, 10, 0),
        ],
    )
    m = spec.model()
    g = m.net("N")
    assert g.routing_state() == "fully_connected"
    path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R3", "1"))
    assert path is not None and path.length >= nm(5)


def test_t_junction_and_crossing_connect() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
            PartSpec("R3", [PadSpec("1", (0, 0), "N")], at=(4, 6)),
            PartSpec("R4", [PadSpec("1", (0, 0), "N")], at=(7, -3)),
        ],
        # R3 hangs off the main line at (4, 0); R4 line crosses the main line mid-span at (7, 0)
        tracks=[trk(0, 0, 10, 0), trk(4, 6, 4, 0), trk(7, -3, 7, 3)],
    )
    m = spec.model()
    g = m.net("N")
    assert g.routing_state() == "fully_connected"
    p = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R3", "1"))
    assert p is not None and p.length == nm(4) + nm(6)
    q = g.shortest_path(pad_of(m, "R3", "1"), pad_of(m, "R4", "1"))
    assert q is not None and q.length == nm(6) + nm(3) + nm(3)


def test_branch_dead_end_stub_limit_and_pad_branch() -> None:
    def build(stub: float) -> tuple[object, object, object]:
        spec = BoardSpec(
            parts=[
                PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
                PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(20, 0)),
            ],
            tracks=[trk(0, 0, 20, 0), trk(8, 0, 8, stub)],
        )
        m = spec.model()
        g = m.net("N")
        path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
        assert path is not None
        return m, g, path

    for stub, fires in ((2.501, True), (2.499, False)):
        _, g, path = build(stub)
        br = g.branches(path)  # type: ignore[attr-defined]
        assert len(br) == 1 and br[0].kind == "dead_end"
        assert br[0].length == nm(stub) and (br[0].length > nm(2.5)) is fires
        assert br[0].track_length == nm(stub)


def test_fly_by_pad_has_no_stub_but_branch_to_pad_does() -> None:
    # R3 sits on the trunk (track passes through its pad); R4 hangs on a 6 mm branch
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(20, 0)),
            PartSpec("R3", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
            PartSpec("R4", [PadSpec("1", (0, 0), "N")], at=(5, 6)),
        ],
        tracks=[trk(0, 0, 10, 0), trk(10, 0, 20, 0), trk(5, 0, 5, 6)],
    )
    m = spec.model()
    g = m.net("N")
    path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert path is not None and path.length == nm(20)
    br = g.branches(path)
    assert len(br) == 1
    assert br[0].kind == "branch" and br[0].end_pad == pad_of(m, "R4", "1") and br[0].length == nm(6)


def test_loop_in_net_reports_loop_branch() -> None:
    # two routes between R1 and R2: the longer one hangs off the trunk at both ends
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0), trk(2, 0, 2, 3), trk(2, 3, 8, 3), trk(8, 3, 8, 0)],
    )
    m = spec.model()
    g = m.net("N")
    path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert path is not None and path.length == nm(10)
    br = g.branches(path)
    assert [b.kind for b in br] == ["loop"] and len(br[0].attach) == 2


def test_via_route_layers_count_and_height() -> None:
    # R1 on top, R2 on the bottom; F.Cu track to a via, B.Cu track from it
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0), bottom=True),
        ],
        tracks=[trk(0, 0, 5, 0), trk(5, 0, 10, 0, layer="B.Cu")],
        vias=[via(5, 0)],
    )
    m = spec.model()
    g = m.net("N")
    path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert path is not None
    assert path.layers == (0, 1) and path.via_count == 1
    assert path.length == nm(5) + nm(1.6) + nm(5)
    assert [p.z for p in path.points] == [0, 0, nm(1.6), nm(1.6)]
    assert g.via_stubs(path)[0].length == 0  # through via used end to end


def test_via_height_from_stackup_and_via_stub() -> None:
    names = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N", layers=("F.Cu",))], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 5, 0), trk(5, 0, 10, 0, layer="In1.Cu"), trk(10, 0, 10, 0, layer="F.Cu")],
        vias=[via(5, 0), via(10, 0)],
        copper=names,
        core_mm=0.2,
    )
    m = spec.model()
    assert not m.z_default
    step = nm(0.2) + nm(0.035)
    assert m.z == (0, step, 2 * step, 3 * step)
    g = m.net("N")
    path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert path is not None and path.via_count == 2
    assert path.layers == (0, 1, 0)
    assert path.length == nm(5) + step + nm(5) + step
    stubs = g.via_stubs(path)
    assert [s.length for s in stubs] == [3 * step - step, 3 * step - step]


def test_via_stub_blind_via_has_none_beyond_span() -> None:
    names = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 5, 0), trk(5, 0, 10, 0, layer="In1.Cu"), trk(10, 0, 10, 0)],
        vias=[
            via(5, 0, layers=("F.Cu", "In1.Cu"), kind=ViaKind.BLIND_BURIED),
            via(10, 0, layers=("F.Cu", "In1.Cu"), kind=ViaKind.BLIND_BURIED),
        ],
        copper=names,
    )
    m = spec.model()
    g = m.net("N")
    path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert path is not None and path.via_count == 2
    assert [s.length for s in g.via_stubs(path)] == [0, 0]
    assert m.via_span(m.routing.vias[0]) == (0, 1)


def test_through_hole_pad_joins_layers() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec(
                "J1",
                [
                    PadSpec(
                        "1", (0, 0), "N", kind=PadKind.THT, shape=PadShape.CIRCLE, drill=0.8, size=(1.6, 1.6)
                    )
                ],
                at=(10, 0),
            ),
            PartSpec("R3", [PadSpec("1", (0, 0), "N")], at=(10, 8), bottom=True),
        ],
        tracks=[trk(0, 0, 10, 0), trk(10, 0, 10, 8, layer="B.Cu")],
    )
    m = spec.model()
    g = m.net("N")
    assert g.routing_state() == "fully_connected"
    path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R3", "1"))
    assert path is not None
    assert [s.kind for s in path.steps] == ["track", "barrel", "track"]
    assert path.length == nm(10) + nm(1.6) + nm(8) and path.via_count == 0


def test_via_in_pad_merges_and_via_on_track_side() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0), bottom=True),
        ],
        # via in the R1 pad, and a track on the bottom that only touches the via disc 0.2 mm off its centre
        tracks=[trk(0.3, 0.2, 10, 0, layer="B.Cu")],
        vias=[via(0, 0)],
    )
    m = spec.model()
    g = m.net("N")
    path = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert path is not None and path.via_count == 1
    assert path.layers == (0, 1)


def test_zone_solid_thermal_none_and_island_traversal() -> None:
    def board(mode_a: str, zone_mode: str = "thermal") -> BoardSpec:
        return BoardSpec(
            parts=[
                PartSpec("C1", [PadSpec("1", (0, 0), "GND", zone_connect=mode_a)], at=(2, 2)),
                PartSpec("C2", [PadSpec("1", (0, 0), "GND")], at=(8, 2)),
            ],
            zones=[zone("F.Cu", "GND", rect(0, 0, 10, 4), connect_pads=zone_mode)],  # type: ignore[arg-type]
        )

    m = board("inherit").model()
    g = m.net("GND")
    path = g.shortest_path(pad_of(m, "C1", "1"), pad_of(m, "C2", "1"))
    assert path is not None and path.length == nm(6) and [s.kind for s in path.steps] == ["zone"]
    assert path.zone_traversals == 1
    area = [a for a in g.areas if a.kind == "island"][0]
    assert set(area.link_modes) == {"thermal"}
    # the pad overrides the zone
    assert set([a for a in board("solid").model().net("GND").areas if a.kind == "island"][0].link_modes) == {
        "solid",
        "thermal",
    }
    assert board("none").model().net("GND").routing_state() == "unrouted"
    # zone says none, pad inherits: nothing connects
    assert board("inherit", "none").model().net("GND").routing_state() == "unrouted"
    # tht_only zone does not take SMD pads
    assert board("inherit", "tht_only").model().net("GND").routing_state() == "unrouted"


def test_zone_island_not_overlapping_stays_apart() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("C1", [PadSpec("1", (0, 0), "GND")], at=(2, 2)),
            PartSpec("C2", [PadSpec("1", (0, 0), "GND")], at=(8, 2)),
        ],
        zones=[zone("F.Cu", "GND", rect(0, 0, 4, 4), rect(6, 0, 10, 4))],
    )
    m = spec.model()
    assert m.net("GND").routing_state() == "unrouted"
    # a track bridging them on top connects
    spec.tracks.append(trk(2, 2, 8, 2, net="GND"))
    m = spec.model()
    p = m.net("GND").shortest_path(pad_of(m, "C1", "1"), pad_of(m, "C2", "1"))
    assert p is not None and p.length == nm(6)


def test_zone_via_to_inner_plane_and_hole_bridge() -> None:
    names = ("F.Cu", "In1.Cu", "B.Cu")
    # square with a square hole (fractured ring: a zero-width bridge joins the hole to the outer ring)
    ring = poly(
        (0, 0), (10, 0), (10, 10), (0, 10), (0, 5), (4, 5), (4, 6), (6, 6), (6, 4), (4, 4), (4, 5), (0, 5)
    )
    spec = BoardSpec(
        parts=[
            PartSpec("C1", [PadSpec("1", (0, 0), "GND")], at=(2, 2)),
            PartSpec("C2", [PadSpec("1", (0, 0), "GND")], at=(5, 5)),  # over the hole
            PartSpec("C3", [PadSpec("1", (0, 0), "GND")], at=(8, 8)),
        ],
        tracks=[trk(2, 2, 2, 2.5, net="GND"), trk(5, 5, 5, 5.5, net="GND"), trk(8, 8, 8, 8.5, net="GND")],
        vias=[via(2, 2.5, "GND"), via(5, 5.5, "GND"), via(8, 8.5, "GND")],
        zones=[zone("In1.Cu", "GND", ring)],
        copper=names,
    )
    m = spec.model()
    g = m.net("GND")
    c1, c2, c3 = (pad_of(m, f"C{i}", "1") for i in (1, 2, 3))
    assert g.connected(c1, c3) and not g.connected(c1, c2)
    assert g.pad_components() == [(c1, c3), (c2,)]
    p = g.shortest_path(c1, c3)
    assert p is not None and p.via_count == 2 and p.zone_traversals == 1
    assert p.layers == (0, 1, 0)


def test_arc_connects_and_length_is_chord_sum() -> None:
    r = 5.0
    arc = Arc(P(r, 0), P(r * 0.70710678, r * 0.70710678), P(0, r), nm(0.2), "F.Cu", "N")
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(r, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(0, r)),
        ],
        arcs=[arc],
    )
    m = spec.model()
    g = m.net("N")
    p = g.shortest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert p is not None
    assert abs(p.length - 3.141592653589793 * r / 2 * 1e6) < 3_000
    # the part of the arc inside a pad is crossed straight, so the path is at most the chord sum
    chords = g.total_length()
    assert chords == polyline_length(m.arc_points(0))
    assert chords - 1_000 <= p.length <= chords
    assert {s.kind for s in p.steps} <= {"arc", "pad"} and sum(s.kind == "arc" for s in p.steps) >= 4


def test_widest_path_picks_wide_route_then_narrow_when_alone() -> None:
    def spec(with_wide: bool) -> BoardSpec:
        tracks = [trk(0, 0, 10, 0, w=0.3)]  # direct, narrow
        if with_wide:
            tracks += [trk(0, 0, 0, 4, w=2.0), trk(0, 4, 10, 4, w=2.0), trk(10, 4, 10, 0, w=2.0)]
        return BoardSpec(
            parts=[
                PartSpec("R1", [PadSpec("1", (0, 0), "N", size=(2.5, 2.5))], at=(0, 0)),
                PartSpec("R2", [PadSpec("1", (0, 0), "N", size=(2.5, 2.5))], at=(10, 0)),
            ],
            tracks=tracks,
        )

    m = spec(True).model()
    g = m.net("N")
    a, b = pad_of(m, "R1", "1"), pad_of(m, "R2", "1")
    w = g.widest_path(a, b)
    assert w is not None and w.bottleneck == nm(2.0) and w.path.min_width == nm(2.0)
    assert w.path.length == nm(4) + nm(10) + nm(4)
    assert g.shortest_path(a, b).length == nm(10)  # type: ignore[union-attr]
    m = spec(False).model()
    w = m.net("N").widest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert w is not None and w.bottleneck == nm(0.3) and w.path.length == nm(10)


def test_widest_path_ties_by_length_and_pad_only_connection() -> None:
    # two equal-width routes: the shorter wins
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N", size=(1, 1))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N", size=(1, 1))], at=(10, 0)),
        ],
        tracks=[
            trk(0, 0, 10, 0, w=0.5),
            trk(0, 0, 0, 3, w=0.5),
            trk(0, 3, 10, 3, w=0.5),
            trk(10, 3, 10, 0, w=0.5),
        ],
    )
    m = spec.model()
    w = m.net("N").widest_path(pad_of(m, "R1", "1"), pad_of(m, "R2", "1"))
    assert w is not None and w.path.length == nm(10) and w.bottleneck == nm(0.5)
    # pads that overlap each other directly: no width-limited piece
    spec2 = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N", size=(1, 1))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N", size=(1, 1))], at=(0.5, 0)),
        ]
    )
    m2 = spec2.model()
    w2 = m2.net("N").widest_path(pad_of(m2, "R1", "1"), pad_of(m2, "R2", "1"))
    assert w2 is not None and w2.bottleneck is None and w2.path.length == nm(0.5)


def test_pad_sets_pick_the_closest_pair() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "N"), PadSpec("2", (0, 3), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 3)),
        ],
        tracks=[trk(0, 0, 10, 0), trk(10, 0, 10, 3), trk(0, 3, 10, 3), trk(0, 0, 0, 3)],
    )
    m = spec.model()
    g = m.net("N")
    u = m.find_pads("U1", "1") + m.find_pads("U1", "2")
    p = g.shortest_path(u, pad_of(m, "R2", "1"))
    assert p is not None and p.length == nm(10) and p.src == pad_of(m, "U1", "2")


def test_total_length_by_layer() -> None:
    spec = BoardSpec(
        parts=[PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0))],
        tracks=[trk(0, 0, 3, 4), trk(3, 4, 3, 10, layer="B.Cu")],
    )
    g = spec.model().net("N")
    assert g.total_length() == nm(5) + nm(6)
    assert g.length_by_layer == {0: nm(5), 1: nm(6)}


def test_different_nets_never_connect() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "A")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "A")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net="B")],
    )
    m = spec.model()
    assert m.net("A").routing_state() == "unrouted"
    assert m.net("B").routing_state() == "no_pads"


def test_collinear_split_changes_length_by_at_most_rounding() -> None:
    whole = BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), "N")], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), "N")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0)],
    )
    split = BoardSpec(parts=whole.parts, tracks=[trk(0, 0, 4, 0), trk(4, 0, 10, 0)])
    la = whole.model().net("N")
    lb = split.model().net("N")
    ma, mb = whole.model(), split.model()
    a = la.shortest_path(pad_of(ma, "R1", "1"), pad_of(ma, "R2", "1"))
    b = lb.shortest_path(pad_of(mb, "R1", "1"), pad_of(mb, "R2", "1"))
    assert a is not None and b is not None and a.length == b.length == nm(10)
    # the same through an interior grid point of a diagonal track: within 1 nm per split
    d1 = BoardSpec(parts=whole.parts, tracks=[Track(P(0, 0), (9_000_000, 3_000_000), nm(0.2), "F.Cu", "N")])
    d2 = BoardSpec(
        parts=whole.parts,
        tracks=[
            Track(P(0, 0), (3_000_000, 1_000_000), nm(0.2), "F.Cu", "N"),
            Track((3_000_000, 1_000_000), (9_000_000, 3_000_000), nm(0.2), "F.Cu", "N"),
        ],
    )
    t1 = d1.model().net("N").total_length()
    t2 = d2.model().net("N").total_length()
    assert abs(t1 - t2) <= 1
