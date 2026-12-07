"""Corpus statistics on small synthetic boards: every statistic has an exact expected value."""

from __future__ import annotations

import math

import numpy as np
import pytest

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Net,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    StackLayer,
    StackUp,
)
from copperlint.tools import corpus_stats as cs

MM = 1_000_000


def _rect(x0: float, y0: float, x1: float, y1: float) -> Polygon:
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return Polygon(np.array([[round(a * MM), round(b * MM)] for a, b in pts], dtype=np.int64))


def _pad(num: str, dx: float, net: str | None, pintype: str | None = None, fn: str | None = None) -> Pad:
    return Pad(
        number=num,
        kind=PadKind.SMD,
        shape=PadShape.RECT,
        at=(round(dx * MM), 0),
        angle=0,
        size=(500_000, 500_000),
        layers=("F.Cu",),
        net=net,
        pintype=pintype,
        pinfunction=fn,
    )


class Board:
    """Collects parts, then builds a BoardStatic and Placement."""

    def __init__(self, outline: Polygon | None = None) -> None:
        self.parts: list[tuple[Footprint, int, int, int]] = []
        self.nets: set[str] = set()
        self.outline = outline or _rect(0, 0, 100, 100)

    def add(
        self,
        ref: str,
        lib: str,
        value: str,
        pads: list[Pad],
        at: tuple[float, float],
        *,
        side: int = 0,
        half: float = 0.5,
        height_mm: float | None = None,
        attrs: tuple[str, ...] = (),
    ) -> None:
        for p in pads:
            if p.net:
                self.nets.add(p.net)
        fp = Footprint(
            ref=ref,
            fp_uuid=f"u-{ref}",
            lib_id=lib,
            pads=tuple(pads),
            courtyard_mount=(_rect(-half, -half, half, half),) if half > 0 else (),
            fields=(("Value", value),),
            attributes=attrs,
            height=None if height_mm is None else round(height_mm * MM),
        )
        self.parts.append((fp, round(at[0] * MM), round(at[1] * MM), side))

    def build(self) -> tuple[BoardStatic, Placement, dict[str, float]]:
        parts = sorted(self.parts, key=lambda t: t[0].key)
        static = BoardStatic(
            footprints=tuple(p[0] for p in parts),
            nets=tuple(Net(n) for n in sorted(self.nets)),
            stackup=StackUp((StackLayer("F.Cu", "copper"), StackLayer("B.Cu", "copper")), 1_600_000),
        )
        place = Placement(
            x=np.array([p[1] for p in parts], dtype=np.int64),
            y=np.array([p[2] for p in parts], dtype=np.int64),
            rot=np.zeros(len(parts), dtype=np.int64),
            side=np.array([p[3] for p in parts], dtype=np.int8),
            locked=np.zeros(len(parts), dtype=np.bool_),
            outline=Outline(self.outline),
        )
        heights = {p[0].key: p[0].height / MM for p in parts if p[0].height}
        return static, place, heights

    def measure(self) -> tuple[dict[str, list[float]], dict[str, float]]:
        static, place, heights = self.build()
        return cs.measure_board(static, place, heights_mm=heights)


def _ic(b: Board, at: tuple[float, float] = (50, 50), side: int = 0) -> None:
    b.add(
        "U1",
        "Package_QFP:LQFP-48",
        "MCU",
        [
            _pad("1", 0, "+3V3", "power_in", "VDD"),
            _pad("2", 1, "GND", "power_in", "VSS"),
            _pad("3", 2, "OSC_IN", "input", "PH0"),
            _pad("4", 3, "OSC_OUT", "output", "PH1"),
        ],
        at,
        side=side,
        half=3,
    )


def _cap(
    b: Board, ref: str, value: str, at: tuple[float, float], nets: tuple[str, str], side: int = 0
) -> None:
    b.add(
        ref,
        "Capacitor_SMD:C_0402",
        value,
        [_pad("1", -0.5, nets[0]), _pad("2", 0.5, nets[1])],
        at,
        side=side,
        half=0.6,
    )


# --------------------------------------------------------------------------- value parsing


