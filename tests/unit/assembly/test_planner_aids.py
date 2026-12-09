"""Planner aids: region forms expanded into polygons on the outline box, region totals in the check, the
graph fill, note markers anywhere in a note, flagged rows, spec error counts, pin nets of small parts and
decaps dealt by their designator tag."""

from __future__ import annotations

import math
from typing import Any

import pytest

from copperlint.core.model import Footprint
from copperlint.intent.assembly import author as au
from copperlint.intent.assembly import graph as ng
from copperlint.intent.assembly import model
from copperlint.intent.assembly import plancheck as pc
from copperlint.intent.assembly import regions as rg
from copperlint.intent.assembly import report as asm_report
from copperlint.intent.assembly.params import DEFAULT, from_doc
from copperlint.intent.assembly.propose import propose_plan

from .boards import build, cap, ic, part, res

MM = 1_000_000
BOX = (10 * MM, 20 * MM, 110 * MM, 70 * MM)
"""A 100 x 50 mm outline box at (10, 20) in KiCad board nm: top edge y = 20, bottom y = 70."""


def _expand(regions: Any, box: Any = BOX) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    errs: list[tuple[str, str]] = []
    out = rg.expand(regions, box, lambda p, m: errs.append((p, m)))
    return out, errs


def _poly(region: dict[str, Any]) -> list[list[float]]:
    return region["polygon_mm"]


# --------------------------------------------------------------------------- region forms


def test_a_corner_box_is_a_polygon_in_that_corner_with_y_growing_down() -> None:
    out, errs = _expand(
        [
            {"id": "tl", "corner": "top_left", "width_mm": 45, "depth_mm": 25},
            {"id": "br", "domain": "power", "corner": "SE", "width_mm": 10, "depth_mm": 5.5},
        ]
    )
    assert errs == []
    assert out[0] == {"id": "tl", "domain": None, "polygon_mm": [[10, 20], [55, 20], [55, 45], [10, 45]]}
    assert _poly(out[1]) == [[100, 64.5], [110, 64.5], [110, 70], [100, 70]]
    assert out[1]["domain"] == "power"


def test_an_edge_end_and_a_span_of_an_edge_are_polygons() -> None:
    out, errs = _expand(
        [
            {"id": "bl", "edge": "bottom", "at": "left", "length_mm": 60, "depth_mm": 20},
            {"id": "rt", "edge": "E", "at": "top", "length_mm": 10, "depth_mm": 5},
            {"id": "lb", "edge": "left", "at": "bottom", "length_mm": 10, "depth_mm": 5},
            {"id": "mid", "edge_band": {"edge": "top", "depth_mm": 8, "from_pct": 25, "to_pct": 75}},
            {"id": "mm", "edge_band": {"edge": "W", "depth_mm": 4, "from_mm": 5, "to_mm": 15}},
            {"id": "open", "edge_band": {"edge": "S", "depth_mm": 3, "from_pct": 90}},
        ]
    )
    assert errs == []
    p = {r["id"]: _poly(r) for r in out}
    assert p["bl"] == [[10, 50], [70, 50], [70, 70], [10, 70]]  # 60 mm from the left end of the bottom edge
    assert p["rt"] == [[105, 20], [110, 20], [110, 30], [105, 30]]
    assert p["lb"] == [[10, 60], [15, 60], [15, 70], [10, 70]]
    assert p["mid"] == [[35, 20], [85, 20], [85, 28], [35, 28]]  # x 25 % .. 75 % of 100 mm
    assert p["mm"] == [[10, 25], [14, 25], [14, 35], [10, 35]]  # y from the top end of the left edge
    assert p["open"] == [[100, 67], [110, 67], [110, 70], [100, 70]]  # to_pct defaults to the end


