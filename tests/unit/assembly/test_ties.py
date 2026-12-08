"""Ties and leaves: what may join a seed's leaf (AS-7), and the rule ids the ties cite."""

from __future__ import annotations

from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.assembly.propose import propose_plan
from copperlint.intent.assembly.ties import SOURCES
from copperlint.rules.registry import REGISTRY

from .boards import build, cap, clusters_by_seed, conn, entry, ic, ind, part, refs, res, xtal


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


def _homes(d) -> dict[str, str]:  # type: ignore[no-untyped-def]
    """Seed ref of each capacitor a ``shared_rail`` tie put in a leaf."""
    return {
        m["ref"]: c["seed"]["ref"]
        for c in d.doc["clusters"]
        if c.get("seed")
        for m in c["members"]
        if m.get("via") == "shared_rail"
    }


def test_same_sheet_shared_rail_deals_caps_in_annotation_order() -> None:
    parts = [ic("U1", ["+3V3"]), ic("U2", ["+3V3"]), cap("C1", "+3V3"), cap("C2", "+3V3")]
    static, d = _draft(parts)
    assert _homes(d) == {"C1": "U1", "C2": "U2"}
    by = clusters_by_seed(d.doc)
    assert all(m["tie"] == "PROX-DECAP" for m in by["U1"]["members"] if m["ref"] == "C1")
    # the ambiguity is recorded: a lost tie to the other IC and a note
    lost = sorted(
        (static.footprints[t.sat].ref, static.footprints[t.seed].ref, static.footprints[t.to or 0].ref)
        for t in d.ties
        if t.lost
    )
    assert lost == [("C1", "U2", "U1"), ("C2", "U1", "U2")]
    assert any("shared by U1, U2" in n for n in d.notes)
    assert not any("ambiguous" in n for n in d.notes)


def test_shared_rail_follows_pin_counts_and_cap_counts() -> None:
    two_pins = part(
        "U1",
        "Package_QFP:LQFP-32",
        [("1", "+3V3", "power_in", "VDD"), ("2", "+3V3", "power_in", "VDD"), ("3", "GND", "power_in", "VSS")],
        value="U1",
    )
    parts = [two_pins, ic("U2", ["+3V3"]), *[cap(f"C{i}", "+3V3") for i in (1, 2, 3)]]
    _, d = _draft(parts)
    assert _homes(d) == {"C1": "U1", "C2": "U1", "C3": "U2"}  # one capacitor per supply pin
    parts = [ic("U1", ["+3V3"]), ic("U2", ["+3V3"]), *[cap(f"C{i}", "+3V3") for i in (1, 2, 3, 4)]]
    _, d = _draft(parts)
    assert _homes(d) == {"C1": "U1", "C2": "U1", "C3": "U2", "C4": "U2"}
    parts = [ic("U1", ["+3V3"]), ic("U2", ["+3V3"]), ic("U3", ["+3V3"]), cap("C1", "+3V3")]
    _, d = _draft(parts)
    assert _homes(d) == {"C1": "U2"}  # fewer capacitors than pins: spread over the order


def test_shared_rail_annotation_order_is_natural_not_lexical() -> None:
    parts = [ic("U2", ["+3V3"]), ic("U10", ["+3V3"]), cap("C9", "+3V3"), cap("C10", "+3V3")]
    _, d = _draft(parts)
    assert _homes(d) == {"C9": "U2", "C10": "U10"}


def test_shared_rail_prefers_the_nearest_sheet() -> None:
    parts = [
        ic("U1", ["+3V3"], sheet="A/C"),
        ic("U2", ["+3V3"], sheet="D"),
        ic("U3", ["+3V3"], sheet="E"),
        cap("C1", "+3V3", sheet="A/B"),  # shares sheet A with U1 only
        cap("C2", "+3V3", sheet="F"),  # shares no sheet with any IC: stays loose
    ]
    _, d = _draft(parts)
    assert _homes(d) == {"C1": "U1"}
    assert any(n.startswith("C2: decap of +3V3 is ambiguous") for n in d.notes)
    leaf_members = {m["ref"] for c in d.doc["clusters"] if c["kind"] != "block" for m in c["members"]}
    assert "C2" not in leaf_members


