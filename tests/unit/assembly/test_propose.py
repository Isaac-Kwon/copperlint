"""The cluster proposer: nesting, splits, ids, order and determinism (AS-6, AS-8 to AS-10)."""

from __future__ import annotations

import copy
import random
import re
from pathlib import Path
from typing import Any

import pytest

from copperlint.core.model import BoardStatic
from copperlint.intent import facts as facts_mod
from copperlint.intent.assembly import model
from copperlint.intent.assembly.params import DEFAULT, Params
from copperlint.intent.assembly.propose import propose_plan
from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.solver.place.geom import outline_box

from .boards import build, cap, clusters_by_seed, conn, entry, hole, ic, ind, refs, res, xtal

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))


def _draft(parts, intent=None, params=DEFAULT, box=None):  # type: ignore[no-untyped-def]
    static, facts, doc = build(parts, intent)
    return static, propose_plan(static, facts, doc, params, box, board_file="b.kicad_pcb")


def _by_id(doc: Any) -> dict[str, Any]:
    return {c["id"]: c for c in doc["clusters"]}


def _blocks(doc: Any) -> list[Any]:
    return [c for c in doc["clusters"] if c["kind"] == "block"]


def test_draft_is_a_valid_plan() -> None:
    parts = [ic("U1", ["+3V3"], ["S"]), ic("U2", ["+3V3"], ["S"], sheet="B"), cap("C1", "+3V3", sheet="B")]
    static, d = _draft(parts)
    model.validate(d.doc)
    assert d.plan.plan_hash == d.doc["plan_hash"]
    assert d.plan.warnings == ()


# AS-8 -------------------------------------------------------------------------------------------------


def test_analog_channel_entry_makes_a_parent_block() -> None:
    parts = [
        ic("U1", ["+3V3"]),
        ic("U2", ["+3V3"], sheet="B"),
        cap("C1", "+3V3"),
        cap("C2", "+3V3", sheet="B"),
    ]
    intent = {
        "analog_channels": [
            entry(
                "ch1",
                stages=[
                    {"role": "driver", "parts": ["U2"]},
                    {"role": "converter", "parts": ["U1"], "pin": "U1.1"},
                ],
            )
        ]
    }
    _, d = _draft(parts, intent)
    by = clusters_by_seed(d.doc)
    block = _by_id(d.doc)["blk-analog_channels-ch1"]
    assert block["kind"] == "block"
    assert by["U1"]["parent"] == block["id"] == by["U2"]["parent"]
    assert block["seed"] is None


def test_nested_entries_nest() -> None:
    parts = [ic("U1", ["+3V3"]), ic("U2", ["+3V3"], sheet="B"), ic("U3", ["+3V3"], sheet="C")]
    intent = {
        "groups": [entry("all", components=["U1", "U2", "U3"])],
        "analog_channels": [
            entry("ch1", stages=[{"role": "driver", "parts": ["U2"]}, {"role": "converter", "parts": ["U1"]}])
        ],
    }
    _, d = _draft(parts, intent)
    ids = _by_id(d.doc)
    inner, outer = ids["blk-analog_channels-ch1"], ids["blk-groups-all"]
    assert inner["parent"] == outer["id"]
    assert clusters_by_seed(d.doc)["U3"]["parent"] == outer["id"]
    assert clusters_by_seed(d.doc)["U1"]["parent"] == inner["id"]


def test_single_child_block_collapses_and_loose_part_keeps_a_block() -> None:
    parts = [ic("U1", ["+3V3"]), ic("U2", ["+3V3"], sheet="B"), hole("H1"), res("R9", "S", "GND")]
    intent = {
        "groups": [
            entry("g1", components=["U1", "H1"]),  # H1 is mechanical: nothing joins; one child, collapses
            entry("g2", components=["U2", "R9"]),  # R9 is loose: joins the block as an own member
        ]
    }
    _, d = _draft(parts, intent)
    ids = _by_id(d.doc)
    assert "blk-groups-g1" not in ids
    assert clusters_by_seed(d.doc)["U1"]["parent"] is None
    g2 = ids["blk-groups-g2"]
    assert refs(g2) == ["R9"]
    assert clusters_by_seed(d.doc)["U2"]["parent"] == g2["id"]