def test_a_whole_edge_band_stays_the_contracts_form_and_edge_words_are_normalised() -> None:
    out, errs = _expand([{"id": "e", "domain": "analog", "edge_band": {"edge": "right", "depth_mm": 45}}])
    assert errs == [] and out == [{"id": "e", "domain": "analog", "edge_band": {"edge": "E", "depth_mm": 45}}]
    # the depth as written: the plan file of a spec without the new forms is unchanged
    assert type(out[0]["edge_band"]["depth_mm"]) is int
    out, _ = _expand([{"id": "p", "polygon_mm": [[0, 0], [1, 0], [1, 1]]}], None)
    assert out == [{"id": "p", "domain": None, "polygon_mm": [[0, 0], [1, 0], [1, 1]]}]  # no box needed
    whole, _ = _expand(
        [{"id": "w", "edge_band": {"edge": "E", "depth_mm": 45, "from_pct": 0, "to_pct": 100}}]
    )
    assert rg.bbox(whole[0], BOX) == rg.bbox(out_band := {"edge_band": {"edge": "E", "depth_mm": 45}}, BOX)
    assert out_band and rg.bbox(whole[0], BOX) == (65 * MM, 20 * MM, 110 * MM, 70 * MM)


def test_region_forms_are_deterministic_and_rounded_to_a_nanometre() -> None:
    odd = (1, 3, 100_000_002, 33_333_336)
    spec = [
        {"id": "a", "edge_band": {"edge": "N", "depth_mm": 1.0000005, "from_pct": 33.3333, "to_pct": 66.6}}
    ]
    first, errs = _expand(spec, odd)
    assert errs == [] and all(first == _expand(spec, odd)[0] for _ in range(5))
    for x, y in _poly(first[0]):
        assert model.mm_value(model.mm_to_nm(x)) == x and model.mm_value(model.mm_to_nm(y)) == y


@pytest.mark.parametrize(
    ("region", "path", "words"),
    [
        (5, "regions[0]", "a region is an object"),
        ({"corner": "top_left", "width_mm": 1, "depth_mm": 1}, "regions[0].id", "needs an id"),
        ({"id": "x"}, "regions[0]", "exactly one of"),
        ({"id": "x", "corner": "top_left", "edge": "N"}, "regions[0]", "found corner, edge"),
        ({"id": "x", "corner": "middle", "width_mm": 1, "depth_mm": 1}, "regions[0].corner", "a corner"),
        ({"id": "x", "corner": "NW", "width_mm": math.nan, "depth_mm": 1}, "regions[0].width_mm", "number"),
        ({"id": "x", "corner": "NW", "width_mm": math.inf, "depth_mm": 1}, "regions[0].width_mm", "number"),
        ({"id": "x", "corner": "NW", "width_mm": True, "depth_mm": 1}, "regions[0].width_mm", "number"),
        ({"id": "x", "corner": "NW", "width_mm": "45", "depth_mm": 1}, "regions[0].width_mm", "number"),
        ({"id": "x", "corner": "NW", "width_mm": 101, "depth_mm": 1}, "regions[0].width_mm", "(0, 100]"),
        ({"id": "x", "corner": "NW", "width_mm": 0, "depth_mm": 1}, "regions[0].width_mm", "(0, 100]"),
        ({"id": "x", "corner": "NW", "width_mm": 1e308, "depth_mm": 1}, "regions[0].width_mm", "number"),
        ({"id": "x", "corner": "NW", "width_mm": 10**400, "depth_mm": 1}, "regions[0].width_mm", "number"),
        (
            {"id": "x", "edge_band": {"edge": "N", "depth_mm": 1, "from_pct": -(10**400)}},
            "from_pct",
            "[0, 100]",
        ),
        ({"id": "x", "edge_band": {"edge": "N", "depth_mm": 10**400}}, "depth_mm", "(0, 100]"),
        ({"id": "x", "corner": "NW", "width_mm": 1, "depth_mm": 51}, "regions[0].depth_mm", "(0, 50]"),
        (
            {"id": "x", "corner": "NW", "width_mm": 1, "depth_mm": 1, "length_mm": 2},
            "regions[0].length_mm",
            "not",
        ),
        (
            {"id": "x", "edge": "bottom", "at": "top", "length_mm": 1, "depth_mm": 1},
            "regions[0].at",
            "left or",
        ),
        ({"id": "x", "edge": "Q", "at": "left", "length_mm": 1, "depth_mm": 1}, "regions[0].edge", "an edge"),
        (
            {"id": "x", "edge": "N", "at": "left", "length_mm": -1, "depth_mm": 1},
            "regions[0].length_mm",
            "number",
        ),
        ({"id": "x", "edge_band": [1]}, "regions[0].edge_band", "must be an object"),
        (
            {"id": "x", "edge_band": {"edge": "N", "depth_mm": 1, "from_pct": 50, "to_pct": 50}},
            "regions[0]",
            "from <",
        ),
        ({"id": "x", "edge_band": {"edge": "N", "depth_mm": 1, "from_pct": -1}}, "from_pct", "[0, 100]"),
        ({"id": "x", "edge_band": {"edge": "N", "depth_mm": 1, "to_pct": 101}}, "to_pct", "[0, 100]"),
        (
            {"id": "x", "edge_band": {"edge": "N", "depth_mm": 1, "from_pct": 1, "to_mm": 2}},
            "edge_band",
            "not both",
        ),
        ({"id": "x", "edge_band": {"edge": "N", "depth_mm": 1, "to_mm": 101}}, "to_mm", "[0, 100]"),
        ({"id": "x", "edge_band": {"edge": "N", "depth_mm": 1, "side": 2}}, "edge_band.side", "unknown"),
        ({"id": "x", "edge_band": {"edge": "N", "depth_mm": 0}}, "depth_mm", "(0, 100]"),
        ({"id": "x", "domain": "rf", "corner": "NW", "width_mm": 1, "depth_mm": 1}, "domain", "must be"),
        (
            {"id": "x", "corner": "NW", "width_mm": 1, "depth_mm": 1, "shape": 1},
            "regions[0].shape",
            "unknown",
        ),
    ],
)
def test_hostile_region_input_is_an_error_never_an_exception(region: Any, path: str, words: str) -> None:
    out, errs = _expand([region])
    assert out == [] and errs, region
    assert any(path in p and words in m for p, m in errs), errs


