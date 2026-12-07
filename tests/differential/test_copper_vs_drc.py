"""Nets the copper model calls unrouted agree with kicad-cli DRC ``unconnected_items``.

The committed boards are fully routed, so the check also removes tracks and vias (in a temporary copy of the
file text, never in the fixture) and compares again: the nets KiCad reports as having a missing connection
must be exactly the nets the copper model reports as not fully connected.
"""

from __future__ import annotations

import random
import re
import tempfile
from pathlib import Path

import pytest

from copperlint.copper import CopperModel
from copperlint.io.kicad_file.kicad_cli import KicadCli, locate_kicad_cli
from copperlint.io.kicad_file.reader import parse_board

pytestmark = pytest.mark.kicad

ROOT = Path(__file__).resolve().parents[2]
BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}

if locate_kicad_cli() is None:
    pytest.skip("kicad-cli not found", allow_module_level=True)

_BRACKET = re.compile(r"\[([^\]]*)\]")


def _remove_item(text: str, uuid: str) -> str:
    """Delete the ``(segment|arc|via ...)`` block that holds ``(uuid "<uuid>")``."""
    i = text.index(f'(uuid "{uuid}")')
    start = max(text.rfind(k, 0, i) for k in ("\n\t(segment", "\n\t(via", "\n\t(arc")) + 1
    depth = 0
    j = start
    while True:
        c = text[j]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                break
        j += 1
    return text[:start] + text[j + 1 :]


def _drc_nets(cli: KicadCli, text: str) -> set[str]:
    with tempfile.TemporaryDirectory(prefix="copperlint-copper-") as tmp:
        board = Path(tmp) / "board.kicad_pcb"
        board.write_text(text, encoding="utf-8")
        report = cli.run_drc(board).report
    nets: set[str] = set()
    for item in report.get("unconnected_items", []):
        for sub in item["items"]:
            nets.update(_BRACKET.findall(sub["description"]))
    return nets


def _model_nets(text: str) -> set[str]:
    r = parse_board(text)
    s = CopperModel(r.static, r.placement, r.routing).routing_summary()
    return set(s["partly_connected"]) | set(s["unrouted"])


@pytest.fixture(scope="module")
def cli() -> KicadCli:
    return KicadCli()


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_unconnected_nets_agree_with_drc(cli: KicadCli, name: str) -> None:
    path = ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb"
    text = path.read_text(encoding="utf-8")
    base = parse_board(text)
    # the committed board: both say everything is connected
    assert _drc_nets(cli, text) == set() == _model_nets(text)
    items = [t.uuid for t in base.routing.tracks if t.uuid] + [v.uuid for v in base.routing.vias if v.uuid]
    rnd = random.Random(7)
    changed_any = False
    for _ in range(2):
        broken = text
        for uuid in rnd.sample(items, 6):
            broken = _remove_item(broken, uuid)
        expect = _drc_nets(cli, broken)
        got = _model_nets(broken)
        changed_any = changed_any or bool(expect)
        assert got == expect
    assert changed_any
