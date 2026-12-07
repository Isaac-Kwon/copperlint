"""DRC JSON import: mapping to footprints, tiers, filtering, schema shape, determinism."""

import json
from pathlib import Path

import pytest
from board_scan import scan_board
from jsonschema import Draft202012Validator

from copperlint.io.kicad_file.drc_import import (
    FootprintRef,
    ImportOptions,
    import_drc,
)

ROOT = Path(__file__).resolve().parents[3]
DATA = Path(__file__).parent / "data"
BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}


def _violation_validator() -> Draft202012Validator:
    schema = json.loads((ROOT / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
    sub = {"$schema": schema["$schema"], "$ref": "#/$defs/violation", "$defs": schema["$defs"]}
    return Draft202012Validator(sub)


def _load(name: str) -> tuple[dict, list[FootprintRef], dict[str, str]]:
    report = json.loads((DATA / f"{name}.drc.json").read_text(encoding="utf-8"))
    fps, pads = scan_board(ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb")
    return report, fps, pads


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_violations_match_schema_and_are_unique(name: str) -> None:
    report, fps, pads = _load(name)
    res = import_drc(report, fps, pads)
    assert res.violations
    validator = _violation_validator()
    for v in res.violations:
        validator.validate(v)
        assert len(v["refs"]) == len(v["ids"])
    assert len({v["id"] for v in res.violations}) == len(res.violations)


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_deterministic(name: str) -> None:
    report, fps, pads = _load(name)
    a = import_drc(report, fps, pads).violations
    b = import_drc(json.loads(json.dumps(report)), list(reversed(fps)), pads).violations
    assert a == b


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_noise_and_unconnected_dropped_by_default(name: str) -> None:
    report, fps, pads = _load(name)
    res = import_drc(report, fps, pads)
    assert "lib_footprint_mismatch" not in {
        v["hint"].split(")")[0][len("KiCad DRC (") :] for v in res.violations
    }
    assert sum(res.dropped.values()) > 0
    full = import_drc(report, fps, pads, ImportOptions(include_noise=True, include_unconnected=True))
    assert len(full.violations) > len(res.violations)


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_footprint_items_mostly_mapped(name: str) -> None:
    report, fps, pads = _load(name)
    m = import_drc(report, fps, pads).mapping
    total = sum(m.values())
    assert total > 0
    assert m["none"] / total < 0.05
    assert m["uuid"] + m["text"] > 0


def test_text_fallback_without_uuid_map() -> None:
    report, fps, _ = _load("n0183to2k")
    with_map = import_drc(report, fps, _load("n0183to2k")[2])
    without = import_drc(report, fps, {})
    assert without.mapping["uuid"] <= with_map.mapping["uuid"]
    assert without.mapping["text"] > with_map.mapping["text"]
    assert len(without.violations) == len(with_map.violations)


def test_nearest_fallback_and_board_level_items() -> None:
    fps = [
        FootprintRef("C1", "fp:a", 10.0, 10.0),
        FootprintRef("C2", "fp:b", 50.0, 50.0),
    ]
    report = {
        "violations": [
            {
                "type": "clearance",
                "severity": "error",
                "description": "Clearance violation (clearance 0.2000 mm; actual 0.1000 mm)",
                "items": [
                    {"description": "Pad 1 [GND]", "pos": {"x": 11.0, "y": 10.0}, "uuid": "u1"},
                    {
                        "description": "Track [GND] on F.Cu, length 3 mm",
                        "pos": {"x": 11.0, "y": 10.0},
                        "uuid": "u2",
                    },
                ],
            }
        ],
        "unconnected_items": [],
    }
    res = import_drc(report, fps, {})
    (v,) = res.violations
    assert v["refs"] == ["C1"] and v["ids"] == ["fp:a"]
    assert res.mapping["nearest"] == 1 and res.board_level_items == 1
    assert v["tier"] == "HARD" and v["magnitude_mm"] == 0.1
    assert v["measured"] == 0.1 and v["limit"] == 0.2 and v["unit"] == "mm"
    assert v["nets"] == ["GND"] and v["at_mm"] == [11.0, 10.0]


def test_compiled_rule_and_unknown_type_and_severity() -> None:
    report = {
        "violations": [
            {
                "type": "items_not_allowed",
                "severity": "error",
                "description": "Items not allowed (rule 'copperlint:KEEP-IN-ZONE')",
                "items": [{"description": "Footprint C1", "pos": {"x": 1, "y": 1}, "uuid": "x"}],
            },
            {"type": "brand_new_check", "severity": "error", "description": "Something", "items": []},
            {"type": "silk_overlap", "severity": "warning", "description": "s", "items": []},
            {
                "type": "clearance",
                "severity": "warning",
                "description": "c (clearance 1.0 mm; actual 0.5 mm)",
                "items": [],
            },
            {"type": "clearance", "severity": "exclusion", "description": "excluded", "items": []},
        ],
        "unconnected_items": [
            {
                "type": "unconnected_items",
                "severity": "error",
                "description": "Missing connection",
                "items": [],
            }
        ],
    }
    res = import_drc(report, [FootprintRef("C1", "fp:a", 1.0, 1.0)], {})
    by_rule = {v["rule"]: v for v in res.violations}
    assert "KEEP-IN-ZONE" in by_rule and by_rule["KEEP-IN-ZONE"]["refs"] == ["C1"]
    assert "DRC-brand_new_check" in by_rule and res.unmapped_types == {"brand_new_check": 1}
    assert by_rule["DRC-silk_overlap"]["tier"] == "SOFT"
    clr = by_rule["DRC-clearance"]
    assert clr["tier"] == "SOFT" and clr["priority"] == "P2"  # warning downgrades HARD
    assert res.dropped == {"exclusion": 1, "unconnected_items": 1}
    v = _violation_validator()
    for x in res.violations:
        v.validate(x)
    kept = import_drc(report, [], {}, ImportOptions(include_unconnected=True))
    assert "DRC-unconnected_items" in {x["rule"] for x in kept.violations}


def test_duplicate_references_pick_nearest_instance() -> None:
    fps = [FootprintRef("REF**", "fp:a", 0.0, 0.0), FootprintRef("REF**", "fp:b", 30.0, 0.0)]
    report = {
        "violations": [
            {
                "type": "courtyards_overlap",
                "severity": "error",
                "description": "Courtyards overlap",
                "items": [{"description": "Footprint REF**", "pos": {"x": 29.0, "y": 1.0}, "uuid": "z"}],
            }
        ]
    }
    res = import_drc(report, fps, {}, ImportOptions(drop_courtyards_overlap=False))
    assert res.violations[0]["ids"] == ["fp:b"]


def test_courtyards_overlap_dropped_by_default_and_kept_on_request() -> None:
    fps = [FootprintRef("R1", "fp:a", 0.0, 0.0)]
    report = {
        "violations": [
            {
                "type": "courtyards_overlap",
                "severity": "error",
                "description": "Courtyards overlap",
                "items": [{"description": "Footprint R1", "pos": {"x": 0.0, "y": 0.0}, "uuid": "z"}],
            }
        ]
    }
    default = import_drc(report, fps, {})
    assert default.violations == [] and default.dropped == {"courtyards_overlap": 1}
    kept = import_drc(report, fps, {}, ImportOptions(drop_courtyards_overlap=False))
    assert [v["rule"] for v in kept.violations] == ["DRC-courtyards_overlap"] and kept.dropped == {}
