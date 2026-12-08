"""Ties from pin names and the netlist: regulator parts, dedicated pins, series resistors (no positions)."""

from __future__ import annotations

from typing import Any

from copperlint.core.model import Footprint
from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import Draft, propose_plan

from .boards import build, cap, clusters_by_seed, conn, ic, ind, part, refs, res

Pin = tuple[str, str, str]
"""(function name, net, pin type)"""


def chip(ref: str, pins: list[Pin], *, sheet: str = "A", suffix: bool = False) -> Footprint:
    """An IC whose pad numbers are 1..n; ``suffix`` appends ``_<number>`` to the names as KiCad does."""
    specs = [
        (str(i + 1), net, kind, f"{name}_{i + 1}" if suffix else name)
        for i, (name, net, kind) in enumerate(pins)
    ]
    return part(ref, "Package_SO:SOIC-8", specs, sheet=sheet, value=ref)  # type: ignore[arg-type]


def draft(parts: list[Footprint]) -> tuple[Any, Draft]:
    static, facts, doc = build(parts)
    return static, propose_plan(static, facts, doc, DEFAULT, None, board_file="b.kicad_pcb")


def vias(d: Draft, seed: str) -> dict[str, str]:
    leaf = clusters_by_seed(d.doc)[seed]
    return {m["ref"]: m.get("via", "") for m in leaf["members"] if m["ref"] != seed}


def ldo(
    ref: str = "U1", vin: str = "+15V", vout: str = "VOUT", sheet: str = "A", sfx: bool = False
) -> Footprint:
    return chip(
        ref,
        [
            ("IN", vin, "power_in"),
            ("OUT", vout, "power_out"),
            ("EN", f"{ref}-EN", "input"),
            ("SS", f"{ref}-SS", "passive"),
            ("ADJ", f"{ref}-ADJ", "passive"),
            ("GND", "GND", "power_in"),
        ],
        sheet=sheet,
        suffix=sfx,
    )


def ldo_parts(ref: str = "U1", vin: str = "+15V", vout: str = "VOUT", n: int = 0) -> list[Footprint]:
    """Passives of one adjustable LDO: input and output capacitor, SS capacitor, ADJ and EN dividers."""
    return [
        cap(f"C{n + 1}", vin),
        cap(f"C{n + 2}", vout),
        cap(f"C{n + 3}", f"{ref}-SS"),
        res(f"R{n + 1}", vout, f"{ref}-ADJ"),
        res(f"R{n + 2}", f"{ref}-ADJ", "GND"),
        res(f"R{n + 3}", vin, f"{ref}-EN"),
        res(f"R{n + 4}", f"{ref}-EN", "GND"),
    ]


def load(ref: str, rail: str, sheet: str) -> Footprint:
    return chip(
        ref,
        [("VDD", rail, "power_in"), ("GND", "GND", "power_in"), ("D", f"{ref}-D", "bidirectional")],
        sheet=sheet,
    )


def test_ldo_takes_its_caps_ss_and_dividers_from_pin_names() -> None:
    parts = [
        ldo(sfx=True),
        *ldo_parts(),
        load("U2", "VOUT", "B"),
        cap("C9", "VOUT", sheet="B"),
        res("R9", "+15V", "S9"),
    ]
    _, d = draft(parts)
    leaf = clusters_by_seed(d.doc)["U1"]
    assert refs(leaf) == ["C1", "C2", "C3", "R1", "R2", "R3", "R4", "U1"]
    v = vias(d, "U1")
    assert v["C1"] == "regulator_pin:IN" and v["C2"] == "regulator_pin:OUT"
    assert v["C3"] == "regulator_pin:SS"
    assert {v["R1"], v["R2"]} == {"regulator_pin:ADJ"}
    assert {v["R3"], v["R4"]} == {"regulator_pin:EN"}
    assert {m["tie"] for m in leaf["members"] if m["ref"] != "U1"} == {"PWR-CIN-ORDER"}
    # the load's own capacitor stays with the load, the stray resistor stays out
    assert "C9" in refs(clusters_by_seed(d.doc)["U2"])
    assert "R9" not in {m["ref"] for c in d.doc["clusters"] for m in c["members"]}


def test_ldo_output_capacitor_beside_a_load_on_its_sheet_is_left_to_the_rail_rule() -> None:
    parts = [ldo(), *ldo_parts(), load("U2", "VOUT", "A")]
    _, d = draft(parts)
    assert vias(d, "U1")["C1"] == "regulator_pin:IN"  # nothing else loads the input
    assert not vias(d, "U1").get("C2", "").startswith("regulator_pin")
    assert vias(d, "U1")["R1"] == "regulator_pin:ADJ"  # the divider is on a dedicated net


