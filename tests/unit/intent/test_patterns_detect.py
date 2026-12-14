"""The layout pattern detector on the code-built multi-channel board."""

from __future__ import annotations

import json
from functools import cache
from typing import Any

import pattern_board_builder as pb

from copperlint.intent.lint import CheckContext, check
from copperlint.intent.patterns.detect import Detection, detect_patterns
from copperlint.io.kicad_file.reader import parse_board
from copperlint.tools.label_miner import mine_board


@cache
def _static(sheets: bool, placement: pb.PlacementName = "ideal") -> Any:
    return parse_board(pb.board_text(sheets=sheets, placement=placement, seed=3)).static


def _anchored(sheets: bool) -> dict[str, Any]:
    anchor = {
        "id": "a_j1",
        "component": pb.tokens(sheets=sheets)["J1"],
        "edge": "W",
        "status": "approved",
        "provenance": {"by": "human"},
    }
    return {"anchors": [anchor]}


def _of(found: Detection, kind: str) -> list[dict[str, Any]]:
    return [e for e in found.entries if e["kind"] == kind]


def _names(sheets: bool) -> dict[str, str]:
    return {path: name for name, path in pb.tokens(sheets=sheets).items()}


def _channels(entry: dict[str, Any], sheets: bool) -> list[list[str]]:
    names = _names(sheets)
    return [[names[t] for t in c["parts"]] for c in entry["channels"]]


def _check(sheets: bool) -> None:
    found = detect_patterns(_static(sheets))
    (array,) = _of(found, "array")
    channels = _channels(array, sheets)
    assert [c[0] for c in channels] == [f"CH{k}/U" for k in range(1, 9)]
    for k, members in enumerate(channels, 1):
        assert len(members) == 4
        if sheets:
            assert sorted(members) == sorted(f"CH{k}/{r}" for r in pb.CHANNEL_ROLES)
        else:  # the VDD decaps are interchangeable in the netlist
            assert {f"CH{k}/U", f"CH{k}/R", f"CH{k}/C1"} <= set(members)
    for column in zip(*channels, strict=True):  # one column holds one role
        assert len({m.split("/")[1] for m in column}) == 1
    (chain,) = _of(found, "chain")
    names = _names(sheets)
    hops = [(x["from"].partition("."), x["to"].partition(".")) for x in chain["links"]]
    assert [(names[a[0]], a[2], names[b[0]], b[2]) for a, b in hops] == [
        (f"CH{k}/U", "DOUT", f"CH{k + 1}/U", "DIN") for k in range(1, 8)
    ]
    assert chain["array"] == array["id"] and array["order_from"] == {"chain": chain["id"]}
    (bank,) = _of(found, "bank")
    assert [names[t] for t in bank["parts"]] == [f"RB{k}" for k in range(1, 9)]
    assert names[bank["source"]] == "U0"
    (mirror,) = _of(found, "mirror")
    left, right = _channels(mirror, sheets)
    assert [m.split("/")[0] for m in left] == ["A"] * 4
    assert right == [f"B/{m.split('/')[1]}" for m in left]
    assert not _of(found, "edge_rail")
    assert any("edge rail J1, J2" in line for line in found.listed)
    assert "lattice" not in array
    assert all(e["status"] == "proposed" for e in found.entries)


def test_sheet_variant() -> None:
    _check(True)


def test_flat_variant_by_isomorphism() -> None:
    _check(False)


def test_rail_proposed_with_an_approved_anchor() -> None:
    found = detect_patterns(_static(True), _anchored(True))
    (rail,) = _of(found, "edge_rail")
    names = _names(True)
    assert [names[t] for t in rail["parts"]] == [f"J{k}" for k in range(1, 9)]
    assert rail["edge"] == "W" and rail["pitch_mm"] > 0 and "assume" in rail["note"]
    assert rail["array"] == _of(found, "array")[0]["id"]


def test_anchor_positions_give_pitch_and_lattice() -> None:
    intent = _anchored(True)
    first = intent["anchors"][0]
    first["at_mm"] = [3, 10]
    intent["anchors"].append({**first, "id": "a_j3", "component": pb.tokens()["J3"], "at_mm": [3, 25]})
    found = detect_patterns(_static(True), intent)
    assert _of(found, "edge_rail")[0]["pitch_mm"] == 7.5
    assert _of(found, "array")[0]["lattice"] == {"pitch_mm": [0, 7.5], "per_row": 8}


def test_proposals_pass_the_intent_linter() -> None:
    for sheets in (True, False):
        found = detect_patterns(_static(sheets), _anchored(sheets))
        doc = {
            "schema": "copperlint/intent@0",
            "project": {"name": "pattern_board"},
            "layout_patterns": list(found.entries),
        }
        errors = [f for f in check(doc, CheckContext(static=_static(sheets))) if f.severity == "error"]
        assert errors == []


def test_placement_is_not_read_and_output_is_stable() -> None:
    for sheets in (True, False):
        ideal = detect_patterns(_static(sheets))
        other = detect_patterns(_static(sheets, "scrambled"))
        assert json.dumps([ideal.entries, ideal.listed]) == json.dumps([other.entries, other.listed])


def test_miner_adds_the_section_only_when_asked() -> None:
    text = pb.board_text()
    assert "layout_patterns" not in mine_board("p", text).doc
    mined = mine_board("p", text, patterns=True)
    assert mined.summary["counts"]["layout_patterns"] == len(mined.doc["layout_patterns"]) == 4
    assert any("edge rail" in line for line in mined.summary["unmapped"])