def test_region_limits_duplicates_and_a_board_without_an_outline() -> None:
    many = [{"id": f"r{i}", "corner": "NW", "width_mm": 1, "depth_mm": 1} for i in range(rg.MAX_REGIONS + 5)]
    out, errs = _expand(many)
    assert len(out) == rg.MAX_REGIONS and errs == [("regions", f"at most {rg.MAX_REGIONS} regions")]
    out, errs = _expand([{"id": "a", "corner": "NW", "width_mm": 1, "depth_mm": 1}] * 2)
    assert len(out) == 1 and errs == [("regions[1].id", "duplicate region id")]
    out, errs = _expand([{"id": "a", "corner": "NW", "width_mm": 1, "depth_mm": 1}], None)
    assert out == [] and "board outline" in errs[0][1]
    assert _expand("abc")[1] == [("regions", "must be a list")] and _expand(None) == ([], [])


# --------------------------------------------------------------------------- the author and the check


def _board() -> tuple[Any, Any, Any]:
    parts = [
        ic("U1", ["+3V3"], ["SDA", "OUT1"]),
        cap("C1", "+3V3"),
        res("R1", "SDA", "+3V3"),
        res("R2", "OUT1", "LOAD"),
        ic("U2", ["+3V3"], ["X"]),
        res("R3", "X", "+3V3"),
        ic("U3", ["+5V"], ["Y"], sheet="B"),
        res("R4", "Y", "+5V", sheet="B"),
    ]
    return build(parts)


SPEC: dict[str, Any] = {
    "regions": [
        {"id": "tl", "domain": "power", "corner": "top_left", "width_mm": 45, "depth_mm": 25},
        {"id": "east", "edge_band": {"edge": "E", "depth_mm": 10, "from_pct": 0, "to_pct": 50}},
    ],
    "groups": [
        {
            "id": "blk",
            "region": "tl",
            "members": ["C1", "R1", "R2", "R3"],
            "children": [{"id": "u1", "members": ["U1"]}, {"id": "u2", "members": ["U2"]}],
        },
        {"id": "other", "region": "tl", "members": ["R4"], "children": [{"id": "u3", "members": ["U3"]}]},
    ],
}


def _author(spec: Any = SPEC, fill: Any = True, params: Any = DEFAULT, box: Any = BOX) -> au.Authored:
    static, facts, doc = _board()
    return au.author(spec, static, facts, doc, params, board_file="b", actor="t", fill=fill, outline=box)


