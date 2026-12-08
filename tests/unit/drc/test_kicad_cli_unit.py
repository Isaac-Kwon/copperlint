"""kicad-cli wrapper parts that need no KiCad."""

import json
from pathlib import Path

import pytest

from copperlint.io.kicad_file import kicad_cli as kc


def test_locate_prefers_env_var(tmp_path: Path) -> None:
    exe = tmp_path / "kicad-cli.exe"
    exe.write_text("")
    assert kc.locate_kicad_cli({kc.ENV_VAR: str(exe), "PATH": ""}) == exe
    assert kc.locate_kicad_cli({kc.ENV_VAR: str(tmp_path / "nope"), "PATH": ""}) is None


def test_locate_uses_path(tmp_path: Path) -> None:
    exe = tmp_path / ("kicad-cli.exe" if kc.os.name == "nt" else "kicad-cli")
    exe.write_text("")
    exe.chmod(0o755)
    assert kc.locate_kicad_cli({"PATH": str(tmp_path)}) == exe


def test_missing_exe_raises(tmp_path: Path) -> None:
    with pytest.raises(kc.KicadCliError):
        kc.KicadCli(tmp_path / "missing")


def test_minimal_project_pins_all_checks() -> None:
    doc = json.loads(kc.minimal_project_json())
    sev = doc["board"]["design_settings"]["rule_severities"]
    assert set(sev) == set(kc.DRC_CHECK_KEYS) and set(sev.values()) == {"error"}
    assert len(kc.DRC_CHECK_KEYS) == len(set(kc.DRC_CHECK_KEYS))


def test_parse_pos_csv_and_version() -> None:
    text = 'Ref,Val,Package,PosX,PosY,Rot,Side\n"C1","100µF","CP_Axial",110.49,-78.867,180.0,top\n'
    (row,) = kc.parse_pos_csv(text)
    assert (row.ref, row.x_mm, row.y_mm, row.side) == ("C1", 110.49, -78.867, "top")
    assert kc.parse_version("10.0.4\n") == (10, 0, 4) and kc.parse_version("x") is None
    with pytest.raises(kc.KicadCliError):
        kc.parse_pos_csv("Ref,Val\nC1,2\n")


def test_minimal_project_keeps_the_given_net_classes_and_drops_exclusions() -> None:
    base = {
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.3}]},
        "board": {"design_settings": {"drc_exclusions": ["x"], "rules": {"min_clearance": 0.1}}},
    }
    doc = json.loads(kc.minimal_project_json(base))
    assert doc["net_settings"] == base["net_settings"]
    ds = doc["board"]["design_settings"]
    assert ds["rules"] == {"min_clearance": 0.1} and "drc_exclusions" not in ds
    assert set(ds["rule_severities"].values()) == {"error"}
    assert "drc_exclusions" in base["board"]["design_settings"]  # the input is not modified
