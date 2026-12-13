"""kicad-cli loads the synthetic multi-channel board (needs kicad-cli)."""

from __future__ import annotations

import csv
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from pattern_board_builder import parts, write_board

pytestmark = pytest.mark.kicad

_DEFAULT_WINDOWS_CLI = Path("C:/Program Files/KiCad/10.0/bin/kicad-cli.exe")


def _kicad_cli() -> str | None:
    env = os.environ.get("KICAD_CLI")
    if env:
        return env
    found = shutil.which("kicad-cli")
    if found:
        return found
    return str(_DEFAULT_WINDOWS_CLI) if _DEFAULT_WINDOWS_CLI.exists() else None


@pytest.mark.parametrize("sheets", [True, False], ids=["sheets", "flat"])
def test_kicad_cli_loads_the_pattern_board(sheets: bool, tmp_path: Path) -> None:
    cli = _kicad_cli()
    if cli is None:
        pytest.skip("kicad-cli not found")
    board = write_board(tmp_path / "pattern.kicad_pcb", sheets=sheets)
    out = tmp_path / "pos.csv"
    proc = subprocess.run(
        [cli, "pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both"]
        + ["-o", str(out), str(board)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rows = list(csv.DictReader(out.read_text(encoding="utf-8").splitlines()))
    ours = {p.ref: (p.x, -p.y) for p in parts(sheets=sheets)}
    theirs = {r["Ref"]: (float(r["PosX"]), float(r["PosY"])) for r in rows}
    assert theirs.keys() == ours.keys()
    for ref, (x, y) in ours.items():
        assert theirs[ref] == pytest.approx((x, y), abs=1e-4), ref
