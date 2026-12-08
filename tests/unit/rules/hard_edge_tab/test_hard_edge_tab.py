"""HARD-EDGE-TAB, the HARD-OUTLINE tab exemption, the placer's tab snap and ``--split-edge-tabs``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.io.kicad_file.reader import load_board, parse_board
from copperlint.io.kicad_file.writer import split_edge_tabs
from copperlint.pipeline import default_ruleset, lint_board, load_fab, load_intent
from copperlint.placing import place_board
from copperlint.rules.base import Move
from copperlint.solver.evaluate import Evaluator, HardFindings
from copperlint.solver.place import PlaceConfig

ROOT = Path(__file__).resolve().parents[4]
SCHEMA = json.loads((ROOT / "schemas" / "place.schema.json").read_text(encoding="utf-8"))
MM = 1_000_000

# Board 40 x 30 mm at (100, 100). Card-edge part J1: a 10 mm wide, 4 mm deep tab open at y = -1 (footprint
# frame), pointing to +y, with four gold fingers inside it.
RECT = (
    "(gr_rect (start 100 100) (end 140 130) (stroke (width 0.1) (type default)) (fill no) "
    '(layer "Edge.Cuts") (uuid "r1"))'
)
FINGERS = "".join(
    f'(pad "{k + 1}" smd rect (at {x} 1.5) (size 1 2) (layers "F.Cu" "F.Mask") (uuid "f{k}"))'
    for k, x in enumerate((-3, -1, 1, 3))
)
TAB = (
    '(fp_line (start -5 -1) (end -5 3) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts") (uuid "t1"))'
    '(fp_line (start -5 3) (end 5 3) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts") (uuid "t2"))'
    '(fp_line (start 5 3) (end 5 -1) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts") (uuid "t3"))'
)
COURTYARD = (
    '(fp_rect (start -6 -3) (end 6 4) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") '
    '(uuid "c1"))'
)


def part(at: str, *, locked: bool = False) -> str:
    lock = "(locked yes)" if locked else ""
    return (
        '(footprint "Conn:CardEdge" (layer "F.Cu") (uuid "00000000-0000-0000-0000-000000000001") '
        f"(at {at}) {lock}"
        '(property "Reference" "J1" (at 0 0 0) (layer "F.SilkS"))'
        f"(attr smd) {FINGERS} {TAB} {COURTYARD})"
    )


def board_text(at: str, *, outline: str = RECT, locked: bool = False) -> str:
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A4")\n'
        '\t(layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n\t(setup)\n'
        f"\t{outline}\n\t{part(at, locked=locked)}\n)\n"
    )


def write(tmp: Path, text: str) -> Path:
    p = tmp / "b.kicad_pcb"
    p.write_text(text, encoding="utf-8")
    return p


def findings(tmp: Path, at: str, rule: str) -> list[dict[str, Any]]:
    body = lint_board(write(tmp, board_text(at)), project_exclusions=False).report["body"]
    return [v for v in body["violations"] if v["rule"] == rule and "J1" in v["refs"]]


def test_a_tab_inside_the_board_is_hard_with_its_distances(tmp_path: Path) -> None:
    (v,) = findings(tmp_path, "120 115", "HARD-EDGE-TAB")
    # ends (115, 114) and (125, 114) are 14 mm from the top edge, less the 0.05 mm tolerance each;
    # the tip (115, 118) is 12 mm inside
    assert v["magnitude_mm"] == pytest.approx(39.9)


def test_a_tab_on_the_edge_pointing_out_is_clean(tmp_path: Path) -> None:
    assert findings(tmp_path, "120 131", "HARD-EDGE-TAB") == []


def test_the_fingers_of_a_tab_on_the_edge_are_not_outside_the_board(tmp_path: Path) -> None:
    assert findings(tmp_path, "120 131", "HARD-OUTLINE") == []
    assert findings(tmp_path, "120 131", "EDGE-COURTYARD") == []


def test_a_tab_turned_into_the_board_is_hard(tmp_path: Path) -> None:
    (v,) = findings(tmp_path, "120 129 180", "HARD-EDGE-TAB")
    assert v["magnitude_mm"] == pytest.approx(4.0)  # ends on the edge, tip 4 mm inside


def test_a_tab_a_split_outline_already_runs_around_is_clean(tmp_path: Path) -> None:
    split = (
        '(gr_line (start 100 100) (end 140 100) (layer "Edge.Cuts"))'
        '(gr_line (start 140 100) (end 140 130) (layer "Edge.Cuts"))'
        '(gr_line (start 140 130) (end 125 130) (layer "Edge.Cuts"))'
        '(gr_line (start 115 130) (end 100 130) (layer "Edge.Cuts"))'
        '(gr_line (start 100 130) (end 100 100) (layer "Edge.Cuts"))'
    )
    body = lint_board(write(tmp_path, board_text("120 131", outline=split)), project_exclusions=False).report[
        "body"
    ]
    assert not [v for v in body["violations"] if v["rule"] in ("HARD-EDGE-TAB", "HARD-OUTLINE")]


def test_the_kept_tab_findings_follow_the_moves_of_the_tab_part() -> None:
    """``row_findings`` (what the legaliser keeps move by move) equals the full evaluation."""
    read = parse_board(board_text("120 115"))
    ev = Evaluator(
        read.static, read.placement, read.routing, load_intent(None), load_fab(None), default_ruleset()
    )
    found = HardFindings(ev)
    origin = read.static.origin
    for x, y, rot in ((120, 131, 0), (120, 129, 180000), (120, 115, 90000), (120, 131, 0)):
        bx, by = x * MM - origin[0], y * MM - origin[1]
        ev.apply(Move((0,), (bx,), (by,), (rot,), (0,)))
        found.check()
        tab = [v for v in ev.hard_violations() if v.rule == "HARD-EDGE-TAB"]
        assert [f for f in found.findings() if f[0] == "HARD-EDGE-TAB"] == [
            (v.rule, v.ids, v.magnitude) for v in tab
        ]


def _place(tmp: Path, text: str, *, split: bool) -> tuple[dict[str, Any], Path]:
    out = tmp / "copy.kicad_pcb"
    res = place_board(
        write(tmp, text),
        out,
        config=PlaceConfig(max_candidates=500, polish_max_passes=1),
        split_edge_tabs_in_copy=split,
    )
    return res.result, out


def test_the_placer_puts_the_tab_on_the_nearest_edge_and_splits_it_in_the_copy(tmp_path: Path) -> None:
    doc, out = _place(tmp_path, board_text("120 115"), split=True)
    body = doc["body"]
    errors = list(Draft202012Validator(SCHEMA, format_checker=FormatChecker()).iter_errors(doc))
    assert not errors, errors
    (moved,) = body["moved"]
    assert (moved["to"]["x_mm"], moved["to"]["y_mm"], moved["to"]["rot_deg"]) == (120, 131, 0)
    (tab,) = [r for r in body["by_rule"] if r["rule"] == "HARD-EDGE-TAB"]
    assert tab["before"]["count"] == 1 and tab["after"]["count"] == 0
    (sp,) = body["edge_splits"]
    assert (sp["ref"], sp["edge"], sp["ends_mm"]) == ("J1", "r1", [[115, 130], [125, 130]])
    copy = load_board(out)
    ys = copy.placement.outline.outer.pts[:, 1]
    assert int(ys.max()) - int(ys.min()) == 34 * MM  # the outline now runs around the 4 mm tab
    assert "gr_rect" not in out.read_text(encoding="utf-8")


def test_a_locked_tab_part_is_not_moved(tmp_path: Path) -> None:
    doc, _ = _place(tmp_path, board_text("120 115", locked=True), split=False)
    assert doc["body"]["moved"] == []
    assert "edge_splits" not in doc["body"]


# --------------------------------------------------------------------------- writer


LINES = (
    "(kicad_pcb\n"
    '\t(gr_line (start 100 130) (end 140 130) (stroke (width 0.1) (type default)) (layer "Edge.Cuts") '
    '(uuid "l1"))\n'
    ")\n"
)


def test_split_cuts_a_line_between_the_tab_ends_and_is_repeatable() -> None:
    text, (sp,) = split_edge_tabs(LINES, [("J1", (125 * MM, 130 * MM), (115 * MM, 130 * MM))])
    assert sp.edge == "l1" and sp.reason == ""
    assert "(start 100 130)" in text and "(end 115 130)" in text
    assert "(start 125 130)" in text and "(end 140 130)" in text
    assert "(width 0.1)" in text and '"l1"' not in text
    assert split_edge_tabs(LINES, [("J1", (125 * MM, 130 * MM), (115 * MM, 130 * MM))])[0] == text


def test_split_leaves_an_already_joined_tab_alone() -> None:
    text, _ = split_edge_tabs(LINES, [("J1", (115 * MM, 130 * MM), (125 * MM, 130 * MM))])
    again, (sp,) = split_edge_tabs(text, [("J1", (115 * MM, 130 * MM), (125 * MM, 130 * MM))])
    assert again == text and sp.edge is None and "already" in sp.reason


def test_split_reports_a_tab_off_every_edge() -> None:
    text, (sp,) = split_edge_tabs(LINES, [("J1", (115 * MM, 120 * MM), (125 * MM, 120 * MM))])
    assert text == LINES and sp.edge is None and sp.reason


# --------------------------------------------------------------------------- notches

# A jack J2 whose Edge.Cuts chain is a 4 x 2 mm notch open at y = 0, reaching to y = -2; its pad is outside.
NOTCH = (
    '(fp_line (start -2 0) (end -2 -2) (layer "Edge.Cuts"))'
    '(fp_line (start -2 -2) (end 2 -2) (layer "Edge.Cuts"))'
    '(fp_line (start 2 -2) (end 2 0) (layer "Edge.Cuts"))'
)


def notch_board(at: str) -> str:
    jack = (
        '(footprint "Conn:Jack" (layer "F.Cu") (uuid "00000000-0000-0000-0000-000000000002") '
        f'(at {at}) (property "Reference" "J2" (at 0 0 0) (layer "F.SilkS")) (attr smd) '
        '(pad "1" smd rect (at 0 3) (size 1 1) (layers "F.Cu" "F.Mask") (uuid "p1")) '
        f"{NOTCH} "
        '(fp_rect (start -3 -2.5) (end 3 4) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") '
        '(uuid "c2")))'
    )
    return board_text("200 200").replace(part("200 200"), jack)


def notch_findings(tmp: Path, at: str) -> list[dict[str, Any]]:
    body = lint_board(write(tmp, notch_board(at)), project_exclusions=False).report["body"]
    return [v for v in body["violations"] if v["rule"] == "HARD-EDGE-TAB"]


def test_a_notch_cutting_into_the_board_is_clean(tmp_path: Path) -> None:
    assert notch_findings(tmp_path, "120 130") == []


def test_a_notch_turned_out_of_the_board_is_hard(tmp_path: Path) -> None:
    (v,) = notch_findings(tmp_path, "120 130 180")
    assert v["magnitude_mm"] == pytest.approx(2.0)
    assert "notch" in v["hint"] and "inward" in v["hint"]


def test_the_placer_turns_a_notch_into_the_board(tmp_path: Path) -> None:
    doc, _ = _place(tmp_path, notch_board("120 115"), split=False)
    (moved,) = doc["body"]["moved"]
    assert (moved["to"]["x_mm"], moved["to"]["y_mm"], moved["to"]["rot_deg"]) == (120, 130, 0)
