"""The 4-layer bench conversion and the code-built 4-layer test board."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from four_layer_support import COPPER, four_layer_board  # noqa: E402

from bench.route.four_layer import FourLayerError, build_synthetic, to_four_layer  # noqa: E402
from copperlint.io.kicad_file.reader import load_board  # noqa: E402

N0183 = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"

STACKED = """(kicad_pcb
	(version 20241229)
\t(layers
\t\t(0 "F.Cu" signal)
\t\t(2 "B.Cu" signal)
\t\t(5 "F.SilkS" user)
\t)
\t(setup
\t\t(stackup
\t\t\t(layer "F.Cu" (type "copper") (thickness 0.035))
\t\t\t(layer "dielectric 1" (type "core") (thickness 1.51) (material "FR4") (epsilon_r 4.5))
\t\t\t(layer "B.Cu" (type "copper") (thickness 0.035))
\t\t)
\t)
)
"""


def test_code_built_board_has_four_copper_layers() -> None:
    static, _, _ = four_layer_board()
    assert static.stackup.copper_layers == COPPER
    assert {p.net for fp in static.footprints for p in fp.pads} >= {"GND", "+3V3"}


def test_layers_and_stackup_rows_are_added(tmp_path: Path) -> None:
    out = to_four_layer(STACKED)
    assert '(4 "In1.Cu" signal)' in out and '(6 "In2.Cu" signal)' in out
    board = tmp_path / "b.kicad_pcb"
    board.write_text(out, encoding="utf-8")
    assert load_board(board).static.stackup.copper_layers == COPPER
    assert to_four_layer(out) == out


def test_board_without_copper_layers_is_refused() -> None:
    with pytest.raises(FourLayerError):
        to_four_layer("(kicad_pcb (layers))")


def test_public_fixture_converts_to_four_layers(tmp_path: Path) -> None:
    out = tmp_path / "n0183to2k-4l.kicad_pcb"
    out.write_text(to_four_layer(N0183.read_text(encoding="utf-8")), encoding="utf-8")
    two, four = load_board(N0183), load_board(out)
    assert two.static.stackup.copper_layers == ("F.Cu", "B.Cu")
    assert four.static.stackup.copper_layers == COPPER
    assert len(four.static.footprints) == len(two.static.footprints)
    assert four.routing == two.routing


def test_synthetic_outputs_stay_in_the_given_folders(tmp_path: Path) -> None:
    src = tmp_path / "corpus" / "synthetic" / "t3-mcu-usb"
    src.mkdir(parents=True)
    (src / "t3-mcu-usb.kicad_pcb").write_text(STACKED, encoding="utf-8")
    (src / "t3-mcu-usb.kicad_pro").write_text("{}", encoding="utf-8")
    (src / "plan.yaml").write_text("schema: x\n", encoding="utf-8")
    placed = tmp_path / "res" / "br1" / "r2" / "t3-mcu-usb"
    placed.mkdir(parents=True)
    (placed / "plan.kicad_pcb").write_text(STACKED, encoding="utf-8")
    (placed / "plan.routed.kicad_pcb").write_text(STACKED, encoding="utf-8")
    made = build_synthetic(tmp_path / "corpus", tmp_path / "res")
    names = sorted(p.relative_to(tmp_path).as_posix() for p in made)
    assert names == [
        "corpus/synthetic/t3-4l/t3-4l.kicad_pcb",
        "res/synthetic4/t3-4l/plan.kicad_pcb",
    ]
    assert (tmp_path / "corpus" / "synthetic" / "t3-4l" / "plan.yaml").is_file()
    assert (tmp_path / "corpus" / "synthetic" / "t3-4l" / "t3-4l.kicad_pro").is_file()
