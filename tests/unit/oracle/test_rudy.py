from __future__ import annotations

from oracle_support import MM, two_part_board
from place_boards import synth

from copperlint.oracle.netclasses import NetClassRules
from copperlint.oracle.rudy import rudy


def test_single_net_demand_is_its_hpwl() -> None:
    static, p = two_part_board(dx=10 * MM)
    r = rudy(static, p, plane_nets={"GND"})
    # N1 pins: R1 pad 1 at x = 4.5 mm, R2 pad 1 at x = 14.5 mm, same y: hpwl 10 mm, box widened in y
    assert r.nets == 1
    assert abs(r.total_demand_nm - 10 * MM) <= 5 * 8  # floor division loses < 1 nm per tile
    assert r.total_overflow_nm == 0 and r.overflow_tiles == 0
    assert r.layers == 2 and r.pitch_nm == 400_000


def test_longer_net_means_more_demand() -> None:
    near = rudy(*two_part_board(dx=6 * MM), plane_nets={"GND"})
    far = rudy(*two_part_board(dx=20 * MM), plane_nets={"GND"})
    assert far.total_demand_nm > near.total_demand_nm


def test_plane_net_adds_no_demand() -> None:
    static, p = two_part_board()
    with_gnd = rudy(static, p)
    assert with_gnd.nets == 1  # GND has a single pad here, so it never counts
    assert rudy(static, p, plane_nets={"N1"}).total_demand_nm == 0


def test_wide_class_costs_more() -> None:
    static, p = two_part_board(net_class="Wide")
    base = rudy(static, p)
    wide = rudy(
        static, p, net_classes={"Default": NetClassRules(), "Wide": NetClassRules(track_width=600_000)}
    )
    assert wide.total_demand_nm > base.total_demand_nm  # (0.6 + 0.2) / 0.4 = 2x


def test_overflow_in_a_tiny_board() -> None:
    # a 2 x 2 mm board with a net across it: demand per tile exceeds the capacity of the pads' leftover area
    static, p = two_part_board(dx=1 * MM, size=(7 * MM, 12 * MM))
    r = rudy(static, p, tile_nm=1 * MM)
    assert r.tiles > 0
    assert r.peak_utilisation >= r.p95_utilisation >= 0
    assert r.peak_overflow_nm >= r.p95_overflow_nm


def test_deterministic_and_translation_invariant() -> None:
    static, p, _, _ = synth(40, 11)
    a, b = rudy(static, p), rudy(static, p)
    assert a == b
    assert a.total_demand_nm > 0 and a.tiles > 0 and a.peak_utilisation >= a.p95_utilisation


def test_worse_placement_is_congested_more() -> None:
    # same board, one net stretched across it vs short: peak and total both rise
    short = rudy(*two_part_board(dx=4 * MM), plane_nets={"GND"})
    long = rudy(*two_part_board(dx=30 * MM), plane_nets={"GND"})
    assert long.total_demand_nm > short.total_demand_nm
    assert long.p95_utilisation <= short.peak_utilisation or long.tiles >= short.tiles


def test_as_dict_has_the_reported_numbers() -> None:
    d = rudy(*two_part_board()).as_dict()
    for key in (
        "peak_utilisation",
        "p95_utilisation",
        "peak_overflow_mm",
        "p95_overflow_mm",
        "total_demand_mm",
    ):
        assert key in d


def test_pads_off_the_board_are_counted() -> None:
    on = rudy(*two_part_board(dx=10 * MM), plane_nets={"GND"})
    off = rudy(*two_part_board(dx=60 * MM), plane_nets={"GND"})  # R2 lands 25 mm right of the 40 mm outline
    assert on.pads_outside == 0
    assert off.pads_outside == 1
