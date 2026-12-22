"""The zone helpers PART-AD, AN-DIG-UNDER and GND-POLICY export equal what the rules use internally."""

from __future__ import annotations

import pytest
from mixed_support import BoardSpec as MixedBoard
from mixed_support import PadSpec as MixedPad
from mixed_support import PartSpec as MixedPart
from mixed_support import entry, facts_of, finish, trk
from part_ad_support import BOARDS, _complement_board, isolator_board, mixed_board
from routed_board_builder import BoardSpec, PadSpec, PartSpec, poly, rect, zone
from soft_board_builder import MM, prepared, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, Placement
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import an_dig_under as adu
from copperlint.rules.builtin import gnd_policy as gp
from copperlint.rules.builtin import part_ad as pa

PART_AD = pa.PartAd()


def part_ad_ctx(static: object) -> RuleContext:
    ctx = RuleContext("PART-AD", 1.0, {})
    ctx.facts = simple_facts(static)  # type: ignore[arg-type]
    return ctx


@pytest.mark.parametrize("make", BOARDS)
def test_part_ad_exports_equal_the_rule_state(make) -> None:  # noqa: ANN001
    static, pl, it = make()
    state = prepared(PART_AD, static, pl, intent=it)
    ctx = part_ad_ctx(static)
    zones = pa.zone_regions(static, pl, it, ctx)
    assert tuple(s for s, _ in zones) == state.specs
    assert tuple(r for _, r in zones) == state.regions
    assert pa.foreign_nets(static, pl, it, ctx) == {s.pid: s.foreign for s in state.specs}
    cost = pa.zone_cost(static, it, ctx)
    assert (cost.min_net_nm, cost.l0) == (state.min_net, state.l0)


def test_net_relations_on_the_two_kind_board() -> None:
    static, pl, it = mixed_board()
    rel = pa.net_relations(static, pl, it, part_ad_ctx(static))
    assert rel["ANA"] == {
        "N1": "crossing", "N2": "own", "N3": "foreign", "N4": "crossing", "N5": "own", "N7": "foreign",
    }  # fmt: skip
    # an analog member and ANA's boundary part B1: B1 is not DIG's, so the net is foreign to DIG
    assert rel["DIG"]["N5"] == "foreign"
    assert rel["DIG"]["N3"] == "crossing"
    # a net the lint calls foreign is foreign here, and nothing else is
    foreign = pa.foreign_nets(static, pl, it, part_ad_ctx(static))
    for pid, nets in rel.items():
        assert tuple(n for n, r in nets.items() if r == "foreign") == foreign[pid]


def test_net_relations_in_complement_mode() -> None:
    static, pl, it = _complement_board()
    assert pa.net_relations(static, pl, it, part_ad_ctx(static))["ANA"] == {
        "L": "foreign", "N1": "crossing", "N2": "crossing", "SIG": "crossing",
    }  # fmt: skip


def test_is_foreign_is_the_rule_test() -> None:
    kinds = {"analog": {1, 2}, "digital": {3, 4}}
    assert pa.is_foreign([3, 5], {1, 2}, {9}, kinds, "analog", False)
    assert not pa.is_foreign([3, 9], {1, 2}, {9}, kinds, "analog", False)  # a boundary part
    assert not pa.is_foreign([5, 6], {1, 2}, {9}, kinds, "analog", False)  # unassigned parts only
    assert pa.is_foreign([5, 6], {1, 2}, {9}, kinds, "analog", True)  # complement mode
    assert not pa.is_foreign([1, 5], {1, 2}, {9}, kinds, "analog", True)
    # a boundary part of another partition does not make the net local
    assert pa.is_foreign([3, 9], {1, 2}, set(), kinds, "analog", False)
    assert pa.is_foreign([5, 9], {1, 2}, set(), kinds, "analog", True)


@pytest.mark.parametrize(
    ("boundary_of", "ana", "dig"),
    [
        (("DIG",), "foreign", "own"),  # an isolator on the digital side only: the net is foreign to ANA
        (("ANA",), "crossing", "crossing"),  # ANA's own boundary part: the net is local to ANA
        (("ANA", "DIG"), "crossing", "own"),
    ],
)
def test_relations_follow_the_partition_own_boundary_parts(
    boundary_of: tuple[str, ...], ana: str, dig: str
) -> None:
    static, pl, it = isolator_board(boundary_of)
    rel = pa.net_relations(static, pl, it, part_ad_ctx(static))
    assert (rel["ANA"]["SPI"], rel["DIG"]["SPI"]) == (ana, dig)
    foreign = pa.foreign_nets(static, pl, it, part_ad_ctx(static))
    assert ("SPI" in foreign["ANA"]) is (ana == "foreign")


