"""Ties and leaves: what may join a seed's leaf (AS-7), and the rule ids the ties cite."""

from __future__ import annotations

from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import propose_plan
from copperlint.intent.assembly.ties import SOURCES
from copperlint.rules.registry import REGISTRY

from .boards import build, cap, clusters_by_seed, conn, entry, ic, ind, refs, res, xtal


def _draft(parts, intent=None):  # type: ignore[no-untyped-def]
    static, facts, doc = build(parts, intent)
    return static, propose_plan(static, facts, doc, DEFAULT, None, board_file="b.kicad_pcb")


def test_every_tie_rule_is_registered() -> None:
    for rule_id, _ in SOURCES:
        assert rule_id in REGISTRY, rule_id


def test_ic_with_four_decaps_is_one_leaf_of_five() -> None:
    parts = [ic("U1", ["+3V3"], ["S1"]), *[cap(f"C{i}", "+3V3") for i in range(4)], res("R1", "+3V3", "S1")]
    _, d = _draft(parts)
    leaf = clusters_by_seed(d.doc)["U1"]
    assert refs(leaf) == ["C0", "C1", "C2", "C3", "U1"]
    assert {m.get("via") for m in leaf["members"] if m["ref"] != "U1"} == {"sole_ic"}
    assert all(m["tie"] == "PROX-DECAP" for m in leaf["members"] if m["ref"] != "U1")
    assert "R1" not in {m["ref"] for c in d.doc["clusters"] for m in c["members"]}  # a pull-up stays out


def test_rail_with_two_ics_on_two_sheets_ties_each_cap_to_its_sheet() -> None:
    parts = [
        ic("U1", ["+3V3"], sheet="A"),
        ic("U2", ["+3V3"], sheet="B"),
        cap("C1", "+3V3", sheet="A"),
        cap("C2", "+3V3", sheet="B"),
    ]
    _, d = _draft(parts)
    by = clusters_by_seed(d.doc)
    assert refs(by["U1"]) == ["C1", "U1"]
    assert refs(by["U2"]) == ["C2", "U2"]
    assert {m.get("via") for m in by["U1"]["members"] if m["ref"] == "C1"} == {"sheet"}


def test_same_sheet_two_ics_leaves_caps_out_of_leaves() -> None:
    parts = [ic("U1", ["+3V3"]), ic("U2", ["+3V3"]), cap("C1", "+3V3"), cap("C2", "+3V3")]
    static, d = _draft(parts)
    by = clusters_by_seed(d.doc)
    assert refs(by["U1"]) == ["U1"]
    assert refs(by["U2"]) == ["U2"]
    assert any("ambiguous" in n for n in d.notes)
    leaf_members = {m["ref"] for c in d.doc["clusters"] if c["kind"] != "block" for m in c["members"]}
    assert not leaf_members & {"C1", "C2"}


def test_crystal_and_load_caps_join_the_ic_leaf() -> None:
    parts = [
        ic("U1", ["+3V3"], ["XI", "XO"]),
        xtal("Y1", "XI", "XO"),
        cap("C21", "XI", value="12p"),
        cap("C22", "XO", value="12p"),
        cap("C1", "+3V3"),
    ]
    _, d = _draft(parts)
    leaf = clusters_by_seed(d.doc)["U1"]
    assert refs(leaf) == ["C1", "C21", "C22", "U1", "Y1"]
    assert leaf["kind"] == "clock"
    assert "Y1" not in clusters_by_seed(d.doc)


def test_regulator_entry_ties_its_parts() -> None:
    parts = [
        ic("U2", ["VIN"], ["SW", "FB"]),
        ind("L1", "SW", "VOUT"),
        cap("C10", "VIN", value="10u"),
        cap("C11", "VOUT", value="22u"),
        res("R10", "VOUT", "FB"),
        res("R11", "FB", "GND"),
    ]
    intent = {
        "regulators": [
            entry(
                "buck1",
                ic="U2",
                switch_nets=["SW"],
                inductor="L1",
                input_caps=["C10"],
                output_caps=["C11"],
                divider=["R10", "R11"],
            )
        ]
    }
    _, d = _draft(parts, intent)
    leaf = clusters_by_seed(d.doc)["U2"]
    assert refs(leaf) == ["C10", "C11", "L1", "R10", "R11", "U2"]
    assert leaf["kind"] == "power"
    assert {m["tie"] for m in leaf["members"] if m["ref"] != "U2"} == {"PWR-CIN-ORDER"}


def test_part_tied_twice_goes_to_the_precedence_winner() -> None:
    parts = [
        ic("U1", ["+3V3"]),
        ic("U2", ["VIN"], ["SW"], sheet="B"),
        cap("C1", "+3V3"),
    ]
    intent = {"regulators": [entry("r", ic="U2", switch_nets=["SW"], output_caps=["C1"])]}
    static, d = _draft(parts, intent)
    by = clusters_by_seed(d.doc)
    assert "C1" in refs(by["U2"])
    assert "C1" not in refs(by["U1"])
    lost = [t for t in d.ties if t.lost]
    assert [
        (static.footprints[t.sat].ref, static.footprints[t.seed].ref, static.footprints[t.to or 0].ref)
        for t in lost
    ] == [("C1", "U1", "U2")]


def test_bulk_capacitor_does_not_tie_like_a_decap() -> None:
    parts = [ic("U1", ["+3V3"]), cap("C1", "+3V3"), cap("C9", "+3V3", value="100u")]
    _, d = _draft(parts)
    assert refs(clusters_by_seed(d.doc)["U1"]) == ["C1", "U1"]


def test_connector_esd_part_joins_the_connector() -> None:
    from .boards import part

    tvs = part(
        "D1", "Diode_SMD:D_SOD-323", [("1", "USB_DP", None, None), ("2", "GND", None, None)], value="PESD5V0"
    )
    parts = [conn("J1", ["USB_DP", "GND"]), tvs, res("R5", "USB_DP", "X")]
    static, d = _draft(parts)
    leaf = clusters_by_seed(d.doc)["J1"]
    assert refs(leaf) == ["D1", "J1"]
    assert {m.get("via") for m in leaf["members"] if m["ref"] == "D1"} == {"esd_line"}
    assert leaf["kind"] == "connector"
