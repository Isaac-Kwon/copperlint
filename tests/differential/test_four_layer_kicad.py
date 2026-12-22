"""The converted public fixture is accepted by the real kicad-cli (upgrade, then DRC)."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.route.four_layer import to_four_layer  # noqa: E402
from copperlint.io.kicad_file.kicad_cli import KicadCli, locate_kicad_cli  # noqa: E402
from copperlint.io.kicad_file.reader import load_board  # noqa: E402

pytestmark = pytest.mark.kicad

if locate_kicad_cli() is None:
    pytest.skip("kicad-cli not found", allow_module_level=True)

N0183 = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


def test_converted_fixture_upgrades_and_runs_drc(tmp_path: Path) -> None:
    board = tmp_path / "n0183to2k-4l.kicad_pcb"
    board.write_text(to_four_layer(N0183.read_text(encoding="utf-8")), encoding="utf-8")
    cli = KicadCli()
    (tmp_path / "up").mkdir()
    upgraded = cli.upgrade_copy(board, tmp_path / "up")
    assert load_board(upgraded).static.stackup.copper_layers == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    assert "violations" in cli.run_drc(upgraded).report