def test_shared_rail_same_sheet_beats_a_child_sheet() -> None:
    parts = [
        ic("U1", ["+3V3"], sheet="A"),
        ic("U2", ["+3V3"], sheet="A"),
        ic("U3", ["+3V3"], sheet="A/B"),
        cap("C1", "+3V3", sheet="A"),
        cap("C2", "+3V3", sheet="A"),
    ]
    _, d = _draft(parts)
    assert _homes(d) == {"C1": "U1", "C2": "U2"}


def test_shared_rail_on_the_root_sheet() -> None:
    import dataclasses

    def root(fp):  # type: ignore[no-untyped-def]
        return dataclasses.replace(fp, symbol_path="/p" + fp.ref)

    parts = [root(ic("U1", ["+3V3"])), root(ic("U2", ["+3V3"])), root(cap("C1", "+3V3")), ic("U3", ["+3V3"])]
    static, facts, doc = build(parts)
    d = propose_plan(static, facts, doc, DEFAULT, None, board_file="b.kicad_pcb")
    assert _homes(d) == {"C1": "U1"}  # U3 sits on a sheet of its own; the root sheet is shared by U1, U2


def test_supply_pin_without_a_type_beats_an_enable_pin() -> None:
    gate = part(
        "U1",
        "Package_TO_SOT_SMD:SOT-23-5",
        [
            ("1", "+3V3", "unspecified", "V_{CC}"),
            ("2", "GND", "unspecified", "GND"),
            ("3", "A", "input", "A"),
        ],
        value="U1",
    )
    ldo = part(
        "U2",
        "Package_TO_SOT_SMD:SOT-23-5",
        [("1", "+3V3", "input", "EN"), ("2", "GND", "power_in", "GND"), ("3", "+5V", "power_in", "VIN")],
        value="U2",
    )
    sink = ic("U3", ["+3V3"], sheet="B")  # gives the rail a pin the lint scores
    parts = [gate, ldo, sink, cap("C1", "+3V3")]
    _, d = _draft(parts)
    assert _homes(d) == {"C1": "U1"}


def test_shared_rail_ties_do_not_depend_on_input_order() -> None:
    import random

    from copperlint.core.model import BoardStatic
    from copperlint.intent.facts import extract_facts

    parts = [ic(f"U{i}", ["+3V3"]) for i in range(1, 5)] + [cap(f"C{i}", "+3V3") for i in range(1, 8)]
    static, facts, doc = build(parts)
    d1 = propose_plan(static, facts, doc, DEFAULT, None, board_file="b.kicad_pcb")
    fps = list(static.footprints)
    random.Random(3).shuffle(fps)
    static2 = BoardStatic(tuple(sorted(fps, key=lambda f: f.key)), static.nets, static.stackup)
    facts2 = extract_facts(static2, None, doc, {})
    facts2["decap_candidates"] = list(reversed(facts2["decap_candidates"]))
    d2 = propose_plan(static2, facts2, doc, DEFAULT, None, board_file="b.kicad_pcb")
    assert d1.doc == d2.doc
    assert _homes(d1) == {
        "C1": "U1", "C2": "U1", "C3": "U2", "C4": "U2", "C5": "U3", "C6": "U4", "C7": "U4",
    }  # fmt: skip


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


def test_committed_board_with_shared_rails_ties_every_decap() -> None:
    from pathlib import Path

    from copperlint.intent.facts import extract_facts
    from copperlint.io.kicad_file.reader import parse_board
    from copperlint.rules.builtin import _prox as px

    path = Path(__file__).resolve().parents[3] / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"
    r = parse_board(path.read_text(encoding="utf-8"))
    facts = extract_facts(r.static, r.routing, {}, {})
    d = propose_plan(r.static, facts, {}, DEFAULT, None, board_file=path.name)
    decaps = {c["component"]["ref"]: c["nets"][0] for c in facts["decap_candidates"] if c["class"] == "decap"}
    homes = _homes(d)
    # two rails shared by three ICs each: before, every one of these capacitors was left out of the leaves
    assert homes == {"C3": "U1", "C4": "U2", "C5": "U3", "C6": "U3", "C8": "U4"}
    fps = {fp.ref: fp for fp in r.static.footprints}
    for c, u in homes.items():
        assert px.pads_on_net(fps[u], decaps[c])  # the home IC is on the capacitor's rail
    leaf_members = {m["ref"] for c in d.doc["clusters"] if c["kind"] != "block" for m in c["members"]}
    assert set(decaps) <= leaf_members
    assert sum(1 for n in d.notes if "shared by" in n) == 2