def test_bulk_entry_capacitor_of_an_input_rail_stays_out() -> None:
    big = part(
        "C20",
        "Capacitor_SMD:CP_Elec_6.3x5.8",
        [("1", "+15V", None, None), ("2", "GND", None, None)],
        value="47u",
    )
    _, d = draft([ldo(), *ldo_parts(), big])
    assert "C20" not in refs(clusters_by_seed(d.doc)["U1"])
    assert refs(clusters_by_seed(d.doc)["U1"])[:2] == ["C1", "C2"]


def test_two_ldos_on_one_input_rail_deal_the_caps_in_annotation_order() -> None:
    parts = [
        ldo("U1", vout="V1"),
        ldo("U2", vout="V2"),
        cap("C1", "+15V"),
        cap("C2", "+15V"),
        cap("C3", "V1"),
        cap("C4", "V2"),
    ]
    static, d = draft(parts)
    by = clusters_by_seed(d.doc)
    assert vias(d, "U1") == {"C1": "regulator_pin:IN", "C3": "regulator_pin:OUT"}
    assert vias(d, "U2") == {"C2": "regulator_pin:IN", "C4": "regulator_pin:OUT"}
    assert refs(by["U1"]) == ["C1", "C3", "U1"]
    lost = sorted(
        (static.footprints[t.sat].ref, static.footprints[t.seed].ref, static.footprints[t.to or 0].ref)
        for t in d.ties
        if t.lost and t.via.startswith("regulator_pin")
    )
    assert lost == [("C1", "U2", "U1"), ("C2", "U1", "U2")]
    assert any("shared by U1, U2" in n for n in d.notes)


def test_regulator_caps_on_another_sheet_than_the_regulator_are_not_tied() -> None:
    parts = [ldo(sheet="A"), cap("C1", "+15V", sheet="B"), load("U2", "+15V", "B")]
    _, d = draft(parts)
    assert "C1" not in refs(clusters_by_seed(d.doc)["U1"])


def test_buck_converter_takes_inductor_bootstrap_feedback_compensation_and_caps() -> None:
    buck = chip(
        "U1",
        [
            ("VIN", "+12V", "power_in"),
            ("SW", "SW", "output"),
            ("BST", "BST", "passive"),
            ("FB", "FB", "input"),
            ("COMP", "COMP", "passive"),
            ("EN", "+12V", "input"),
            ("GND", "GND", "power_in"),
        ],
    )
    parts = [
        buck,
        ind("L1", "SW", "VOUT"),
        cap("C1", "BST", "SW", value="100n"),
        res("R1", "VOUT", "FB"),
        res("R2", "FB", "GND"),
        res("R3", "COMP", "MID"),
        cap("C2", "MID", "GND"),
        cap("C3", "+12V"),
        cap("C4", "VOUT"),
        load("U2", "VOUT", "B"),
        res("R9", "VOUT", "S9"),
    ]
    _, d = draft(parts)
    assert refs(clusters_by_seed(d.doc)["U1"]) == ["C1", "C2", "C3", "C4", "L1", "R1", "R2", "R3", "U1"]
    v = vias(d, "U1")
    assert v["L1"] == "regulator_pin:SW" and v["C1"] == "regulator_pin:BST"
    assert v["R1"] == v["R2"] == "regulator_pin:FB"
    assert v["R3"] == "regulator_pin:COMP" and v["C2"] == "regulator_pin:COMP"
    assert v["C3"] == "regulator_pin:VIN" and v["C4"] == "regulator_pin:SW"


def adc(vref_net: str = "VREF") -> Footprint:
    return chip(
        "U1",
        [
            ("AVDD", "AVDD5", "power_in"),
            ("AVSS", "GND", "power_in"),
            ("REGCAPA", "REGA", "output"),
            ("REGCAPD", "REGD", "output"),
            ("REFOUT", "REFO", "output"),
            ("REF+", vref_net, "input"),
            ("AIN0", "AIN0", "input"),
        ],
    )