@pytest.mark.parametrize(
    ("text", "farad"),
    [
        ("100n", 1e-7),
        ("100nF", 1e-7),
        ("4u7", 4.7e-6),
        ("0.1uF", 1e-7),
        ("u1", 1e-7),
        ("22pF", 2.2e-11),
        ("10µF", 1e-5),
    ],
)
def test_parse_capacitance(text: str, farad: float) -> None:
    got = cs.parse_capacitance(text)
    assert got is not None
    assert got == pytest.approx(farad)


@pytest.mark.parametrize("text", ["10k", "", "LM1117", "100"])
def test_parse_capacitance_rejects(text: str) -> None:
    assert cs.parse_capacitance(text) is None


# --------------------------------------------------------------------------- decap distance


def test_decap_same_side_split_by_value() -> None:
    b = Board()
    _ic(b)
    # supply pad of the IC at x = 50 (offset 0); a cap pad "1" sits 0.5 mm left of its origin.
    _cap(b, "C1", "100nF", (53.5, 50), ("GND", "+3V3"))  # +3V3 pad at x = 54.0 -> 4.0 mm
    _cap(b, "C2", "1uF", (47.5, 50), ("+3V3", "GND"))  # +3V3 pad at x = 47.0 -> 3.0 mm
    lists, _ = b.measure()
    assert lists["decap_pin.same.le100n"] == [pytest.approx(4.0)]
    assert lists["decap_pin.same.gt100n"] == [pytest.approx(3.0)]
    assert lists["decap_pin_near.same.le100n"] == [pytest.approx(4.0)]


def test_decap_beyond_near_limit_is_not_near() -> None:
    b = Board()
    _ic(b)
    _cap(b, "C1", "100nF", (60, 50), ("GND", "+3V3"))
    lists, _ = b.measure()
    assert lists["decap_pin.same.le100n"] == [pytest.approx(10.5)]
    assert "decap_pin_near.same.le100n" not in lists


def test_decap_opposite_side_planar_and_through() -> None:
    b = Board()
    _ic(b)
    _cap(b, "C1", "100nF", (50.5, 50), ("GND", "+3V3"), side=1)  # supply pad directly under pin 1
    lists, _ = b.measure()
    # mirroring a bottom part flips y only: the supply pad stays at x = 51.0, 1.0 mm from pin 1
    assert lists["decap_pin.opp.le100n"] == [pytest.approx(1.0)]
    assert lists["decap_pin_through.opp.le100n"] == [pytest.approx(math.hypot(1.0, 1.6))]


def test_decap_between_signal_nets_or_polarised_is_ignored() -> None:
    b = Board()
    _ic(b)
    _cap(b, "C1", "100nF", (53.5, 50), ("OSC_IN", "GND"))
    b.add(
        "C2",
        "Capacitor_SMD:CP_Elec_6.3x5.4",
        "100uF",
        [_pad("1", -0.5, "GND"), _pad("2", 0.5, "+3V3")],
        (53, 55),
    )
    lists, _ = b.measure()
    assert not any(k.startswith("decap_pin") for k in lists)


def test_decap_without_pin_data_uses_every_ic_pad_on_the_supply_net() -> None:
    b = Board()
    b.add(
        "U1",
        "Package_SO:SOIC-8",
        "IC",
        [_pad("1", 0, "+3V3"), _pad("2", 1, "GND"), _pad("3", 2, "X")],
        (50, 50),
        half=3,
    )
    _cap(b, "C1", "100nF", (52.5, 50), ("GND", "+3V3"))  # +3V3 pad at x = 53.0 -> 3.0 mm
    lists, _ = b.measure()
    assert lists["decap_pin.same.le100n"] == [pytest.approx(3.0)]


# --------------------------------------------------------------------------- crystal


def _crystal(b: Board, at: tuple[float, float]) -> None:
    b.add(
        "Y1",
        "Crystal:Crystal_SMD_3215",
        "32.768k",
        [_pad("1", -1, "OSC_IN"), _pad("2", 1, "OSC_OUT")],
        at,
        half=1.5,
    )