def test_net_cost() -> None:
    assert pa.net_cost(0, 1_000_000) == 1.0
    assert pa.net_cost(500_000, 1_000_000) == pytest.approx(1.5)
    assert pa.net_cost(500_000, 0) == 1.0


def test_an_dig_under_exports() -> None:
    spec = MixedBoard(
        parts=[
            MixedPart("U1", [MixedPad("1", (0, 0), "AIN"), MixedPad("2", (1, 0), "SCLK")], at=(10, 10)),
            MixedPart("U2", [MixedPad("1", (0, 0), "CLK"), MixedPad("2", (1, 0), "SCLK")], at=(40, 10)),
        ],
        tracks=[trk(5, 12, 15, 12, w=0.2, layer="F.Cu", net="CLK")],
    )
    static, pl, _ = finish(spec, courtyards={"U1": 3})
    it = {"data_converters": [entry(id="ADC1", part="U1", analog_pins=["U1.1"], digital_pins=["U1.2"])]}
    ctx = RuleContext("AN-DIG-UNDER", 1.0, {}, facts=facts_of(static, {"U1": "ic", "U2": "ic"}))
    (sub,) = adu.subjects(static, it, ctx)
    fp = static.footprints[sub.row]
    assert (fp.ref, sub.why) == ("U1", "converter")
    assert adu.foreign_digital_nets(fp, {"SCLK", "CLK", "AIN"}) == (
        "CLK",
    )  # AIN and SCLK are on U1's own pads
    assert adu.body_cost(6_000_000, 0) == pytest.approx(6.0)
    assert adu.body_cost(3_000_000, 2_000_000) == pytest.approx(0.5)
    (body,) = adu.body_polygons(static, pl, sub)
    assert int(body.pts.min(axis=0)[0]) == 7 * MM  # the courtyard reaches 3 mm left of the part


def test_gnd_policy_bridge_exports() -> None:
    ring = poly(
        (0, 0), (19.8, 0), (19.8, 10), (20.2, 10), (20.2, 0), (40, 0), (40, 40),
        (20.2, 40), (20.2, 12), (19.8, 12), (19.8, 40), (0, 40),
    )  # fmt: skip
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), None, size=(1, 1))], at=(30, 30)),
            PartSpec("U2", [PadSpec("1", (0, 0), None, size=(1, 1))], at=(5, 5)),
        ],
        zones=[zone("B.Cu", "GND", ring)],
        copper=("F.Cu", "B.Cu"),
        outline=rect(0, 0, 40, 40),
    )
    static, pl, _ = spec.build()
    entry_ = {
        "id": "analog", "kind": "analog", "components": ["U2"], "ground_policy": "split_at_boundary",
        "provenance": {"source": "test"}, "status": "approved", "boundary_components": ["U1"],
        "region_mm": [[-10, -10], [20, -10], [20, 50], [-10, 50]],
    }  # fmt: skip
    it = {"partitions": [entry_]}
    ctx = RuleContext("GND-POLICY", 1.0, {}, facts=simple_facts(static))
    assert gp.bridge_margin(static, it, ctx) == 1_000_000
    wins = gp.bridge_windows(static, pl, it, ctx)
    assert list(wins) == ["analog"] and len(wins["analog"]) == 1
    rings = gp.window_rings(wins["analog"], 1_000_000)
    assert rings.margin == 1_000_000  # the margin lives in the windows: one value for box and distance
    assert gp.in_windows(rings, (30 * MM, 30 * MM))  # inside the courtyard
    edge = 30 * MM + 500_000  # the pad box stands in for the courtyard: it ends 0.5 mm right of the centre
    assert gp.in_windows(rings, (edge + 1_000_000, 30 * MM))  # the margin counts
    assert not gp.in_windows(rings, (edge + 1_000_001, 30 * MM))
    assert not gp.in_windows(rings, (30 * MM, 35 * MM))
    assert not gp.in_windows(gp.window_rings([], 1_000_000), (30 * MM, 30 * MM))
    wide = gp.window_rings(wins["analog"], 2_000_000)
    assert gp.in_windows(wide, (edge + 2_000_000, 30 * MM))  # a wider margin widens box and distance together
    assert not gp.in_windows(wide, (edge + 2_000_001, 30 * MM))


def _bridge_board() -> tuple[BoardStatic, Placement]:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AGND", size=(1, 1))], at=(30, 30)),
            PartSpec(
                "FB1",
                [PadSpec("1", (0, 0), "AGND", size=(1, 1)), PadSpec("2", (2, 0), "DGND", size=(1, 1))],
                at=(10, 10),
            ),
            PartSpec("U2", [PadSpec("1", (0, 0), "DGND", size=(1, 1))], at=(5, 5)),
        ],
        copper=("F.Cu", "B.Cu"),
        outline=rect(0, 0, 40, 40),
    )  # fmt: skip
    static, pl, _ = spec.build()
    return static, pl