def _where(out: au.Authored) -> dict[str, str]:
    return {m["ref"]: c["id"] for c in out.doc["clusters"] for m in c["members"]}


def test_the_author_writes_the_forms_as_ordinary_regions_and_checks_group_regions() -> None:
    doc = _author().doc
    assert doc["regions"] == [
        {"id": "east", "domain": None, "polygon_mm": [[100, 20], [110, 20], [110, 45], [100, 45]]},
        {"id": "tl", "domain": "power", "polygon_mm": [[10, 20], [55, 20], [55, 45], [10, 45]]},
    ]
    model.validate(doc)  # the runner's contract: polygons and whole-edge bands only
    bad = {**SPEC, "groups": [{**SPEC["groups"][0], "region": "nowhere"}, SPEC["groups"][1]]}
    with pytest.raises(au.SpecError) as info:
        _author(bad)
    assert [e["path"] for e in info.value.errors] == ["groups[0].region"]
    assert "regions: east, tl" in info.value.errors[0]["message"]
    broken = {**SPEC, "regions": [{**SPEC["regions"][0], "width_mm": -1}, SPEC["regions"][1]]}
    with pytest.raises(au.SpecError) as info:  # only the region's own error, not one per group using it
        _author(broken)
    assert [e["path"] for e in info.value.errors] == ["regions[0].width_mm"]
    with pytest.raises(au.SpecError) as info:
        _author(box=None)
    assert "board outline" in info.value.errors[0]["message"]


def test_the_graph_fill_adds_dependents_to_their_masters_leaf_inside_the_block() -> None:
    plain = _author()
    assert _where(plain)["R1"] == "blk" and plain.report["summary"]["fill"] is True
    out = _author(fill="graph")
    w = _where(out)
    assert (w["R1"], w["R2"], w["R3"], w["R4"]) == ("u1", "u1", "u2", "u3")
    added = {m["ref"]: m for c in out.doc["clusters"] for m in c["members"] if m.get("tie") == "graph"}
    assert added["R1"]["via"] == "pull-up SDA" and set(added) == {"R1", "R2", "R3", "R4"}
    s = out.report["summary"]
    assert s["fill"] == "graph" and s["graph"] == {"added": 4, "room": 0} and out.filled["graph"] == 4
    rows = out.report["graph"]
    assert rows[0] == {
        "leaf": "u1",
        "block": "blk",
        "master": "U1",
        "add": [
            {"ref": "R1", "why": "pull-up SDA", "conf": "medium"},
            {"ref": "R2", "why": "series LOAD/OUT1", "conf": "medium"},
        ],
    }
    compact = [r for sec, r in asm_report.rows(out.report, "compact") if sec == "graph"]
    assert compact[0] == {
        "leaf": "u1",
        "master": "U1",
        "add": ["R1 pull-up SDA ~medium", "R2 series LOAD/OUT1 ~medium"],
    }
    assert _author(fill="graph").doc == out.doc  # deterministic


def test_the_graph_fill_keeps_the_leaf_part_limit_and_reports_the_rest() -> None:
    small = from_doc({"split": {"start_parts": 2}})
    out = _author(fill="graph", params=small)
    w = _where(out)
    assert sorted(r for r, c in w.items() if c == "u1") == ["C1", "U1"]  # the decap first, then full
    assert w["R1"] == w["R2"] == "blk"
    loose = {p["ref"]: p for blk in out.report["loose"] for p in blk["parts"]}
    assert loose["R1"] == {"ref": "R1", "why": "room", "detail": "U1 in u1"}
    assert out.report["summary"]["graph"] == {"added": 2, "room": 2}
    assert any(x["code"] == "graph_room" for x in out.warnings)
    compact = [r for sec, r in asm_report.rows(out.report, "compact") if sec == "loose"]
    assert compact[0]["room"] == ["R1 (U1 in u1)", "R2 (U1 in u1)"]


def test_the_graph_fill_never_crosses_a_block_and_leaves_guesses_and_singles() -> None:
    spec = {  # R4's master U3 is in another block; U2's leaf is single
        "groups": [
            {
                "id": "blk",
                "members": ["C1", "R1", "R3", "R4"],
                "children": [
                    {"id": "u1", "members": ["U1", "R2"]},
                    {"id": "u2", "single": True, "single_reason": "anchor", "members": ["U2"]},
                ],
            },
            {"id": "other", "children": [{"id": "u3", "members": ["U3"]}]},
        ]
    }
    w = _where(_author(spec, fill="graph"))
    assert w["R4"] == "blk" and w["R3"] == "blk" and w["R1"] == "u1"