def test_sheet_blocks_follow_the_symbol_path() -> None:
    parts = [
        ic("U1", ["+3V3"], sheet="A/B"),
        ic("U2", ["+3V3"], sheet="A/B"),
        ic("U3", ["+3V3"], sheet="A/C"),
        ic("U4", ["+3V3"], sheet="D"),
    ]
    _, d = _draft(parts)
    by = clusters_by_seed(d.doc)
    ids = _by_id(d.doc)
    sheet_ab = ids[by["U1"]["parent"]]
    assert sheet_ab["id"] == by["U2"]["parent"] and sheet_ab["kind"] == "block"
    sheet_a = ids[sheet_ab["parent"]]
    assert by["U3"]["parent"] == sheet_a["id"]  # a lone leaf of /A/C bubbles up to /A
    assert sheet_a["parent"] is None
    assert by["U4"]["parent"] is None  # one leaf on sheet D: no block


# AS-9 -------------------------------------------------------------------------------------------------


def test_big_leaf_is_split_into_a_core_and_satellite_leaves() -> None:
    rails = ["+3V3", "+1V8", "+2V5", "+5V"]
    parts = [ic("U1", rails)] + [cap(f"C{i}", rails[i % 4]) for i in range(40)]
    _, d = _draft(parts)
    blocks = _blocks(d.doc)
    assert len(blocks) == 1
    kids = [c for c in d.doc["clusters"] if c["parent"] == blocks[0]["id"]]
    assert len(kids) >= 4
    assert all(len(c["members"]) <= 12 for c in kids)
    assert sum(len(c["members"]) for c in kids) == 41
    core = clusters_by_seed(d.doc)["U1"]
    assert core["id"] in {k["id"] for k in kids} and len(core["members"]) == 12
    assert len({k["id"] for k in kids}) == len(kids)
    assert all(re.match(r"^cl-[0-9a-f]{10}(-\d+)?$", k["id"]) for k in kids)


def test_wide_body_splits_when_an_outline_is_known() -> None:
    parts = [ic("U1", ["+3V3"])] + [cap(f"C{i}", "+3V3") for i in range(6)]
    _, d = _draft(parts, box=(0, 0, 2_000_000, 2_000_000))
    assert len(_blocks(d.doc)) == 1
    _, d2 = _draft(parts, box=(0, 0, 200_000_000, 200_000_000))
    assert _blocks(d2.doc) == []


def _sheet_board(n_res: int, *, other_sheet: bool = False) -> list[Any]:
    """Two ICs on sheet A/B and ``n_res`` resistors there that no rule ties to either (both ends on nets
    no IC uses); with ``other_sheet`` two more ICs on A/C, so sheet A holds two sub-sheets."""
    parts = [ic("U1", ["+3V3"], ["S1"], sheet="A/B"), ic("U2", ["+3V3"], ["S2"], sheet="A/B")]
    parts += [res(f"R{i}", f"N{i}", f"M{i}", sheet="A/B") for i in range(1, n_res + 1)]
    if other_sheet:
        parts += [ic("U3", ["+3V3"], ["S3"], sheet="A/C"), ic("U4", ["+3V3"], ["S4"], sheet="A/C")]
    return parts


def _wired_board() -> list[Any]:
    """Sheet A/B with 25 untied parts: 10 on U1's pin S1 and one behind them, 12 on U2's pin, 2 on
    nothing."""
    parts = [ic("U1", ["+3V3"], ["S1"], sheet="A/B"), ic("U2", ["+3V3"], ["S2"], sheet="A/B")]
    parts += [res(f"R{i}", "S1", f"M{i}", sheet="A/B") for i in range(1, 11)]
    parts += [res("R11", "M1", "X11", sheet="A/B")]  # behind R1: joins through it
    parts += [res(f"R{i}", "S2", f"M{i}", sheet="A/B") for i in range(12, 24)]
    parts += [res(f"R{i}", f"Y{i}", f"Z{i}", sheet="A/B") for i in (24, 25)]  # wired to nothing here
    return parts