def _part(pid: str, kind: str, comps: list[str], **more: object) -> dict[str, object]:
    return {
        "id": pid, "kind": kind, "components": comps, "status": "approved",
        "provenance": {"source": "test"}, **more,
    }  # fmt: skip


def _bridge(parts: list[str], role: str = "analog") -> dict[str, object]:
    return {
        "id": "GD1", "provenance": {"source": "test"}, "status": "approved",
        "domains": [{"name": "a", "role": role, "nets": ["AGND"]}, {"name": "d", "nets": ["DGND"]}],
        "bridge": {"parts": parts},
    }  # fmt: skip


def test_bridge_windows_cover_partitions_without_ground_policy_or_region() -> None:
    static, pl = _bridge_board()
    it = {
        "partitions": [
            _part("ana", "analog", ["U1"], boundary_components=["FB1"]),
            _part("dig", "digital", ["U2"]),
        ]
    }
    ctx = RuleContext("GND-POLICY", 1.0, {}, facts=simple_facts(static))
    wins = gp.bridge_windows(static, pl, it, ctx)
    assert list(wins) == ["ana", "dig"]  # keyed by every partition PART-AD sees, no policy or region needed
    assert len(wins["ana"]) == 1 and wins["dig"] == ()


def test_bridge_windows_add_the_ground_domain_bridge_parts_by_role() -> None:
    static, pl = _bridge_board()
    solid = {"ground_policy": "solid_partitioned"}
    parts = [
        _part("ana", "analog", ["U1"], **solid),
        _part("dig", "digital", ["U2"], boundary_components=[], **solid),
    ]
    ctx = RuleContext("GND-POLICY", 1.0, {}, facts=simple_facts(static))
    wins = gp.bridge_windows(static, pl, {"partitions": parts, "ground_domains": [_bridge(["FB1"])]}, ctx)
    assert (
        len(wins["ana"]) == 1 and wins["dig"] == ()
    )  # the domain with role analog gives its bridge to analog
    wins = gp.bridge_windows(
        static, pl, {"partitions": parts, "ground_domains": [_bridge(["FB1"], "digital")]}, ctx
    )
    assert wins["ana"] == () and len(wins["dig"]) == 1
    both = {
        "partitions": [_part("ana", "analog", ["U1"], boundary_components=["FB1"], **solid)],
        "ground_domains": [_bridge(["FB1"])],
    }
    assert len(gp.bridge_windows(static, pl, both, ctx)["ana"]) == 1  # one part, one window
    for more in ({}, {"ground_policy": "split_at_boundary"}):  # no pour opens at a bridge part there
        it = {"partitions": [_part("ana", "analog", ["U1"], **more)], "ground_domains": [_bridge(["FB1"])]}
        assert gp.bridge_windows(static, pl, it, ctx)["ana"] == ()


def test_relations_none_in_complement_mode_and_own_on_a_boundary_part() -> None:
    static, pl, it = mixed_board()
    # B1 is a boundary part of ANA: N5 sits on A2 (member) and B1 (boundary), so it is own to ANA; B1 is not
    # DIG's, so to DIG it is an analog net, foreign
    rel = pa.net_relations(static, pl, it, part_ad_ctx(static))
    assert rel["ANA"]["N5"] == "own" and rel["DIG"]["N5"] == "foreign"
    static, pl, it = _complement_board()
    one = pa.net_relations(static, pl, it, part_ad_ctx(static))["ANA"]
    assert set(one.values()) <= {
        "own",
        "crossing",
        "foreign",
    }  # complement mode: every net has a pin somewhere


def test_one_layout_serves_every_export() -> None:
    static, pl, it = mixed_board()
    ctx = part_ad_ctx(static)
    lay = pa.zone_layout(static, pl, it, ctx)
    assert pa.relations_of(lay) == pa.net_relations(static, pl, it, part_ad_ctx(static))
    for pid, nets in pa.mst_inside(static, lay).items():
        assert set(nets) <= set(pa.foreign_nets(static, pl, it, part_ad_ctx(static))[pid])


def test_the_placers_delta_term_is_the_nets_cost() -> None:
    """``delta_cost`` sums ``1 + depth / L0`` per item; one item of depth d costs ``net_cost(d, L0)``."""
    static, pl, it = _complement_board()
    state = prepared(PART_AD, static, pl, intent=it)
    for depth in (0, 1, 500_000, 7 * MM):
        assert pa._soft(state, (1, depth, 0, 0)) == pa.net_cost(depth, state.l0)  # pyright: ignore[reportPrivateUsage]
        assert pa.length_cost(depth, state.l0) + 1.0 == pa.net_cost(depth, state.l0)