def test_graph_fill_follows_high_and_medium_only() -> None:
    parts = [  # R1 sits between two drivers' nets: a guess (low), never filled
        part("U1", "Package_QFP:LQFP-32", [("1", "A", "output", "OUT"), ("2", "GND", "power_in", "VSS")]),
        part("U2", "Package_QFP:LQFP-32", [("1", "B", "output", "OUT"), ("2", "GND", "power_in", "VSS")]),
        res("R1", "A", "B"),
    ]
    static, facts, doc = build(parts)
    g = ng.build_graph(static, facts, doc, DEFAULT)
    r1 = next(i for i, f in enumerate(static.footprints) if f.ref == "R1")
    assert g.deps[r1].conf == "low"
    spec = {"groups": [{"id": "b", "members": ["R1"], "children": [{"id": "u1", "members": ["U1", "U2"]}]}]}
    out = au.author(spec, static, facts, doc, DEFAULT, board_file="b", actor="t", fill="graph", graph=g)
    assert _where(out)["R1"] == "b" and out.report["summary"]["graph"]["added"] == 0


def test_the_check_reads_the_forms_and_sums_each_region() -> None:
    static, facts, doc = _board()
    g = ng.build_graph(static, facts, doc, DEFAULT)
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=SPEC, fill=False, outline=BOX)
    out = pc.check_plan(g, static, DEFAULT, plan, BOX)
    assert out["board"]["box_mm"] == [10, 20, 110, 70] and "y grows down" in out["board"]["frame"]
    regions = {r["id"]: r for r in out["regions"]}
    tl = regions["tl"]
    assert tl["box_mm"] == [10, 20, 55, 45] and tl["mm2"] == 1125.0 and tl["groups"] == ["blk", "other"]
    body = sum(r["mm2"] for r in out["groups"] if r["id"] in ("blk", "other")) * DEFAULT.area_factor_permille
    assert tl["body_mm2"] == pytest.approx(body / 1000, abs=0.2)
    assert regions["east"]["groups"] == [] and regions["east"]["body_mm2"] == 0
    tiny = {
        **SPEC,
        "regions": [{"id": "tl", "corner": "NW", "width_mm": 1, "depth_mm": 1}, SPEC["regions"][1]],
    }
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=tiny, fill=False, outline=BOX)
    out = pc.check_plan(g, static, DEFAULT, plan, BOX)
    tl = {r["id"]: r for r in out["regions"]}["tl"]
    assert tl["flags"] == ["over_region"] and tl["pct"] > 100
    over = next(w for w in out["warnings"] if w["code"] == "over_region")
    assert any(x.startswith("tl: ") for x in over["first"]) and "blk" in over["first"]
    nested = {
        "regions": [{"id": "tl", "corner": "NW", "width_mm": 45, "depth_mm": 25}],
        "groups": [
            {
                "id": "blk",
                "region": "tl",
                "members": ["R1"],
                "children": [{"id": "u1", "region": "tl", "members": ["U1"]}],
            }
        ],
    }
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=nested, fill=False, outline=BOX)
    assert pc.check_plan(g, static, DEFAULT, plan, BOX)["regions"][0]["groups"] == ["blk"]  # counted once


def test_a_spec_with_errors_still_expands_its_regions_for_the_check() -> None:
    static, facts, doc = _board()
    g = ng.build_graph(static, facts, doc, DEFAULT)
    bad = {**SPEC, "groups": [*SPEC["groups"], {"id": "x", "members": ["Q99"]}]}
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=bad, fill=False, outline=BOX)
    out = pc.check_plan(g, static, DEFAULT, plan, BOX)
    assert out["spec_errors_n"] == 1 and out["spec_errors_more"] == 0
    assert {r["id"]: r.get("mm2") for r in out["regions"]}["tl"] == 1125.0