def test_a_sheet_block_within_the_limit_stays_whole() -> None:
    _, d = _draft(_sheet_board(24))  # two leaves' worth of untied parts
    by = clusters_by_seed(d.doc)
    sheet = _by_id(d.doc)[by["U1"]["parent"]]
    assert sheet["id"].startswith("sh-") and by["U2"]["parent"] == sheet["id"]
    assert len(sheet["members"]) == 24 and d.loose == ()
    assert not any("split" in n for n in d.notes) and by["U1"]["note"] == ""


def test_a_sheet_block_over_the_limit_splits_into_its_ic_clusters() -> None:
    _, d = _draft(_sheet_board(25))
    by = clusters_by_seed(d.doc)
    assert not any(c["id"].startswith("sh-") for c in d.doc["clusters"])
    assert by["U1"]["parent"] is None and by["U2"]["parent"] is None  # each IC's cluster stands alone
    for u in ("U1", "U2"):
        assert by[u]["note"] == "split from sheet sB: 25 parts outside any leaf, over 24 (2 leaves)"
    assert len(d.loose) == 25  # wired to neither IC: the fill places them
    assert [n for n in d.notes if "split" in n] == [
        "sheet sB (/sA/sB): split, 25 parts outside any leaf, over 24 (2 leaves); 2 clusters take its "
        "place, 0 of its 25 untied parts with the cluster they are wired to, 25 to the fill"
    ]
    model.validate(d.doc)


def test_a_split_sheet_keeps_the_parts_wired_to_an_ic_with_it() -> None:
    static, d = _draft(_wired_board())
    by = clusters_by_seed(d.doc)
    ids = _by_id(d.doc)
    b1, b2 = ids[by["U1"]["parent"]], ids[by["U2"]["parent"]]
    assert b1["id"].startswith("sh-") and b1["parent"] is None and b1["label"] == "U1 and wired parts"
    assert refs(b1) == sorted(f"R{i}" for i in range(1, 12))
    assert {m["via"] for m in b1["members"] if m["ref"] != "R11"} == {"wired:S1"}
    assert next(m for m in b1["members"] if m["ref"] == "R11")["via"] == "wired:M1"
    assert refs(b2) == sorted(f"R{i}" for i in range(12, 24))
    assert b1["note"] == (
        "split from sheet sB: 25 parts outside any leaf, over 24 (2 leaves); holds the parts wired to U1"
    )
    assert sorted(static.footprints[r].ref for r in d.loose) == ["R24", "R25"]
    model.validate(d.doc)


def test_a_cluster_takes_at_most_a_leaf_of_wired_parts() -> None:
    parts = [ic("U1", ["+3V3"], ["S1"], sheet="A/B"), ic("U2", ["+3V3"], ["S2"], sheet="A/B")]
    parts += [res(f"R{i}", "S1", f"M{i}", sheet="A/B") for i in range(1, 27)]
    _, d = _draft(parts)
    by = clusters_by_seed(d.doc)
    block = _by_id(d.doc)[by["U1"]["parent"]]
    assert len(block["members"]) == 12 and len(d.loose) == 14
    assert by["U2"]["parent"] is None and by["U2"]["note"].startswith("split from sheet sB: 26 parts")


def test_a_split_sheet_keeps_the_parts_on_an_ics_rail_with_it() -> None:
    parts = [ic("U1", ["+3V3"], ["S1"], sheet="A/B"), ic("U2", ["+5V"], ["S2"], sheet="A/B")]
    parts += [res(f"R{i}", f"N{i}", f"M{i}", sheet="A/B") for i in range(1, 24)]  # wired to nothing
    parts += [cap("C1", "+5V", sheet="A/B", value="100u")]  # a bulk capacitor no rule ties
    parts += [ind("L1", "+3V3", "VA", sheet="A/B"), cap("C2", "VA", sheet="A/B")]  # a ferrite and its filter
    static, d = _draft(parts)
    by = clusters_by_seed(d.doc)
    ids = _by_id(d.doc)
    b1, b2 = ids[by["U1"]["parent"]], ids[by["U2"]["parent"]]
    assert {m["ref"]: m["via"] for m in b1["members"]} == {"L1": "rail:+3V3", "C2": "wired:VA"}
    assert {m["ref"]: m["via"] for m in b2["members"]} == {"C1": "rail:+5V"}
    assert len(d.loose) == 23 and "3 of its 26 untied parts" in d.notes[-1]
    model.validate(d.doc)


