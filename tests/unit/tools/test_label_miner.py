"""Label miner: each mapping on small synthetic projects, schema validity, determinism."""
# ruff: noqa: E501

from __future__ import annotations

import json
import zlib
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.tools.label_miner import (
    MiningResult,
    build_hierarchy,
    dump_yaml,
    mine_board,
    parse_condition,
    parse_dru,
    parse_project,
    render_summary_table,
)

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())

OUTLINE = """
 (gr_rect (start 0 0) (end 40 30) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts") (uuid "e1"))
"""


def fp(
    ref: str,
    x: float,
    y: float,
    nets: tuple[str, ...] = ("",),
    *,
    lib: str = "Lib:Part",
    path: str | None = None,
    locked: bool = False,
    value: str = "x",
    props: str = "",
) -> str:
    pads = ""
    for i, n in enumerate(nets, 1):
        net = f'(net "{n}")' if n else ""
        pads += f'(pad "{i}" smd rect (at {i * 2 - 1} 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask") {net} (uuid "{ref}-p{i}"))\n'
    p = f'(path "{path}")' if path else ""
    lk = "(locked yes)" if locked else ""
    return f"""(footprint "{lib}" (layer "F.Cu") (uuid "00000000-0000-0000-0000-{zlib.crc32(ref.encode()):012d}") {lk}
 (at {x} {y}) {p}
 (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS"))
 (property "Value" "{value}" (at 0 0 0) (layer "F.Fab"))
 {props}
 (attr smd)
 {pads}
 (fp_rect (start -1 -1) (end 4 1) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") (uuid "{ref}-c"))
)
"""


def board(body: str) -> str:
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A4")\n'
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n(setup)\n' + OUTLINE + body + ")\n"
    )


def seg(net: str, x0: float, x1: float, w: float, i: int) -> str:
    return f'(segment (start {x0} 10) (end {x1} 10) (width {w}) (layer "F.Cu") (net "{net}") (uuid "s{net}{i}"))\n'


def check(res: MiningResult) -> dict[str, Any]:
    errs = sorted(VALIDATOR.iter_errors(res.doc), key=str)
    assert not errs, [e.message for e in errs]
    for key in ("groups", "anchors", "partitions", "net_classes", "matched_groups"):
        ids = [e["id"] for e in res.doc.get(key, [])]
        assert len(ids) == len(set(ids))
        for e in res.doc.get(key, []):
            assert e["status"] == "proposed"
            assert e["provenance"]["source"]
    for key in ("diff_pairs",):
        for e in res.doc.get(key, []):
            assert e["status"] == "proposed"
            assert e["provenance"]["source"]
    return res.doc