@pytest.mark.parametrize(
    "polygon",
    [
        [{"x": 1}, {"y": 2}, {"z": 3}],
        [[10**400, 0], [1, 0], [1, 1]],
        [[1, 2]],
        "abc",
        5,
    ],
)
def test_a_region_a_spec_error_kept_is_read_without_an_exception(polygon: Any) -> None:
    """The check reads a spec with errors leniently: a malformed polygon (the author's error) gets no box or
    area in the region totals, never an exception."""
    static, facts, doc = _board()
    g = ng.build_graph(static, facts, doc, DEFAULT)
    spec = {
        "regions": [{"id": "r", "polygon_mm": polygon}],
        "groups": [{"id": "a", "region": "r", "members": ["U1"]}],
    }
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=spec, fill=False, outline=BOX)
    out = pc.check_plan(g, static, DEFAULT, plan, BOX)
    assert out["spec_errors"][0]["path"].startswith("regions[0].polygon_mm")
    assert "mm2" not in out["regions"][0] and out["regions"][0]["groups"] == ["a"]


def test_spec_error_lists_say_how_many_more_there_are() -> None:
    static, facts, doc = _board()
    g = ng.build_graph(static, facts, doc, DEFAULT)
    spec = {"groups": [{"id": "x", "members": [f"Q{i}" for i in range(au.MAX_ERRORS + 20)]}]}
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=spec, fill=False)
    out = pc.check_plan(g, static, DEFAULT, plan, BOX)
    assert len(out["spec_errors"]) == 10 and out["spec_errors_n"] == au.MAX_ERRORS
    assert out["spec_errors_more"] == au.MAX_ERRORS - 10 and "stopped" in out["spec_errors_stopped"]
    view = pc.block_view(g, static, plan)["head"]
    assert len(view["spec_errors"]) == 3 and view["spec_errors_more"] == au.MAX_ERRORS - 3
    pc.cut_spec_errors(out, 3)
    assert len(out["spec_errors"]) == 3 and out["spec_errors_more"] == au.MAX_ERRORS - 3


def test_flagged_rows_are_the_ones_with_something_to_act_on() -> None:
    assert pc.flagged({"id": "a", "flags": ["lone"]}) and pc.flagged({"id": "a", "misplaced": ["x"]})
    assert pc.flagged({"id": "a", "apart": ["x"]})
    assert not pc.flagged({"id": "a", "misplaced_ok": ["x"]}) and not pc.flagged({"id": "a", "n": 3})


def test_a_cut_head_keeps_the_regions_over_their_area_first() -> None:
    head: dict[str, Any] = {
        "regions": [
            {"id": "a", "groups": ["g1", "g2", "g3", "g4", "g5", "g6", "g7", "g8", "+4"]},
            {"id": "b", "groups": ["g9"], "flags": ["over_region"]},
            {"id": "c", "groups": []},
        ]
    }
    pc.cut_regions(head, 2)
    assert [r["id"] for r in head["regions"]] == ["b", "a"] and head["regions_more"] == 1
    assert head["regions"][1]["groups"] == ["g1", "g2", "g3", "+9"]
    pc.cut_regions(head, 1)  # cut again: the counts add up
    assert [r["id"] for r in head["regions"]] == ["b"] and head["regions_more"] == 2
    small = {"regions": [{"id": "a", "groups": ["g1", "+1"]}]}
    pc.cut_regions(small, 5)
    assert small == {"regions": [{"id": "a", "groups": ["g1", "+1"]}]}


# --------------------------------------------------------------------------- notes


def test_note_markers_are_read_anywhere_in_a_note() -> None:
    folded = (
        "spec 2.1 says so. assume: CH1 is the upper channel ask: BNC order? "
        + "change: add a decap ack: U5 by design"
    )
    assert pc.note_items(folded) == [
        ("assume", "CH1 is the upper channel"),
        ("ask", "BNC order?"),
        ("change", "add a decap"),
        ("ack", "U5 by design"),
    ]
    assert pc.note_items("assume: a; then text\nASK: b") == [("assume", "a"), ("ask", "b")]
    assert pc.note_items("no markers, task: none") == [] and pc.note_items("assume:   ") == []
    static, facts, doc = _board()
    g = ng.build_graph(static, facts, doc, DEFAULT)
    spec = {
        "groups": [
            {"id": "a", "members": ["U1"], "note": folded},
            {"id": "b", "members": ["U2"], "note": "assume: CH1 is the upper channel"},
        ]
    }
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=spec, fill=False)
    notes = pc.check_plan(g, static, DEFAULT, plan, BOX)["notes"]
    assert notes["assume"] == {"n": 1, "first": ["a (+1 copies): CH1 is the upper channel"]}
    assert notes["ask"]["first"] == ["a: BNC order?"] and notes["change"]["first"] == ["a: add a decap"]