def test_a_split_sub_sheet_leaves_its_clusters_in_the_parent_sheet() -> None:
    _, d = _draft(_sheet_board(25, other_sheet=True))
    by = clusters_by_seed(d.doc)
    ids = _by_id(d.doc)
    top = ids[by["U1"]["parent"]]
    assert top["id"].startswith("sh-") and top["parent"] is None and top["members"] == []
    assert by["U2"]["parent"] == top["id"]
    sub = ids[by["U3"]["parent"]]
    assert sub["parent"] == top["id"] and by["U4"]["parent"] == sub["id"]  # A/C is within the limit
    assert len(d.loose) == 25  # not handed to sheet A: the parent block would only grow


def test_a_sheet_block_wider_than_the_body_share_splits() -> None:
    parts = _sheet_board(2)
    _, d = _draft(parts, box=(0, 0, 200_000_000, 200_000_000))
    assert any(c["id"].startswith("sh-") for c in d.doc["clusters"])
    _, small = _draft(parts, box=(0, 0, 2_000_000, 2_000_000))
    assert not any(c["id"].startswith("sh-") for c in small.doc["clusters"])
    note = clusters_by_seed(small.doc)["U1"]["note"]
    assert note.startswith("split from sheet sB: body ") and "50 % of the outline's shorter side" in note


def test_the_sheet_split_is_deterministic() -> None:
    static, facts, intent = build([*_wired_board(), *_sheet_board(0, other_sheet=True)[2:]])
    texts = {
        model.dumps(propose_plan(static, f, intent, DEFAULT, None, board_file="b").doc)
        for f in (facts, _shuffled(facts, 1), _shuffled(facts, 2))
    }
    assert len(texts) == 1
    assert any("split" in c["note"] for c in model.loads(next(iter(texts)))["clusters"])


def test_the_sheet_split_follows_the_split_params() -> None:
    _, d = _draft(_sheet_board(25), params=Params(split_start_parts=13))
    assert any(c["id"].startswith("sh-") for c in d.doc["clusters"]) and d.loose == ()


# AS-10 ------------------------------------------------------------------------------------------------


def _ordered_board() -> tuple[BoardStatic, dict[str, Any], dict[str, Any]]:
    parts = [
        conn("J1", ["IN", "GND"]),
        ic("U_ADC", ["+3V3"], ["IN", "REFO"], sheet="B"),
        ic("U_REF", ["+3V3"], ["REFO"], sheet="C"),
        ic("U_MCU", ["+3V3"], ["XI", "XO"], sheet="D"),
        xtal("Y1", "XI", "XO", sheet="D"),
        cap("C21", "XI", value="12p", sheet="D"),
        cap("C22", "XO", value="12p", sheet="D"),
        ic("U_BUCK", ["VIN"], ["SW"], sheet="E"),
    ]
    intent = {
        "anchors": [entry("a1", component="J1", x_mm=0, y_mm=0)],
        "data_converters": [entry("adc", part="U_ADC")],
        "references": [entry("ref", part="U_REF", output_pin="U_REF.3", load_pins=["U_ADC.3"])],
        "regulators": [entry("buck", ic="U_BUCK", switch_nets=["SW"])],
    }
    return build(parts, intent)