def by_id(entries: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    hits = [e for e in entries if e["id"].startswith(prefix)]
    assert len(hits) == 1, [e["id"] for e in entries]
    return hits[0]


PRO = json.dumps(
    {
        "net_settings": {
            "classes": [
                {"name": "Default", "track_width": 0.2, "diff_pair_width": 0.2, "diff_pair_gap": 0.25},
                {"name": "HS", "track_width": 0.15, "diff_pair_width": 0.15, "diff_pair_gap": 0.12},
                {"name": "Power", "track_width": 0.6},
                {"name": "Misc", "track_width": 0.2},
            ],
            "netclass_patterns": [
                {"netclass": "HS", "pattern": "/USB/*"},
                {"netclass": "Power", "pattern": "+5V"},
                {"netclass": "Misc", "pattern": "MISC?"},
            ],
        }
    }
)


def test_project_net_classes_become_net_classes() -> None:
    body = fp("U1", 10, 10, ("/USB/D+", "/USB/D-", "+5V", "MISC1", "MISC2"))
    res = mine_board("t", board(body), pro_text=PRO)
    doc = check(res)
    hs = by_id(doc["net_classes"], "NC_HS")
    assert hs["kind"] == "high_speed" and hs["critical"] is True
    assert hs["nets"] == ["/USB/D+", "/USB/D-"]
    assert hs["provenance"]["source"] == "kicad_pro net class 'HS'"
    pw = by_id(doc["net_classes"], "NC_Power")
    assert pw["kind"] == "power" and pw["nets"] == ["+5V"]
    assert 1.0 < pw["max_current_a"] < 2.5  # 0.6 mm, 1 oz, 10 C rise
    misc = by_id(doc["net_classes"], "NC_Misc")
    assert misc["kind"] == "other"
    assert any("'Misc'" in u for u in res.summary["unmapped"])


def test_ground_nets_are_kept_out_of_a_power_net_class() -> None:
    body = fp("U1", 10, 10, ("GND", "GNDREF", "AGND", "+5V"))
    pro = json.dumps(
        {
            "net_settings": {
                "classes": [{"name": "Default"}, {"name": "Power", "track_width": 0.6}],
                "netclass_patterns": [
                    {"netclass": "Power", "pattern": "GND*"},
                    {"netclass": "Power", "pattern": "AGND"},
                    {"netclass": "Power", "pattern": "+5V"},
                ],
            }
        }
    )
    res = mine_board("t", board(body), pro_text=pro)
    doc = check(res)
    nc = {e["id"]: e for e in doc["net_classes"]}
    assert nc["NC_Power"]["nets"] == ["+5V"]
    assert nc["NC_NAME_GROUND"]["kind"] == "ground"
    assert nc["NC_NAME_GROUND"]["nets"] == ["AGND", "GND", "GNDREF"]
    assert any("ground net" in c for c in res.summary["conflicts"])


def test_net_name_kinds_and_conflict_with_class() -> None:
    body = fp("U1", 10, 10, ("GND", "+3V3", "SPI_SCK", "USB_DP", "USB_DM", "VBUS"))
    pro = json.dumps(
        {
            "net_settings": {
                "classes": [{"name": "Default"}, {"name": "Analog"}],
                "netclass_patterns": [{"netclass": "Analog", "pattern": "+3V3"}],
            }
        }
    )
    res = mine_board("t", board(body), pro_text=pro)
    doc = check(res)
    nc = {e["id"]: e for e in doc["net_classes"]}
    assert nc["NC_NAME_GROUND"]["nets"] == ["GND"]
    assert "VBUS" in nc["NC_NAME_POWER"]["nets"]
    assert nc["NC_NAME_CLOCK"]["kind"] == "clock" and nc["NC_NAME_CLOCK"]["nets"] == ["SPI_SCK"]
    assert nc["NC_NAME_USB"]["kind"] == "high_speed"
    assert any("+3V3" in c and "analog" in c for c in res.summary["conflicts"])


def test_routed_width_gives_current_hint() -> None:
    segs = "".join(seg("+5V", i, i + 1, 1.0, i) for i in range(4))
    res = mine_board("t", board(fp("U1", 10, 10, ("+5V", "GND")) + segs))
    doc = check(res)
    e = by_id(doc["net_classes"], "NC_PWR_")
    assert e["nets"] == ["+5V"] and e["max_current_a"] > 2.0
    assert "routed" in e["provenance"]["source"]


def test_diff_pairs_from_names_pro_and_rules() -> None:
    body = fp("U1", 10, 10, ("/USB/D+", "/USB/D-", "ETH_P", "ETH_N", "LONE_P", "CLK_DP", "CLK_DM"))
    dru = """(version 1)
# comment
(rule "usb_skew" (condition "A.inDiffPair('/USB/D')") (constraint skew (max 0.05mm)))
(rule "usb_gap" (condition "A.NetClass == 'HS'") (constraint diff_pair_gap (opt 0.13mm)))
"""
    res = mine_board("t", board(body), pro_text=PRO, dru_text=dru)
    doc = check(res)
    pairs = {(p["p"], p["n"]): p for p in doc["diff_pairs"]}
    assert set(pairs) == {("/USB/D+", "/USB/D-"), ("ETH_P", "ETH_N"), ("CLK_DP", "CLK_DM")}
    usb = pairs[("/USB/D+", "/USB/D-")]
    assert usb["gap_mm"] == 0.13 and usb["max_skew_mm"] == 0.05
    assert "net names" in usb["provenance"]["source"] and "usb_gap" in usb["provenance"]["source"]
    assert "gap_mm" not in pairs[("ETH_P", "ETH_N")]
    assert "x-diff_pairs" not in res.summary["extension_keys_used"]


def test_pro_class_gap_used_when_it_differs_from_default() -> None:
    body = fp("U1", 10, 10, ("/USB/D+", "/USB/D-"))
    res = mine_board("t", board(body), pro_text=PRO)
    assert res.doc["diff_pairs"][0]["gap_mm"] == 0.12


def test_matched_groups_from_rules_and_class_names() -> None:
    body = fp("U1", 10, 10, ("DQ0", "DQ1", "DQ2", "A1", "A2"))
    pro = json.dumps(
        {
            "net_settings": {
                "classes": [{"name": "Default"}, {"name": "DDR_data"}, {"name": "Addr"}],
                "netclass_patterns": [
                    {"netclass": "DDR_data", "pattern": "DQ*"},
                    {"netclass": "Addr", "pattern": "A?"},
                ],
            }
        }
    )
    dru = """(version 1)
(rule "addr_len" (condition "A.NetClass == 'Addr'") (constraint length (max 50mm)))
(rule "dq_skew" (condition "A.NetName == 'DQ*'") (constraint skew (max 5mil)))
(rule "bare" (constraint skew (max 1mm)))
"""
    res = mine_board("t", board(body), pro_text=pro, dru_text=dru)
    doc = check(res)
    mg = {e["id"]: e for e in doc["matched_groups"]}
    assert mg["MG_addr_len"]["nets"] == ["A1", "A2"] and mg["MG_addr_len"]["max_length_mm"] == 50.0
    assert mg["MG_dq_skew"]["nets"] == ["DQ0", "DQ1", "DQ2"] and mg["MG_dq_skew"]["max_skew_mm"] == 0.127
    assert mg["MG_DDR_data"]["provenance"]["source"] == "kicad_pro net class 'DDR_data'"
    assert any("'bare'" in u for u in res.summary["unmapped"])


def sch(uuid: str, symbols: list[tuple[str, str, str]], sheets: list[tuple[str, str, str]] = ()) -> str:  # type: ignore[assignment]
    out = f'(kicad_sch (version 20250114) (uuid "{uuid}")\n(lib_symbols (symbol "L:X" (property "Reference" "U")))\n'
    for u, ref, val in symbols:
        out += f'(symbol (lib_id "L:X") (uuid "{u}") (property "Reference" "{ref}") (property "Value" "{val}"))\n'
    for u, name, file in sheets:
        out += (
            f'(sheet (at 0 0) (size 5 5) (uuid "{u}") (property "Sheet name" "{name}") '
            f'(property "Sheet file" "{file}"))\n'
        )
    out += '(hierarchical_label "VOUT" (shape output) (at 0 0 0))\n)'
    return out


def test_hierarchy_symbol_paths() -> None:
    texts = {
        "top.kicad_sch": sch("r0", [("a1", "U1", "mcu")], [("s1", "Analog Front", "af.kicad_sch")]),
        "af.kicad_sch": sch("c0", [("b1", "U2", "ADS1115"), ("b2", "R1", "1k")]),
    }
    h = build_hierarchy(texts, "top.kicad_sch")
    assert h.sheet_of == {"/a1": "/", "/s1/b1": "/Analog Front/", "/s1/b2": "/Analog Front/"}
    assert [s.path for s in h.sheets] == ["/", "/Analog Front/"]
    assert h.sheets[0].hier_labels == (("VOUT", "output"),)
    assert build_hierarchy({"top.kicad_sch": texts["top.kicad_sch"]}).missing_files == ("af.kicad_sch",)


def test_partitions_and_groups_from_sheets() -> None:
    texts = {
        "top.kicad_sch": sch(
            "r0",
            [("a1", "U1", "mcu")],
            [("s1", "Analog Front", "af.kicad_sch"), ("s2", "Buck Power", "pw.kicad_sch")],
        ),
        "af.kicad_sch": sch("c0", [("b1", "U2", "ADS1115"), ("b2", "R1", "1k"), ("b3", "C1", "1u")]),
        "pw.kicad_sch": sch("c1", [("d1", "U3", "buck"), ("d2", "L1", "1u"), ("d3", "C2", "1u")]),
    }
    body = (
        fp("U1", 5, 5, ("A",), path="/a1")
        + fp("U2", 10, 10, ("B", "B", "B", "B"), path="/s1/b1", value="ADS1115")
        + fp("R1", 15, 10, ("B",), path="/s1/b2")
        + fp("C1", 20, 10, ("B",), path="/s1/b3")
        + fp("U3", 10, 20, ("C",), path="/s2/d1")
        + fp("L1", 15, 20, ("C",), path="/s2/d2")
        + fp("C2", 20, 20, ("C",), path="/s2/d3")
    )
    res = mine_board("t", board(body), sch_texts=texts, root_sch="top.kicad_sch")
    doc = check(res)
    pa = by_id(doc["partitions"], "PART_SHEET_Analog")
    assert pa["kind"] == "analog" and pa["ground_policy"] == "split_at_boundary"
    assert pa["components"] == ["C1", "R1", "U2"] or sorted(pa["components"]) == ["C1", "R1", "U2"]
    assert pa["boundary_components"] == ["U2"]
    assert pa["provenance"]["source"] == "sheet '/Analog Front/'"
    pp = by_id(doc["partitions"], "PART_SHEET_Buck")
    assert pp["kind"] == "power"
    assert {g["id"] for g in doc["groups"]} == {"SHEET_Analog_Front", "SHEET_Buck_Power"}


def test_partitions_from_footprint_sheetname_and_net_names() -> None:
    body = (
        fp("U1", 10, 10, ("AGND", "AVDD"), props='(property "Sheetname" "ADC" (at 0 0 0) (layer "F.Fab"))')
        + fp("U2", 20, 10, ("GND",), props='(property "Sheetname" "MCU" (at 0 0 0) (layer "F.Fab"))')
        + fp("U3", 30, 10, ("RF_IN",))
    )
    res = mine_board("t", board(body))
    doc = check(res)
    kinds = {p["id"]: p for p in doc["partitions"]}
    assert kinds["PART_SHEET_ADC"]["kind"] == "analog"
    assert kinds["PART_SHEET_MCU"]["kind"] == "digital"
    assert kinds["PART_NETS_ANALOG"]["components"] == ["U1"]
    assert kinds["PART_NETS_RF"]["components"] == ["U3"]
    assert res.summary["conflicts"] == []


def test_conflict_between_sheet_and_nets() -> None:
    body = fp("U1", 10, 10, ("AGND",), props='(property "Sheetname" "Digital" (at 0 0 0) (layer "F.Fab"))')
    res = mine_board("t", board(body))
    assert any(c.startswith("U1:") and "analog" in c and "digital" in c for c in res.summary["conflicts"])


def test_rule_area_partition() -> None:
    area = (
        '(zone (net 0) (net_name "") (layer "F.Cu") (uuid "z1") (name "RF shield")'
        " (hatch edge 0.5) (keepout (tracks not_allowed) (vias not_allowed) (pads allowed)"
        " (copperpour allowed) (footprints allowed))"
        " (polygon (pts (xy 0 0) (xy 20 0) (xy 20 30) (xy 0 30))))\n"
    )
    body = area + fp("U1", 10, 10, ("A",)) + fp("U2", 30, 10, ("B",))
    res = mine_board("t", board(body))
    doc = check(res)
    p = by_id(doc["partitions"], "PART_AREA")
    assert p["kind"] == "rf" and p["components"] == ["U1"]
    assert p["provenance"]["source"] == "rule area 'RF shield'"
    assert len(p["region_mm"]) >= 3


def test_anchors_locked_connector_and_hole() -> None:
    body = (
        fp("J1", 0.5, 15, ("A",), lib="Connector_USB:USB_C")
        + fp("J2", 20, 15, ("A",), lib="Connector_Generic:Conn_01x02")
        + fp("U1", 10, 10, ("A",), locked=True)
        + fp("H1", 35, 25, (), lib="MountingHole:MountingHole_3.2mm")
        + fp("R1", 20, 5, ("A",))
    )
    res = mine_board("t", board(body))
    doc = check(res)
    anchors = {a["component"]: a for a in doc["anchors"]}
    assert set(anchors) == {"J1", "U1", "H1"}
    assert anchors["J1"]["edge"] == "W"
    assert (
        anchors["U1"]["at_mm"] == [10.0, 10.0] and anchors["U1"]["provenance"]["source"] == "locked footprint"
    )
    assert anchors["H1"]["at_mm"] == [35.0, 25.0]
    assert [a["component"] for a in doc["anchors"] if a.get("external")] == ["J1"]
    assert "x-connector_external" not in doc and "current_paths" not in doc
    assert doc["components"]["J1"]["ref"] == "J1"


def test_board_groups() -> None:
    body = fp("U1", 10, 10, ("A",)) + fp("C1", 15, 10, ("A",)) + fp("R1", 20, 10, ("A",))
    uuids = [f"00000000-0000-0000-0000-{zlib.crc32(r.encode()):012d}" for r in ("U1", "C1")]
    members = " ".join(f'"{u}"' for u in uuids)
    body += f'(group "Buck stage" (uuid "g1") (members {members}))\n'
    body += '(group "Empty" (uuid "g2") (members "nothing"))\n'
    res = mine_board("t", board(body))
    doc = check(res)
    g = by_id(doc["groups"], "GRP_Buck")
    assert g["components"] == ["U1", "C1"] and g["provenance"]["source"] == "board group 'Buck stage'"
    assert len(doc["groups"]) == 1


def test_notes_keep_only_constraint_text() -> None:
    body = (
        '(gr_text "Keep analog traces away from the buck inductor" (at 10 5 0) (layer "F.SilkS") (uuid "t1"))\n'
        '(gr_text "REV A" (at 10 6 0) (layer "F.SilkS") (uuid "t2"))\n'
        '(gr_text "Match D+ D- length within 0.1 mm" (at 12 6 0) (layer "Cmts.User") (uuid "t3"))\n'
    )
    res = mine_board("t", board(body + fp("U1", 10, 10, ("A",))))
    doc = check(res)
    assert [n["text"] for n in doc["x-notes"]] == [
        "Keep analog traces away from the buck inductor",
        "Match D+ D- length within 0.1 mm",
    ]
    assert doc["x-notes"][0]["at_mm"] == [10.0, 5.0]


def test_dru_and_condition_parsing() -> None:
    rules = parse_dru('(version 1)\n(rule "r" (constraint length (min 1mm) (max 2in)))\n(rule "bad"')
    assert len(rules) == 1 and rules[0].constraints == (("length", {"min": 1.0, "max": 50.8}),)
    c = parse_condition("A.hasNetclass('X') || A.NetName == 'Y*' && !A.inDiffPair('Z')")
    assert (c.classes, c.names, c.diff_pairs, c.complex) == (("X",), ("Y*",), ("Z",), True)
    assert parse_project("not json").classes == ()
    assert parse_project('{"net_settings": 3}').classes == ()


def test_missing_inputs_listed_as_unmapped() -> None:
    res = mine_board("t", board(fp("U1", 10, 10, ("A",))))
    assert any(".kicad_pro" in u for u in res.summary["unmapped"])
    assert any("no schematic" in u for u in res.summary["unmapped"])


def test_deterministic_and_schema_valid() -> None:
    body = (
        fp("J1", 0.5, 15, ("USB_P", "USB_N"), lib="Connector:X")
        + fp("U1", 10, 10, ("+5V", "GND", "SPI_SCK"), locked=True)
        + "".join(seg("+5V", i, i + 1, 0.8, i) for i in range(4))
    )
    a = mine_board("t", board(body), pro_text=PRO)
    b = mine_board("t", board(body), pro_text=PRO)
    assert dump_yaml(a.doc) == dump_yaml(b.doc)
    assert json.dumps(a.summary, sort_keys=True) == json.dumps(b.summary, sort_keys=True)
    assert yaml.safe_load(dump_yaml(a.doc)) == a.doc
    check(a)
    assert "| t |" in render_summary_table([a.summary])


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_committed_boards(name: str) -> None:
    pcb = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    text = pcb.read_text(encoding="utf-8")
    a = mine_board(name, text)
    check(a)
    assert dump_yaml(a.doc) == dump_yaml(mine_board(name, text).doc)
    assert a.summary["counts"]["net_classes"] > 0


def test_positions_use_file_frame_with_nonzero_origin() -> None:
    shifted = board(fp("U1", 110, 210, ("A",), locked=True)).replace(
        "(start 0 0) (end 40 30)", "(start 100 200) (end 140 230)"
    )
    doc = check(mine_board("t", shifted)).copy()
    assert doc["anchors"][0]["at_mm"] == [110.0, 210.0]
    assert "origin_mm" not in doc["x-label-miner"]