# --------------------------------------------------------------------------- the graph views


def test_parts_of_two_or_three_pins_show_their_pin_nets() -> None:
    diode = part("D1", "Diode_SMD:D_SMA", [("1", "+15V", None, "K_1"), ("2", "AVDD", None, "A_2")])
    tie = part("NT1", "NetTie:NetTie-2_SMD_Pad0.5mm", [("1", "GNDA", None, None), ("2", "GND", None, None)])
    static, facts, doc = build([ic("U1", ["AVDD"], ["S"]), diode, tie, cap("C9", "+15V", "AVDD")])
    g = ng.build_graph(static, facts, doc, DEFAULT)
    text = "\n".join(ng.text_lines(g, static))
    assert "D1 D K=+15V A=AVDD (on rails only)" in text  # pin names, numbered suffix dropped
    assert "C9 100n 0402 1=+15V 2=AVDD" in text  # no pin names: pad numbers
    assert "NT1 NetTie-2 other analog 0.2mm2 {1=GNDA 2=GND}" in text
    u1 = next(f for f in static.footprints if f.ref == "U1")
    assert ng.pin_nets(g, u1) == "VDD=AVDD VSS=GND S=S"
    big = ic("U2", ["AVDD"], ["S", "T"])
    assert ng.pin_nets(g, big) == ""  # more than three pins: none


# --------------------------------------------------------------------------- decaps by designator tag


def _tagged_cap(ref: str, net: str, tag: str, sheet: str = "A") -> Footprint:
    return part(
        ref,
        "Capacitor_SMD:C_0402_1005Metric",
        [("1", net, None, None), ("2", "GND", None, None)],
        sheet=sheet,
        value="100n",
        fields={"RptRef": tag},
    )


def _tagged_ic(ref: str, tag: str, sheet: str = "A") -> Footprint:
    return part(
        ref,
        "Package_QFP:LQFP-32",
        [("1", "+3V3", "power_in", "VDD"), ("2", "GND", "power_in", "VSS")],
        sheet=sheet,
        value=ref,
        fields={"RptRef": tag},
    )


def _homes(parts: list[Footprint]) -> dict[str, tuple[str, str]]:
    static, facts, doc = build(parts)
    d = propose_plan(static, facts, doc, DEFAULT, None, board_file="b.kicad_pcb")
    return {
        m["ref"]: (c["seed"]["ref"], m.get("via", ""))
        for c in d.doc["clusters"]
        if c.get("seed")
        for m in c["members"]
        if m["ref"].startswith("C")
    }


def test_a_decap_whose_tag_names_an_ic_on_a_shared_rail_goes_to_that_ic() -> None:
    parts = [
        _tagged_ic("U1", "U7"),
        _tagged_ic("U2", "U_FS"),
        _tagged_ic("U3", "U5+U8B"),
        _tagged_cap("C1", "+3V3", "C_DFS"),  # annotation order alone would give C1 to U1
        _tagged_cap("C2", "+3V3", "C_D7A"),
        _tagged_cap("C3", "+3V3", "C_D8B"),  # one unit of a two-unit package
        _tagged_cap("C4", "+3V3", "C_COM"),  # names no IC: annotation order
    ]
    homes = _homes(parts)
    assert homes["C1"] == ("U2", "tag") and homes["C2"] == ("U1", "tag") and homes["C3"] == ("U3", "tag")
    assert homes["C4"][1] == "shared_rail"


def test_a_tag_that_is_a_plain_reference_names_no_ic() -> None:
    parts = [  # a field holding a designator: C1's "C2" matching U2 is a coincidence of numbers
        _tagged_ic("U1", "U1"),
        _tagged_ic("U2", "U2"),
        _tagged_cap("C1", "+3V3", "C2"),
        _tagged_cap("C2", "+3V3", "C1"),
    ]
    homes = _homes(parts)
    assert homes["C1"][1] == homes["C2"][1] == "shared_rail"


