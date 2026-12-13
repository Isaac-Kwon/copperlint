"""The synthetic multi-channel board: it parses, its ideal placement is HARD clean and it has the netlist and
geometry the layout pattern tests rely on."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pattern_board_builder import (
    CHANNEL_ROLES,
    CHANNELS,
    LEG_ROLES,
    PITCH_MM,
    PartSpec,
    board_text,
    intent,
    parts,
    tokens,
    write_board,
)

from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import lint_board

ROOT = Path(__file__).resolve().parents[2]
PART_COUNT = CHANNELS * 4 + CHANNELS + 1 + 8 + 1 + 8


def _hard(path: Path) -> list[dict[str, Any]]:
    body = lint_board(path).report["body"]
    found = [v for v in body["violations"] if v["tier"] == "HARD"]
    assert len(found) == body["summary"]["hard"]
    return found


def _by_name(**kw: Any) -> dict[str, PartSpec]:
    return {p.name: p for p in parts(**kw)}


def _nets(p: PartSpec) -> dict[str, str]:
    return {pad.function or pad.number: pad.net for pad in p.pads}


@pytest.mark.parametrize("sheets", [True, False])
def test_parses_with_every_part_and_unique_identity(sheets: bool) -> None:
    read = parse_board(board_text(sheets=sheets))
    fps = read.static.footprints
    assert len(fps) == PART_COUNT
    assert len({fp.ref for fp in fps}) == PART_COUNT
    assert {fp.symbol_path for fp in fps} == set(tokens(sheets=sheets).values())
    assert not read.warnings


@pytest.mark.parametrize("sheets", [True, False])
def test_ideal_placement_has_no_hard_finding(sheets: bool, tmp_path: Path) -> None:
    assert _hard(write_board(tmp_path / "b.kicad_pcb", sheets=sheets)) == []


def test_reference_placement_parks_the_other_channels_off_the_board() -> None:
    ideal, reference = _by_name(), _by_name(placement="reference")
    parked = {n for n, p in reference.items() if p.x > 100}
    assert parked == {f"CH{k}/{r}" for k in range(2, 9) for r in CHANNEL_ROLES} | {
        f"B/{r}" for r in LEG_ROLES
    }
    assert all(reference[n] == ideal[n] for n in ideal if n not in parked)
    assert len({(reference[n].x, reference[n].y) for n in parked}) == len(parked)


def test_reference_placement_is_hard_clean_apart_from_the_parked_parts(tmp_path: Path) -> None:
    found = _hard(write_board(tmp_path / "b.kicad_pcb", placement="reference"))
    assert {f["rule"] for f in found} == {"HARD-OUTLINE"}


def test_text_is_deterministic_and_the_scramble_follows_its_seed() -> None:
    assert board_text() == board_text()
    a = board_text(placement="scrambled", seed=1)
    assert a == board_text(placement="scrambled", seed=1)
    assert a != board_text(placement="scrambled", seed=2)
    assert a != board_text()


@pytest.mark.parametrize("sheets", [True, False])
def test_channels_are_exact_copies_one_pitch_apart(sheets: bool) -> None:
    by = _by_name(sheets=sheets)
    for k in range(2, CHANNELS + 1):
        for role in CHANNEL_ROLES:
            first, copy = by[f"CH1/{role}"], by[f"CH{k}/{role}"]
            assert (copy.x, copy.rot) == (first.x, first.rot)
            assert math.isclose(copy.y - first.y, PITCH_MM * (k - 1))
            assert (copy.lib, copy.value) == (first.lib, first.value)


def test_legs_are_mirror_images() -> None:
    by = _by_name()
    for role in LEG_ROLES:
        a, b = by[f"A/{role}"], by[f"B/{role}"]
        assert math.isclose(a.x + b.x, 100.0)
        assert (a.y, (180.0 - a.rot) % 360) == (b.y, b.rot % 360)


def test_sheet_instances_share_leaf_ids_and_offset_references() -> None:
    by = _by_name()
    for role in CHANNEL_ROLES:
        paths = [by[f"CH{k}/{role}"].path.split("/") for k in range(1, CHANNELS + 1)]
        assert len({p[2] for p in paths}) == 1
        assert len({p[1] for p in paths}) == CHANNELS
    assert [by[f"CH{k}/R"].ref for k in range(1, CHANNELS + 1)] == [f"R{k}01" for k in range(1, 9)]


def test_flat_variant_has_no_reference_offset_pattern() -> None:
    by = _by_name(sheets=False)
    assert all(p.path.count("/") == 1 for p in by.values())
    numbers = {
        r: [int(by[f"CH{k}/{r}"].ref.lstrip("URC")) for k in range(1, CHANNELS + 1)] for r in CHANNEL_ROLES
    }
    for i, a in enumerate(CHANNEL_ROLES):
        for b in CHANNEL_ROLES[i + 1 :]:
            assert len({y - x for x, y in zip(numbers[a], numbers[b], strict=True)}) > 1, (a, b)


@pytest.mark.parametrize("sheets", [True, False])
def test_netlist_has_the_chain_the_bank_and_the_rail(sheets: bool) -> None:
    by = _by_name(sheets=sheets)
    ics = [_nets(by[f"CH{k}/U"]) for k in range(1, CHANNELS + 1)]
    u0 = {pad.number: pad.net for pad in by["U0"].pads}
    assert _nets(by["U0"])["MOSI"] == ics[0]["DIN"]
    assert _nets(by["U0"])["MISO"] == ics[-1]["DOUT"]
    assert all(a["DOUT"] == b["DIN"] for a, b in zip(ics, ics[1:], strict=False))
    assert {n["SCLK"] for n in ics} == {"SCLK"}
    assert {n["CS"] for n in ics} == {"CS"}
    header = _nets(by["J9"])
    for k in range(1, CHANNELS + 1):
        rb = _nets(by[f"RB{k}"])
        assert (rb["1"], rb["2"]) == (u0[str(10 + k)], header[str(k)])
        assert _nets(by[f"J{k}"])["1"] == _nets(by[f"CH{k}/R"])["1"]


@pytest.mark.parametrize("approved", [True, False])
def test_intent_entries_name_parts_of_the_board(approved: bool) -> None:
    doc = intent(approved=approved, sheets=False)
    entries = {e["id"]: e for e in doc["layout_patterns"]}
    assert list(entries) == ["adc", "adc_chain", "jacks", "ctl_bank", "ain1_flow", "outs"]
    assert {e["status"] for e in entries.values()} == {"approved" if approved else "proposed"}
    paths = set(tokens(sheets=False).values())
    named = [t for c in entries["adc"]["channels"] + entries["outs"]["channels"] for t in c["parts"]]
    named += [link[end].rsplit(".", 1)[0] for link in entries["adc_chain"]["links"] for end in ("from", "to")]
    named += entries["jacks"]["parts"] + entries["ctl_bank"]["parts"] + [entries["ctl_bank"]["source"]]
    named += [t for stage in entries["ain1_flow"]["stages"] for t in stage]
    assert set(named) <= paths
    json.dumps(doc)


def test_intent_validates_against_the_schema() -> None:
    schema = json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8"))
    if "layout_patterns" not in schema["properties"]:
        pytest.skip("the intent schema has no layout_patterns section yet")
    for approved in (True, False):
        Draft202012Validator(schema).validate(intent(approved=approved))


def test_script_writes_the_board_and_refuses_a_path_in_the_repository(tmp_path: Path) -> None:
    script = str(ROOT / "scripts" / "make_pattern_board.py")
    out = tmp_path / "b.kicad_pcb"
    subprocess.run([sys.executable, script, "--out", str(out), "--flat"], check=True, capture_output=True)
    assert out.read_text(encoding="utf-8") == board_text(sheets=False)
    inside = ROOT / "pattern_board_refused.kicad_pcb"
    proc = subprocess.run(
        [sys.executable, script, "--out", str(inside)], capture_output=True, text=True, check=False
    )
    assert proc.returncode != 0
    assert not inside.exists()
