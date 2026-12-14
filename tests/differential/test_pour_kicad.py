"""``copperlint pour`` / ``refill`` / ``wire --refill`` with the real ``kicad-cli``.

On a committed board: the zone is written and filled, stitching and fence vias are placed inside the fill,
the DRC of the copy (against the input refilled the same way) has no new clearance, short, hole or edge
finding on the new items, and a second run with ``--replace`` on the copy writes the same bytes."""

from __future__ import annotations

from pathlib import Path

import pytest

from copperlint.cli import main
from copperlint.io.kicad_file.kicad_cli import KicadCli, locate_kicad_cli
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pouring import PourOutcome, pour_board
from copperlint.solver.pour import stitch_uuid
from copperlint.wiring import wire_board

pytestmark = pytest.mark.kicad

ROOT = Path(__file__).resolve().parents[2]
BOARD = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"
COPPER_CHECKS = {"clearance", "shorting_items", "hole_clearance", "hole_to_hole", "copper_edge_clearance"}

Poured = tuple[Path, Path, PourOutcome, PourOutcome]

if locate_kicad_cli() is None:
    pytest.skip("kicad-cli not found", allow_module_level=True)


@pytest.fixture(scope="module")
def poured(tmp_path_factory: pytest.TempPathFactory) -> Poured:
    d = tmp_path_factory.mktemp("pour")
    src = d / "in.kicad_pcb"
    src.write_bytes(BOARD.read_bytes())
    first = pour_board(
        src, d / "a.kicad_pcb", nets=["GND"], layers="F.Cu", edge_fence=True, max_freq_mhz=2450.0
    )
    second = pour_board(
        first.out,
        d / "b.kicad_pcb",
        nets=["GND"],
        layers="F.Cu",
        edge_fence=True,
        max_freq_mhz=2450.0,
        replace=True,
    )
    return src, d, first, second


def test_zone_filled_and_vias_inside_it(poured: Poured) -> None:
    res = poured[2]
    b = res.result["body"]
    assert b["refill"]["state"] == "refilled" and b["refill"]["runs"] == 2
    read = parse_board(res.text)
    zone = next(z for z in read.routing.zones if z.name == "copperlint:pour:GND:F.Cu")
    assert zone.is_filled and zone.filled
    placed = b["stitching"]["placed"]
    assert placed["grid"] > 0 and placed["fence"] > 0 and len(b["vias"]) == placed["grid"] + placed["fence"]
    ox, oy = read.static.origin
    ours = [v for v in read.routing.vias if v.uuid in {x["uuid"] for x in b["vias"]}]
    assert len(ours) == len(b["vias"])
    assert all(v.uuid == stitch_uuid("GND", v.at[0] + ox, v.at[1] + oy) for v in ours)


def test_no_new_copper_finding_on_the_new_items(poured: Poured) -> None:
    drc = poured[2].result["body"]["drc"]
    assert not COPPER_CHECKS & set(drc["worse_types"]), drc
    assert not [f for f in drc["findings_on_new_tracks"] if f["type"] in COPPER_CHECKS], drc


def test_a_replace_run_writes_the_same_bytes(poured: Poured) -> None:
    _src, d, first, second = poured
    assert (d / "a.kicad_pcb").read_bytes() == (d / "b.kicad_pcb").read_bytes()
    b1, b2 = first.result["body"], second.result["body"]
    assert b2["replaced"] == {"zones": 1, "rule_areas": 0, "vias": len(b1["vias"])}
    assert b1["vias"] == b2["vias"] and b1["zones"] == b2["zones"]


def test_refill_returns_the_saved_text_with_the_input_line_endings(tmp_path: Path) -> None:
    text = BOARD.read_bytes().decode("utf-8")
    once = KicadCli().refill(text)
    assert "\r\n" not in once and once != text
    assert KicadCli().refill(once) == once  # refilling a refilled board changes nothing
    crlf = KicadCli().refill(text.replace("\n", "\r\n"))
    assert crlf == once.replace("\n", "\r\n")


def test_refill_command_writes_a_copy_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "in.kicad_pcb"
    src.write_bytes(BOARD.read_bytes())
    before = (src.read_bytes(), src.stat().st_mtime_ns)
    out = tmp_path / "out.kicad_pcb"
    assert main(["refill", str(src), "-o", str(out)]) == 0
    assert "refilled with kicad-cli" in capsys.readouterr().out
    assert (src.read_bytes(), src.stat().st_mtime_ns) == before
    assert all(z.is_filled for z in parse_board(out.read_text(encoding="utf-8")).routing.zones)
    assert main(["refill", str(src), "-o", str(out)]) == 2  # exists, no --overwrite-copy


def test_wire_refill_says_which_kicad_refilled(tmp_path: Path) -> None:
    src = tmp_path / "in.kicad_pcb"
    src.write_bytes(BOARD.read_bytes())
    res = wire_board(src, tmp_path / "out.kicad_pcb", refill=True)
    notes = res.result["body"]["notes"]
    assert any(n.startswith("refilled with kicad-cli") for n in notes)
    assert not any(n.startswith("zone fills are not refilled") for n in notes)