def test_order_follows_the_tiers() -> None:
    static, facts, intent = _ordered_board()
    d = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    by = clusters_by_seed(d.doc)
    block = _by_id(d.doc)["blk-references-ref"]  # the reference entry ties the reference and its converter
    assert by["U_ADC"]["parent"] == block["id"] == by["U_REF"]["parent"]
    order = {
        "J1": by["J1"]["order"],
        "ADC": block["order"],
        "MCU": by["U_MCU"]["order"],
        "BUCK": by["U_BUCK"]["order"],
    }
    assert order["J1"] < order["ADC"] < order["MCU"] < order["BUCK"]
    assert by["U_ADC"]["order"] < by["U_REF"]["order"] or by["U_REF"]["order"] < by["U_ADC"]["order"]
    assert by["U_ADC"]["kind"] == "converter" and by["U_REF"]["kind"] == "reference"
    assert all(c["order"] % 10 == 0 for c in d.doc["clusters"])


def test_ids_survive_re_annotation() -> None:
    static, facts, intent = _ordered_board()
    d1 = propose_plan(static, facts, intent, DEFAULT, None, board_file="b.kicad_pcb")
    # the same board with every reference designator changed: ids come from the symbol paths
    fps = [
        fp.__class__(**{**{f: getattr(fp, f) for f in fp.__dataclass_fields__}, "ref": "Z" + fp.ref})
        for fp in static.footprints
    ]
    static2 = BoardStatic(tuple(fps), static.nets, static.stackup)
    intent2: dict[str, Any] = {
        k: v for k, v in intent.items() if k not in ("anchors", "data_converters", "references", "regulators")
    }
    facts2 = extract_facts(static2, None, intent2, {})
    d2 = propose_plan(static2, facts2, intent2, DEFAULT, None, board_file="b.kicad_pcb")
    ids1 = {c["seed"]["id"]: c["id"] for c in d1.doc["clusters"] if c["seed"]}
    ids2 = {c["seed"]["id"]: c["id"] for c in d2.doc["clusters"] if c["seed"]}
    for seed, cid in ids2.items():
        assert ids1[seed] == cid


# AS-6 -------------------------------------------------------------------------------------------------


def _fixture(path: Path) -> tuple[BoardStatic, dict[str, Any], Any]:
    text = path.read_text(encoding="utf-8")
    res_ = parse_board(text)
    facts = extract_facts(res_.static, res_.routing, {}, {})
    return res_.static, facts, res_.placement.outline


def _shuffled(facts: dict[str, Any], seed: int) -> dict[str, Any]:
    out = copy.deepcopy(facts)
    rng = random.Random(seed)
    for v in out.values():
        if isinstance(v, list):
            rng.shuffle(v)
    return out


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.parent.name)
def test_fixture_draft_is_deterministic(path: Path) -> None:
    static, facts, outline = _fixture(path)
    box = outline_box(outline)
    texts = [
        model.dumps(propose_plan(static, f, {}, DEFAULT, box, board_file=path.name).doc)
        for f in (facts, facts, _shuffled(facts, 1), _shuffled(facts, 2))
    ]
    assert len(set(texts)) == 1
    model.validate(model.loads(texts[0]))


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.parent.name)
def test_draft_does_not_depend_on_where_the_parts_are(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    moved = re.sub(
        r"(?m)^(\t\t\(at )(-?[0-9.]+) (-?[0-9.]+)",
        lambda m: f"{m.group(1)}{float(m.group(2)) + 41.5:.4f} {float(m.group(3)) - 17.25:.4f}",
        text,
    )
    assert moved != text
    docs = []
    for t in (text, moved):
        r = parse_board(t)
        facts = extract_facts(r.static, r.routing, {}, {})
        docs.append(
            model.dumps(propose_plan(r.static, facts, {}, DEFAULT, None, board_file="b.kicad_pcb").doc)
        )
    assert docs[0] == docs[1]


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.parent.name)
def test_fixture_draft_covers_each_part_once(path: Path) -> None:
    static, facts, _ = _fixture(path)
    d = propose_plan(static, facts, {}, DEFAULT, None, board_file=path.name)
    keys = [m["id"] for c in d.doc["clusters"] for m in c["members"]]
    assert len(keys) == len(set(keys))
    assert len(keys) + len(d.loose) == len(static.footprints)
    assert facts_mod is not None