def test_adc_pin_capacitors_join_through_their_dedicated_pins() -> None:
    parts = [
        adc(),
        cap("C1", "REGA"),
        cap("C2", "REGD"),
        cap("C3", "REFO"),
        cap("C4", "REFO", "REGA", value="1u"),
        cap("C5", "VREF"),
        cap("C6", "AVDD5"),
        res("R1", "REGD", "GND"),  # a pull-down is not tied
        res("R2", "AIN0", "FIELD"),  # series resistor to a net of several parts
        chip(
            "U2",
            [
                ("VDD", "AVDD5", "power_in"),
                ("GND", "GND", "power_in"),
                ("OUT", "VREF", "output"),
                ("IO", "FIELD", "input"),
            ],
            sheet="B",
        ),
        conn("J1", ["FIELD", "GND"]),
        res("R3", "FIELD", "OTHER"),
    ]
    _, d = draft(parts)
    v = vias(d, "U1")
    assert v["C1"] == "dedicated_pin:REGCAPA" and v["C2"] == "dedicated_pin:REGCAPD"
    assert v["C3"] == "dedicated_pin:REFOUT" and v["C4"] in ("dedicated_pin:REFOUT", "dedicated_pin:REGCAPA")
    assert "R2" not in v  # a series resistor of a plain pin is not tied
    assert "C5" not in v  # VREF is shared with U2's output: not a dedicated net
    assert "R1" not in v
    leaf = clusters_by_seed(d.doc)["U1"]
    assert {m["tie"] for m in leaf["members"] if m["ref"] in ("C1", "C2", "C3")} == {"PROX-DECAP"}


def test_dedicated_pin_beats_the_decap_rail_rule_and_records_the_loss() -> None:
    parts = [
        ic("U1", ["+3V3"], sheet="A"),
        chip(
            "U2",
            [("VDD", "+3V3", "power_in"), ("GND", "GND", "power_in"), ("VCAP", "VCAP", "output")],
            sheet="B",
        ),
        cap("C1", "VCAP", "+3V3", sheet="A"),
        cap("C2", "+3V3", sheet="A"),
    ]
    static, d = draft(parts)
    assert vias(d, "U2") == {"C1": "dedicated_pin:VCAP"}
    assert vias(d, "U1") == {"C2": "sheet"} or "C2" in refs(clusters_by_seed(d.doc)["U1"])


def test_capacitor_between_dedicated_pins_of_two_parts_stays_loose() -> None:
    parts = [
        chip("U1", [("VDD", "+3V3", "power_in"), ("GND", "GND", "power_in"), ("X", "NA", "passive")]),
        chip(
            "U2", [("VDD", "+3V3", "power_in"), ("GND", "GND", "power_in"), ("Y", "NB", "passive")], sheet="B"
        ),
        cap("C1", "NA", "NB"),
    ]
    _, d = draft(parts)
    assert "C1" not in {m["ref"] for c in d.doc["clusters"] if c["kind"] != "block" for m in c["members"]}


def test_pin_ties_are_deterministic() -> None:
    parts = [
        ldo("U1", vout="V1"),
        ldo("U2", vout="V2"),
        *ldo_parts("U1", "+15V", "V1"),
        *ldo_parts("U2", "+15V", "V2", 10),
    ]
    a = draft(parts)[1].doc
    b = draft(list(reversed(parts)))[1].doc
    assert a == b


def _rows(static: Any, *refs_: str) -> frozenset[int]:
    return frozenset(i for i, f in enumerate(static.footprints) if f.ref in refs_)


def test_fill_leaves_keeps_ties_inside_a_group_and_never_moves_a_pinned_part() -> None:
    from copperlint.intent.assembly.ties import Group, fill_leaves

    parts = [ldo(), *ldo_parts(), load("U2", "VOUT", "B")]
    static, facts, doc = build(parts)
    base = fill_leaves(static, facts, doc, DEFAULT)
    assert [static.footprints[lf.seed].ref for lf in base.leaves] == ["U1"]
    # every LDO part in one group, C3 (the SS capacitor) pinned by the planner, R3/R4 in another group
    inner = Group("g1", _rows(static, "U1", "C1", "C2", "C3", "R1", "R2"), pinned=_rows(static, "C3"))
    other = Group("g2", _rows(static, "R3", "R4", "U2"))
    got = fill_leaves(static, facts, doc, DEFAULT, [Group("root", frozenset(), children=(inner, other))])
    (leaf,) = got.leaves
    assert leaf.group == "g1"
    assert sorted(static.footprints[t.sat].ref for t in leaf.ties) == ["C1", "C2", "R1", "R2"]
    assert all(t.via for t in leaf.ties)
