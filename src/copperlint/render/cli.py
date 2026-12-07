# ruff: noqa: E501
"""``copperlint render``: board snapshot with violations marked."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from copperlint.core.units import mm_to_nm


def add_parser(sub: Any) -> None:
    """Register the ``render`` subcommand on an argparse subparsers object."""
    p = sub.add_parser("render", help="render a board (and optionally a lint report) as SVG")
    p.add_argument("board", type=Path, help=".kicad_pcb file (read only)")
    p.add_argument("--report", type=Path, help="lint report JSON whose violations are drawn")
    p.add_argument("--focus", metavar="VIOLATION_ID", help="crop to one violation and draw only it")
    p.add_argument("--side", choices=("top", "bottom", "both"), default="both")
    p.add_argument("-o", "--output", type=Path, help="output file, .svg or .png (default: <board>.svg)")
    p.add_argument(
        "--highlight", metavar="REF", action="append", default=[], help="ring a reference (repeatable)"
    )
    p.add_argument("--crop", metavar="X0,Y0,X1,Y1", help="box in mm, board-local frame")
    p.add_argument("--margin", type=float, default=2.0, metavar="MM")
    p.add_argument("--width", type=int, default=1200, metavar="PX")
    p.add_argument("--no-tracks", action="store_true")
    p.add_argument("--no-labels", action="store_true")
    p.add_argument("--kicad", action="store_true", help="add a kicad-cli export as background layer")


def run(ns: argparse.Namespace) -> int:
    from copperlint.io.kicad_file.reader import load_board
    from copperlint.render.report import load_marks
    from copperlint.render.svg import RenderOptions, render_svg

    res = load_board(ns.board)
    marks = load_marks(ns.report) if ns.report else []
    crop = None
    if ns.crop:
        x0, y0, x1, y1 = (mm_to_nm(v) for v in ns.crop.split(","))
        crop = (x0, y0, x1, y1)
    opts = RenderOptions(
        side=ns.side,
        highlight=tuple(ns.highlight),
        crop=crop,
        margin_nm=mm_to_nm(ns.margin),
        width_px=ns.width,
        tracks=not ns.no_tracks,
        labels=not ns.no_labels,
        focus=ns.focus,
    )
    underlay = None
    if ns.kicad:
        from copperlint.render.underlay import export_underlay

        underlay = export_underlay(ns.board, ns.side)
    try:
        svg = render_svg(res.static, res.placement, res.routing, marks, opts, underlay)
    except ValueError as exc:
        print(f"copperlint render: {exc}", file=sys.stderr)
        return 2
    out = ns.output or ns.board.with_suffix(".svg")
    if out.suffix.lower() == ".png":
        from copperlint.render.png import svg_to_png

        if not svg_to_png(svg, out):
            print(
                "copperlint render: no Edge/Chrome found for PNG output; write .svg instead", file=sys.stderr
            )
            return 3
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(svg, encoding="utf-8", newline="\n")
    print(out)
    return 0