def test_crystal_to_clock_pins_and_load_caps() -> None:
    b = Board()
    _ic(b)  # OSC_IN pad at x = 52, OSC_OUT pad at x = 53
    _crystal(b, (60, 50))  # pads at x = 59 (IN), 61 (OUT)
    _cap(b, "C1", "12pF", (57.5, 52), ("GND", "OSC_IN"))  # OSC_IN pad at x = 58.0, y = 52
    lists, _ = b.measure()
    assert sorted(lists["xtal_clock.same"]) == [pytest.approx(7.0), pytest.approx(8.0)]
    assert lists["load_cap_xtal.same"] == [pytest.approx(math.hypot(1.0, 2.0))]


def test_crystal_opposite_side_and_active_oscillator() -> None:
    b = Board()
    _ic(b)
    _crystal(b, (60, 50))
    lists, _ = b.measure()
    assert "xtal_clock.opp" not in lists
    b2 = Board()
    _ic(b2, side=1)
    _crystal(b2, (60, 50))
    lists2, _ = b2.measure()
    assert sorted(lists2["xtal_clock.opp"]) == [pytest.approx(7.0), pytest.approx(8.0)]
    # a crystal-like part with a supply pin is an oscillator module, not a crystal
    b3 = Board()
    _ic(b3)
    b3.add(
        "Y1",
        "Crystal:Crystal_SMD_3215",
        "X",
        [_pad("1", 0, "OSC_IN", "power_in"), _pad("2", 1, "OSC_OUT")],
        (60, 50),
    )
    assert not any(k.startswith("xtal") for k in b3.measure()[0])


# --------------------------------------------------------------------------- courtyard gaps


def test_courtyard_gap_versus_height_difference() -> None:
    b = Board()
    b.add(
        "R1",
        "Resistor_SMD:R_0603",
        "10k",
        [_pad("1", 0, "A"), _pad("2", 1, "B")],
        (10, 10),
        half=1,
        height_mm=0.5,
    )
    b.add(
        "R2",
        "Resistor_SMD:R_0603",
        "10k",
        [_pad("1", 0, "A"), _pad("2", 1, "B")],
        (13, 10),
        half=1,
        height_mm=0.5,
    )
    b.add(
        "C1",
        "Capacitor_SMD:CP_Elec_8x10",
        "100u",
        [_pad("1", 0, "A"), _pad("2", 1, "B")],
        (10, 14),
        half=1,
        height_mm=10.5,
    )
    lists, _ = b.measure()
    # R1-R2 gap 1 mm, R1-C1 gap 2 mm, R2-C1 gap sqrt(1+4) - ... exact corner gap sqrt(1^2 + 2^2)
    gaps = sorted(lists["courtyard_gap"])
    assert gaps == pytest.approx(sorted([1.0, 2.0, math.hypot(1.0, 2.0)]))
    assert lists["height_diff"].count(0.0) == 1
    assert sorted(lists["gap_dh_ge1"]) == pytest.approx(sorted([2.0, math.hypot(1.0, 2.0)]))
    assert sorted(lists["gap_per_dh"]) == pytest.approx(sorted([2.0 / 10, math.hypot(1.0, 2.0) / 10]))


def test_gap_ignores_opposite_sides_unknown_heights_and_far_parts() -> None:
    b = Board()
    b.add("R1", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (10, 10), half=1)
    b.add(
        "R2", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (12.5, 10), half=1, side=1
    )
    b.add("R3", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (30, 10), half=1)
    b.add("R4", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (13, 10), half=1)
    lists, _ = b.measure()
    assert lists["courtyard_gap"] == [pytest.approx(1.0)]  # only R1-R4
    assert "height_diff" not in lists


# --------------------------------------------------------------------------- outline, scalars


