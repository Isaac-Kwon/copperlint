from __future__ import annotations

from pathlib import Path

import pytest
from oracle_support import MM, sx, two_part_board
from place_boards import synth

from copperlint.io.kicad_file.reader import load_board
from copperlint.io.kicad_file.sexpr import find, lists
from copperlint.oracle.dsn import build_dsn, um, write_dsn
from copperlint.oracle.netclasses import NetClassRules, parse_net_classes
from copperlint.pipeline import PipelineError

ROOT = Path(__file__).resolve().parents[3]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))


def test_um_is_exact_decimal() -> None:
    assert um(0) == "0"
    assert um(1) == "0.001"
    assert um(12_345) == "12.345"
    assert um(-2_000) == "-2"
    assert um(1_500) == "1.5"
    assert um(200_000) == "200"


def test_parseable_and_counts_match_model() -> None:
    static, p = two_part_board()
    doc = build_dsn(static, p)
    root = sx(doc.text)
    assert root[0] == "pcb"
    placement = find(root, "placement")
    assert placement is not None
    assert len(list(lists(placement, "component"))) == len(static.footprints) == doc.stats.components
    library = find(root, "library")
    assert library is not None
    images = list(lists(library, "image"))
    assert sum(len(list(lists(i, "pin"))) for i in images) == sum(len(f.pads) for f in static.footprints)
    network = find(root, "network")
    assert network is not None
    nets = list(lists(network, "net"))
    # N1 has two pins; GND has one pad only, so it is not a routed net
    assert [n[1] for n in nets] == ["N1"]
    assert doc.stats.nets == 1 and doc.stats.net_pins == 2
    structure = find(root, "structure")
    assert structure is not None
    assert [layer[1] for layer in lists(structure, "layer")] == ["F.Cu", "B.Cu"]
    assert find(root, "resolution") == ["resolution", "um", "1000"]


def test_units_and_y_axis() -> None:
    static, p = two_part_board()
    doc = build_dsn(static, p)
    # R1 pad 1 sits at (5 mm - 0.5 mm, 10 mm) = (4500 um, 10000 um); DSN y is up
    assert "(pin PS1 1 4500 -10000)" in doc.text
    assert "(rect F.Cu -300 -400 300 400)" in doc.text
    first = doc.pins[0]
    assert first.at == (5 * MM - 500_000, 10 * MM)


def test_bottom_part_goes_to_back_copper() -> None:
    static, p = two_part_board(side1=1)
    doc = build_dsn(static, p)
    r2 = [pin for pin in doc.pins if pin.comp == "R2"]
    assert all(pin.layers == ("B.Cu",) for pin in r2)
    assert "(rect B.Cu" in doc.text


def test_deterministic_bytes() -> None:
    static, p, _, _ = synth(30, 5)
    a, b = build_dsn(static, p), build_dsn(static, p)
    assert a.text.encode() == b.text.encode()
    assert build_dsn(*synth(30, 5)[:2]).text == a.text


def test_plane_nets_are_left_out() -> None:
    static, p, _, _ = synth(30, 5)
    full = build_dsn(static, p)
    cut = build_dsn(static, p, plane_nets={"GND", "+3V3"})
    names = {n for n, _ in full.nets}
    assert {"GND", "+3V3"} <= names
    assert {n for n, _ in cut.nets} == names - {"GND", "+3V3"}
    assert cut.stats.pins == full.stats.pins  # pads stay as obstacles


def test_net_class_rules_reach_the_network() -> None:
    static, p = two_part_board(net_class="Power")
    classes = {
        "Default": NetClassRules(),
        "Power": NetClassRules(
            track_width=500_000, clearance=300_000, via_diameter=900_000, via_drill=400_000
        ),
    }
    doc = build_dsn(static, p, net_classes=classes)
    assert "(rule (width 500) (clearance 300))" in doc.text
    assert '"Via_900_400_um"' in doc.text
    assert doc.stats.via_padstacks == 2 and doc.stats.classes == 1


def test_odd_names_stay_parseable() -> None:
    static, p = two_part_board()
    assert sx(build_dsn(static, p, name='we"ird name').text)[0] == "pcb"


def test_outline_hole_becomes_keepout() -> None:
    import numpy as np

    from copperlint.core.model import Outline, Placement, Polygon

    static, p = two_part_board()
    hole = Polygon(np.array([[20 * MM, 5 * MM], [25 * MM, 5 * MM], [25 * MM, 8 * MM]], dtype=np.int64))
    p2 = Placement(p.x, p.y, p.rot, p.side, p.locked, Outline(p.outline.outer, (hole,)))
    doc = build_dsn(static, p2)
    assert doc.stats.keepouts == 2  # one per copper layer
    assert '(keepout "hole1" (polygon F.Cu 0 20000 -5000' in doc.text


def test_net_class_file_parsing() -> None:
    classes = parse_net_classes(
        {
            "net_settings": {
                "classes": [
                    {
                        "name": "Default",
                        "track_width": 0.25,
                        "clearance": 0.15,
                        "via_diameter": 0.8,
                        "via_drill": 0.4,
                    }
                ]
            }
        }
    )
    assert classes["Default"] == NetClassRules(250_000, 150_000, 800_000, 400_000)
    assert parse_net_classes({})["Default"] == NetClassRules()


@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_committed_boards_counts(board: Path) -> None:
    read = load_board(board)
    doc = build_dsn(read.static, read.placement)
    root = sx(doc.text)
    placement = find(root, "placement")
    assert placement is not None
    n_pads = sum(len(f.pads) for f in read.static.footprints)
    library = find(root, "library")
    assert library is not None
    pins = sum(len(list(lists(i, "pin"))) for i in lists(library, "image"))
    assert pins == doc.stats.pins <= n_pads
    assert doc.stats.nets == len(list(lists(find(root, "network") or [], "net")))
    assert doc.stats.layers == len(read.static.stackup.copper_layers)
    assert build_dsn(read.static, read.placement).text == doc.text


def test_write_guard(tmp_path: Path) -> None:
    static, p = two_part_board()
    doc = build_dsn(static, p)
    board = tmp_path / "b.kicad_pcb"
    board.write_text("x")
    out = write_dsn(board, tmp_path / "b.dsn", doc)
    assert out.read_bytes() == doc.text.encode()
    with pytest.raises(PipelineError):
        write_dsn(board, out, doc)  # exists
    write_dsn(board, out, doc, overwrite_copy=True)
    with pytest.raises(ValueError):
        write_dsn(board, tmp_path / "b.kicad_pcb2", doc)
    root = ROOT / "private" / "x.dsn"
    with pytest.raises(PipelineError):
        write_dsn(board, root, doc, overwrite_copy=True)
