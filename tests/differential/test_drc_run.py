"""Runs the real kicad-cli on the committed boards and imports the result."""

import hashlib
import json
from pathlib import Path

import pytest
from board_scan import scan_board
from jsonschema import Draft202012Validator

from copperlint.io.kicad_file.drc_import import ImportOptions, import_drc
from copperlint.io.kicad_file.kicad_cli import KicadCli, locate_kicad_cli, parse_version
from copperlint.io.kicad_file.reader import load_board
from copperlint.pipeline import run_drc
from copperlint.rules.allowance import allowance_specs, resolve_allowances
from copperlint.rules.registry import load_catalog

pytestmark = pytest.mark.kicad

ROOT = Path(__file__).resolve().parents[2]
BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}

if locate_kicad_cli() is None:
    pytest.skip("kicad-cli not found", allow_module_level=True)


def _board(name: str) -> Path:
    return ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def cli() -> KicadCli:
    return KicadCli()


def test_version(cli: KicadCli) -> None:
    v = parse_version(cli.version())
    assert v is not None and v[0] >= 9


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_drc_run_import_and_original_untouched(cli: KicadCli, name: str) -> None:
    board = _board(name)
    before = _sha(board)
    siblings = sorted(p.name for p in board.parent.iterdir())
    run = cli.run_drc(board)
    assert run.report["$schema"].endswith("drc.v1.json")
    assert "exclusion" in run.report["included_severities"]
    assert run.report["ignored_checks"] is not None
    # project pinned by copperlint: courtyard check must be active
    assert "missing_courtyard" not in {c["key"] for c in run.report["ignored_checks"]}
    assert _sha(board) == before
    assert sorted(p.name for p in board.parent.iterdir()) == siblings

    fps, pads = scan_board(board)
    res = import_drc(run.report, fps, pads, ImportOptions())
    assert res.violations
    schema = json.loads((ROOT / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(
        {"$schema": schema["$schema"], "$ref": "#/$defs/violation", "$defs": schema["$defs"]}
    )
    for v in res.violations:
        validator.validate(v)
    total = sum(res.mapping.values())
    assert total and res.mapping["none"] / total < 0.05


def test_pos_export_matches_board_footprints(cli: KicadCli) -> None:
    board = _board("n0183to2k")
    rows = cli.export_pos(board)
    fps, _ = scan_board(board)
    by_ref = {f.ref: f for f in fps}
    assert rows
    for r in rows:
        f = by_ref[r.ref]
        assert abs(r.x_mm - f.x_mm) < 1e-4 and abs(-r.y_mm - f.y_mm) < 1e-4


def test_upgrade_copy_and_svg(cli: KicadCli, tmp_path: Path) -> None:
    board = _board("i2c-moisture-sensor")
    before = _sha(board)
    (tmp_path / "up").mkdir()
    up = cli.upgrade_copy(board, tmp_path / "up")
    assert up.is_file() and up != board
    svg = cli.export_svg(board, tmp_path / "o" / "b.svg")
    assert svg.read_text(encoding="utf-8").lstrip().startswith(("<?xml", "<svg"))
    assert _sha(board) == before


def _keepout_board(tmp: Path, name: str) -> Path:
    """A copy of n0183to2k with a footprint-forbidding rule area over the whole board (unnamed if no name)."""
    text = _board("n0183to2k").read_text(encoding="utf-8")
    label = f'(name "{name}") ' if name else ""
    zone = (
        '\t(zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (uuid "00000000-0000-0000-0000-00000000k001") '
        f"{label}(hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.25)"
        " (keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour allowed)"
        " (footprints not_allowed))"
        " (fill (thermal_gap 0.5) (thermal_bridge_width 0.5))"
        " (polygon (pts (xy 90 70) (xy 210 70) (xy 210 170) (xy 90 170))))\n"
    )
    i = text.rstrip().rfind(")")
    out = tmp / ("named.kicad_pcb" if name else "unnamed.kicad_pcb")
    out.write_text(text[:i] + zone + text[i:], encoding="utf-8")
    return out


@pytest.mark.parametrize(("name", "allowed"), [("kz1", True), ("", False)])
def test_a_named_rule_area_matches_a_within_allowance(
    cli: KicadCli, tmp_path: Path, name: str, allowed: bool
) -> None:
    """KiCad writes ``keepout area 'kz1'`` for a named rule area and bare ``keepout area`` for an unnamed one,
    so an allowance ``within: kz1`` frees only the named case; the unnamed one stays HARD."""
    board = _keepout_board(tmp_path, name)
    loaded = load_board(board)
    static = loaded.static
    violations, _, _ = run_drc(board, static, loaded.placement, drop_overlap=True)
    rows = [v for v in violations if v["rule"] == "DRC-items_not_allowed" and v["refs"] == ["C1"]]
    assert len(rows) == 1 and rows[0]["tier"] == "HARD"
    assert ("keepout area 'kz1')" in rows[0]["hint"]) is allowed

    specs = allowance_specs(load_catalog())
    entry = {
        "id": "A1",
        "rule": "HARD-KEEPOUT",
        "param": "allow",
        "value": True,
        "on": {"part": "C1"},
        "allowance": {"basis": "datasheet", "within": "kz1"},
        "note": "the part is meant to sit in this area",
        "citations": [{"ref_text": "package note", "quote": "intended"}],
        "provenance": {"by": "human", "approved_by": "Jane Doe"},
        "status": "approved",
    }
    allowances = resolve_allowances(static, {"limits": [entry]}, specs)
    assert not allowances.issues
    kept, passed = allowances.split_drc(rows)
    assert (len(kept), len(passed)) == ((0, 1) if allowed else (1, 0))
