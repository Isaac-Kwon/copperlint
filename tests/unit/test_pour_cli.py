"""``copperlint pour`` / ``refill`` / ``wire --refill`` without KiCad: separate copy only, result file valid,
input untouched, refusal of an earlier run's zones without ``--replace``, a rerun with ``--replace`` gives the
same copy, and a missing kicad-cli is said plainly."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from wire_support import strip_copper

from copperlint.cli import main
from copperlint.io.kicad_file.kicad_cli import ENV_VAR
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import remove_items
from copperlint.pipeline import PipelineError
from copperlint.pouring import pour_board
from copperlint.solver.pour import POUR_PREFIX, SPLIT_PREFIX
from copperlint.wiring import wire_board

ROOT = Path(__file__).resolve().parents[2]
BOARD = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"
SCHEMA = json.loads((ROOT / "schemas" / "pour.schema.json").read_text(encoding="utf-8"))


def _valid(doc: dict[str, Any]) -> None:
    Draft202012Validator.check_schema(SCHEMA)
    errors = sorted(Draft202012Validator(SCHEMA, format_checker=FormatChecker()).iter_errors(doc), key=str)
    assert not errors, "\n".join(f"{list(e.absolute_path)}: {e.message}" for e in errors)


@pytest.fixture
def src(tmp_path: Path) -> Path:
    p = tmp_path / "in.kicad_pcb"
    p.write_bytes(BOARD.read_bytes())
    return p


@pytest.fixture
def no_kicad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "missing" / "kicad-cli.exe"))


def test_no_refill_writes_only_the_zones_and_a_valid_result(src: Path, tmp_path: Path) -> None:
    before = (src.read_bytes(), src.stat().st_mtime_ns)
    out = tmp_path / "out.kicad_pcb"
    res = pour_board(src, out, nets=["GND"], refill=False)
    assert (src.read_bytes(), src.stat().st_mtime_ns) == before
    text = out.read_bytes().decode("utf-8")
    assert text == res.text
    back, counts = remove_items(text, zone_prefix=POUR_PREFIX, area_prefix=SPLIT_PREFIX, via_uuids=[])
    assert back == before[0].decode("utf-8") and counts == {"zones": 1, "rule_areas": 0, "vias": 0}
    doc = res.result
    _valid(doc)
    b = doc["body"]
    assert [z["name"] for z in b["zones"]] == ["copperlint:pour:GND:F.Cu"]  # B.Cu holds the person's GND zone
    assert any("B.Cu already has a priority-0 zone of GND" in n for n in b["notes"])
    assert b["refill"] == {"state": "not_refilled", "runs": 0, "reason": "--no-refill"}
    assert b["stitching"]["state"] == "skipped" and b["vias"] == []
    assert "drc" not in b
    assert set(b["lint"]["after"]["rules"]) | set(b["lint"]["not_registered"]) == {
        "ISLAND", "PLANE-FRAG", "STITCH", "EMC-EDGE-STITCH", "GND-POLICY", "RET-PATH"
    }  # fmt: skip
    assert res.result_path == out.with_name("out.kicad_pcb.pour.json")
    assert json.loads(res.result_path.read_text(encoding="utf-8")) == doc
    zone = next(z for z in parse_board(text).routing.zones if z.name == "copperlint:pour:GND:F.Cu")
    assert not zone.is_filled and not zone.filled


def test_an_earlier_run_is_refused_without_replace_and_replaced_the_same(src: Path, tmp_path: Path) -> None:
    a = tmp_path / "a.kicad_pcb"
    first = pour_board(src, a, nets=["GND"], refill=False)
    with pytest.raises(PipelineError, match="--replace"):
        pour_board(a, tmp_path / "b.kicad_pcb", nets=["GND"], refill=False)
    second = pour_board(a, tmp_path / "b.kicad_pcb", nets=["GND"], refill=False, replace=True)
    assert second.text == first.text
    assert second.result["body"]["replaced"] == {"zones": 1, "rule_areas": 0, "vias": 0}
    assert second.result["body"]["zones"] == first.result["body"]["zones"]


def test_the_input_and_existing_copies_are_refused(src: Path, tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="input board"):
        pour_board(src, src, nets=["GND"], refill=False)
    out = tmp_path / "out.kicad_pcb"
    out.write_text("x", encoding="utf-8")
    with pytest.raises(PipelineError, match="overwrite-copy"):
        pour_board(src, out, nets=["GND"], refill=False)
    with pytest.raises(PipelineError, match="not on the board"):
        pour_board(src, tmp_path / "o2.kicad_pcb", nets=["NOPE"], refill=False)
    with pytest.raises(PipelineError, match="unknown copper layer"):
        pour_board(src, tmp_path / "o2.kicad_pcb", nets=["GND"], layers="In1.Cu", refill=False)
    with pytest.raises(PipelineError, match="max-freq-mhz"):
        pour_board(src, tmp_path / "o2.kicad_pcb", nets=["GND"], edge_fence=True, refill=False)


@pytest.mark.usefixtures("no_kicad")
def test_without_kicad_cli_the_zones_stay_unfilled_and_stitching_is_skipped(
    src: Path, tmp_path: Path
) -> None:
    res = pour_board(src, tmp_path / "out.kicad_pcb", nets=["GND"])
    b = res.result["body"]
    _valid(res.result)
    assert b["refill"]["state"] == "not_refilled" and "kicad-cli not found" in b["refill"]["reason"]
    assert b["stitching"] == {
        "state": "skipped",
        "reason": "zones are not filled",
        "pitch_mm": 10.0,
        "via": {"size_mm": 0.6, "drill_mm": 0.3, "source": "default"},
    }


@pytest.mark.usefixtures("no_kicad")
def test_refill_without_kicad_cli_is_a_clear_error(
    src: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out.kicad_pcb"
    assert main(["refill", str(src), "-o", str(out)]) == 2
    assert "kicad-cli not found" in capsys.readouterr().err
    assert not out.exists()
    assert main(["refill", str(src), "-o", str(src)]) == 2


@pytest.mark.usefixtures("no_kicad")
def test_wire_refill_without_kicad_cli_keeps_the_old_note(tmp_path: Path) -> None:
    board = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"
    src = tmp_path / "in.kicad_pcb"
    src.write_bytes(strip_copper(board.read_bytes().decode("utf-8")).encode("utf-8"))
    res = wire_board(src, tmp_path / "out.kicad_pcb", refill=True)
    notes = res.result["body"]["notes"]
    assert any(n.startswith("zone fills are not refilled") for n in notes)
    assert any(n.startswith("kicad-cli not found") for n in notes)


def test_pour_command_line(src: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out.kicad_pcb"
    code = main(["pour", str(src), "-o", str(out), "--net", "GND", "--layers", "F.Cu", "--no-refill"])
    printed = capsys.readouterr().out
    assert code == 0 and "1 zone(s)" in printed and "refill: not_refilled" in printed
    assert out.is_file() and out.with_name(out.name + ".pour.json").is_file()
    assert main(["pour", str(src), "-o", str(tmp_path / "x.kicad_pcb"), "--net", "GND", "--edge-fence"]) == 2
    assert main(["pour", str(src), "-o", str(tmp_path / "y.kicad_pcb"), "--net", "GND", "--policy", "x"]) == 2