def test_courtyard_inset_from_outline() -> None:
    b = Board(_rect(0, 0, 40, 20))
    b.add(
        "R1", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (3, 10), half=1
    )  # 2 mm from left
    b.add(
        "R2", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (20, 17.5), half=1
    )  # 1.5 mm from top
    b.add("R3", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (20, 5), half=1)  # 4 mm
    lists, _ = b.measure()
    assert sorted(lists["courtyard_inset"]) == pytest.approx([1.5, 2.0, 4.0])
    assert sorted(lists["courtyard_inset_edge"]) == pytest.approx([1.5, 2.0])
    assert lists["outline_outside_count"] == [0.0]


def test_courtyard_outside_outline_is_counted_not_measured() -> None:
    b = Board(_rect(0, 0, 40, 20))
    b.add("R1", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (0.5, 10), half=1)
    b.add("R2", "Resistor_SMD:R_0603", "10k", [_pad("1", 0, "A"), _pad("2", 1, "B")], (20, 10), half=1)
    lists, _ = b.measure()
    assert lists["courtyard_inset"] == [pytest.approx(9.0)]
    assert lists["outline_outside_count"] == [1.0]


def test_board_scalars_bottom_fraction_and_density() -> None:
    b = Board(_rect(0, 0, 40, 25))  # 10 cm2
    for k in range(4):
        b.add(
            f"R{k}",
            "Resistor_SMD:R_0603",
            "10k",
            [_pad("1", 0, "A"), _pad("2", 1, "B")],
            (5 + 8 * k, 10),
            half=1,
            side=1 if k == 0 else 0,
        )
    b.add("H1", "MountingHole:MountingHole_3mm", "MH", [], (2, 2), half=0)  # not a part
    b.add(
        "R9",
        "Resistor_SMD:R_0603",
        "DNP",
        [_pad("1", 0, "A"), _pad("2", 1, "B")],
        (5, 20),
        half=1,
        side=1,
        attrs=("dnp",),
    )
    _, sc = b.measure()
    assert sc["n_parts"] == 4
    assert sc["area_cm2"] == pytest.approx(10.0)
    assert sc["parts_per_cm2"] == pytest.approx(0.4)
    assert sc["bottom_frac"] == pytest.approx(0.25)


# --------------------------------------------------------------------------- pooling and report


def test_percentile_linear_interpolation() -> None:
    v = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert cs.percentile(v, 50) == 3.0
    assert cs.percentile(v, 85) == pytest.approx(4.4)
    assert cs.percentile(v, 0) == 1.0
    assert cs.percentile(v, 100) == 5.0
    assert cs.summarise([]) == {"n": 0}


def _sc(bottom: float, density: float) -> dict[str, float]:
    return {"bottom_frac": bottom, "parts_per_cm2": density, "n_parts": 10.0, "area_cm2": 5.0}


def test_pool_counts_boards_and_report_separates_holdout() -> None:
    measured = {
        "a": ({"x": [1.0, 2.0]}, _sc(0.0, 1.0)),
        "b": ({"x": [3.0]}, _sc(0.5, 3.0)),
        "h": ({"x": [100.0]}, _sc(1.0, 9.0)),
    }
    rep = cs.build_report(measured, {"h": True})
    pooled = rep["pooled"]
    assert isinstance(pooled, dict)
    assert pooled["x"]["n"] == 3
    assert pooled["x"]["boards"] == 2
    assert pooled["x"]["max"] == 3.0
    assert pooled["parts_per_cm2"]["p50"] == 2.0
    assert rep["pooled_holdout"]["x"]["max"] == 100.0  # type: ignore[index]
    md = cs.render_markdown(rep)
    assert "| x | 3 | 2 |" in md


def test_facts_roles_on_a_committed_board() -> None:
    from pathlib import Path

    from copperlint.io.kicad_file.reader import load_board

    board = Path(__file__).resolve().parents[3] / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"
    read = load_board(board)
    roles = cs.heuristic_roles(read.static)
    by_ref = {fp.ref: roles.part_role[fp.key] for fp in read.static.footprints}
    assert by_ref["U1"] == "ic" and by_ref["Y1"] == "crystal" and by_ref["C3"] == "cap"
    assert by_ref["H1"] == "mechanical"
    assert roles.net_kind["+3V3"] == "power" and roles.net_kind["GND"] == "ground"
