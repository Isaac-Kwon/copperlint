# ruff: noqa: E501
"""Optional realistic background: a kicad-cli SVG export, aligned to the renderer's frame.

kicad-cli plots in KiCad file coordinates with 1 unit = 1 mm and y down, which is the renderer's frame
shifted by ``BoardStatic.origin``; ``render_svg`` applies that shift. The export is made from a temporary
copy by ``KicadCli`` and the drawing sheet is left out, so the board file is never touched.
"""

from __future__ import annotations

import re
from pathlib import Path

from copperlint.io.kicad_file.kicad_cli import KicadCli, KicadCliError

_OPEN = re.compile(r"<svg\b[^>]*>", re.S)
_DROP = re.compile(r"<(title|desc)\b.*?</\1>", re.S)
_VIEWBOX = re.compile(r'viewBox="\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*"')
_WIDTH = re.compile(r'\bwidth="([\d.]+)mm"')


def prepare_underlay(svg_text: str) -> str:
    """Inner content of a kicad-cli SVG. Raises ``KicadCliError`` if its units are not 1 unit = 1 mm."""
    m = _OPEN.search(svg_text)
    end = svg_text.rfind("</svg>")
    if m is None or end < 0:
        raise KicadCliError("kicad-cli SVG has no <svg> element")
    head = m.group(0)
    vb, wd = _VIEWBOX.search(head), _WIDTH.search(head)
    if vb is None or wd is None or abs(float(vb.group(3)) - float(wd.group(1))) > 0.01:
        raise KicadCliError("kicad-cli SVG is not in millimetre units; cannot align the underlay")
    if abs(float(vb.group(1))) > 1e-6 or abs(float(vb.group(2))) > 1e-6:
        raise KicadCliError("kicad-cli SVG viewBox does not start at the origin")
    return _DROP.sub("", svg_text[m.end() : end]).strip()


def export_underlay(board: Path, side: str = "both", cli: KicadCli | None = None) -> str:
    """Run ``kicad-cli`` on a temporary copy and return the prepared underlay."""
    import tempfile

    layers = {"top": ("F.Cu", "F.SilkS", "Edge.Cuts"), "bottom": ("B.Cu", "B.SilkS", "Edge.Cuts")}.get(
        side, ("F.Cu", "B.Cu", "F.SilkS", "Edge.Cuts")
    )
    runner = cli or KicadCli()
    with tempfile.TemporaryDirectory(prefix="copperlint-underlay-") as tmp:
        out = runner.export_svg(
            board, Path(tmp) / "underlay.svg", layers, extra_args=("--exclude-drawing-sheet",)
        )
        return prepare_underlay(out.read_text(encoding="utf-8"))