def test_the_same_tag_on_two_channel_sheets_is_decided_by_the_sheet() -> None:
    parts = [
        _tagged_ic("U101", "U10", sheet="CH1"),
        _tagged_ic("U201", "U10", sheet="CH2"),
        _tagged_ic("U102", "U11", sheet="CH1"),
        _tagged_cap("C101", "+3V3", "C_D10A", sheet="CH1"),
        _tagged_cap("C201", "+3V3", "C_D10A", sheet="CH2"),
        _tagged_cap("C102", "+3V3", "C_D11B", sheet="CH1"),
    ]
    homes = _homes(parts)
    assert {c: h[0] for c, h in homes.items()} == {"C101": "U101", "C201": "U201", "C102": "U102"}
    assert homes["C101"][1] == homes["C102"][1] == "tag"  # C201 is the only cap on its sheet
    alike = [
        _tagged_ic("U1", "U10", sheet="X/P"),
        _tagged_ic("U2", "U10", sheet="X/Q"),
        _tagged_cap("C1", "+3V3", "C_D10", sheet="X/R"),
    ]
    assert _homes(alike)["C1"][1] == "shared_rail"  # two equally near: the tag decides nothing


def test_the_check_counts_a_part_once_in_the_region_that_holds_it() -> None:
    """A child with a region of its own counts there, not again under its parent's region; a child with no
    region of its own is judged against the region it inherits (its share, and over_region)."""
    static, facts, doc = _board()
    g = ng.build_graph(static, facts, doc, DEFAULT)
    spec = {
        "regions": [
            {"id": "tl", "corner": "NW", "width_mm": 45, "depth_mm": 25},
            {"id": "east", "edge_band": {"edge": "E", "depth_mm": 10}},
        ],
        "groups": [
            {
                "id": "blk",
                "region": "tl",
                "members": ["C1", "R1"],
                "children": [
                    {"id": "u1", "members": ["U1"]},
                    {"id": "u2", "region": "east", "members": ["U2"]},
                ],
            },
        ],
    }
    plan = pc.read_plan(static, facts, doc, DEFAULT, spec=spec, fill=False, outline=BOX)
    out = pc.check_plan(g, static, DEFAULT, plan, BOX)
    regions = {r["id"]: r for r in out["regions"]}
    groups = {r["id"]: r for r in out["groups"]}
    f = DEFAULT.area_factor_permille / 1000
    assert regions["east"]["body_mm2"] == pytest.approx(groups["u2"]["mm2"] * f, abs=0.2)
    blk_own = groups["blk"]["mm2"] - groups["u2"]["mm2"]  # blk with u1, without u2
    assert regions["tl"]["body_mm2"] == pytest.approx(blk_own * f, abs=0.2)
    assert groups["u1"]["pct"] == pytest.approx(100 * groups["u1"]["mm2"] * f / regions["tl"]["mm2"], abs=0.2)

    def check(w: float) -> tuple[dict[str, Any], dict[str, Any]]:
        tl = {"id": "tl", "corner": "NW", "width_mm": w, "depth_mm": w}
        plan = pc.read_plan(
            static,
            facts,
            doc,
            DEFAULT,
            spec={**spec, "regions": [tl, spec["regions"][1]]},
            fill=False,
            outline=BOX,
        )
        out = pc.check_plan(g, static, DEFAULT, plan, BOX)
        return {r["id"]: r for r in out["regions"]}, {r["id"]: r for r in out["groups"]}

    # 1 mm2: blk's parts in tl fill it to 97.5 %; with u2 (in east) counted again it would be 130 %
    regions, groups = check(1)
    assert regions["tl"]["pct"] < 100 and "over_region" not in regions["tl"].get("flags", [])
    assert "over_region" not in groups["blk"].get("flags", [])
    # 0.16 mm2: u1 alone (no region of its own) overfills the region it inherits
    _regions, groups = check(0.4)
    assert "over_region" in groups["u1"].get("flags", [])
    assert "over_region" not in groups["u2"].get("flags", [])  # its own region is the wide band
