"""Copper meeting a pad's contact ring (the quantity a copper-symmetry rule needs)."""

from __future__ import annotations

from synth import BoardSpec, PadSpec, PartSpec, nm, pad_of, rect, trk, zone

DELTA = nm(0.05)


def chip(**kw: object) -> BoardSpec:
    """0402-like part: pad 1 at (0, 0) and pad 2 at (1, 0), 0.6 mm squares, nets A and B."""
    return BoardSpec(
        parts=[PartSpec("C1", [PadSpec("1", (0, 0), "A"), PadSpec("2", (1, 0), "B")], at=(5, 5))],
        **kw,  # type: ignore[arg-type]
    )


def widths(spec: BoardSpec) -> tuple[int, int]:
    m = spec.model()
    return m.contact_width(pad_of(m, "C1", "1"), DELTA), m.contact_width(pad_of(m, "C1", "2"), DELTA)


def test_trace_width_is_the_contact_width() -> None:
    spec = chip(tracks=[trk(5, 5, 1, 5, w=0.2, net="A"), trk(6, 5, 9, 5, w=0.4, net="B")])
    assert widths(spec) == (nm(0.2), nm(0.4))
    # a perpendicular trace of 0.401 mm: ratio just over 2.0 against 0.2
    spec = chip(tracks=[trk(5, 5, 1, 5, w=0.2, net="A"), trk(6, 5, 9, 5, w=0.401, net="B")])
    assert widths(spec) == (nm(0.2), nm(0.401))


def test_only_same_net_copper_counts_and_unconnected_pad_is_zero() -> None:
    spec = chip(tracks=[trk(5, 5, 1, 5, w=0.2, net="A"), trk(6, 5, 9, 5, w=0.4, net="OTHER")])
    assert widths(spec) == (nm(0.2), 0)


def test_solid_pour_covers_all_but_the_open_side() -> None:
    # the ring around pad 2 is 0.7 mm square (2.8 mm long); the pour starts 0.15 mm inside its left edge
    pour = zone("F.Cu", "B", rect(5.8, -20, 30, 30))
    spec = chip(tracks=[trk(5, 5, 1, 5, w=0.2, net="A")], zones=[pour])
    assert widths(spec) == (nm(0.2), nm(0.55) + nm(0.55) + nm(0.7))


def test_thermal_relief_counts_only_the_spokes() -> None:
    spokes = [
        zone("F.Cu", "B", rect(2, 4.75, 5.7, 5.25), rect(6.3, 4.75, 10, 5.25)),  # two 0.5 mm spokes
    ]
    spec = chip(tracks=[trk(5, 5, 1, 5, w=0.5, net="A")], zones=spokes)
    a, b = widths(spec)
    assert a == nm(0.5) and b == nm(1.0)  # ratio 2.0 against the 0.5 mm trace


def test_contact_ring_follows_rotation() -> None:
    spec = chip(tracks=[trk(6, 5, 6, 9, w=0.3, net="B")])
    spec.parts[0].rot_deg = 90
    m = spec.model()
    ring = m.contact_ring(pad_of(m, "C1", "2"), DELTA)
    xs = sorted({p[0] for p in ring})
    ys = sorted({p[1] for p in ring})
    assert xs[-1] - xs[0] == nm(0.7) and ys[-1] - ys[0] == nm(0.7)


def test_teardrop_fill_widens_the_contact_but_is_no_plane() -> None:
    # a teardrop of the pad's net flaring over the ring edge: 0.5 mm wide where it crosses
    drop = zone("F.Cu", "A", rect(2, 4.75, 4.7, 5.25), teardrop=True)
    spec = chip(tracks=[trk(5, 5, 1, 5, w=0.2, net="A")], zones=[drop])
    m = spec.model()
    assert m.contact_width(pad_of(m, "C1", "1"), DELTA) == nm(0.5)
    assert m.islands_on(0) == []
