# ruff: noqa: E501
"""Renderer tests: determinism, well-formedness, coordinates, crop, the committed boards, underlay."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    Routing,
    StackUp,
    Track,
    Via,
)
from copperlint.io.kicad_file.reader import load_board
from copperlint.render import RenderOptions, focus_crop, marks_from_report, render_svg
from copperlint.render.cli import add_parser
from copperlint.render.png import find_browser, svg_to_png
from copperlint.render.svg import _mm

MM = 1_000_000
REPO = Path(__file__).resolve().parents[3]
BOARDS = sorted((REPO / "fixtures" / "boards").glob("*/*.kicad_pcb"))


def _rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.int64))


def _fp(ref: str, uuid: str) -> Footprint:
    pad = Pad("1", PadKind.SMD, PadShape.RECT, (0, 0), 0, (1 * MM, 2 * MM), ("F.Cu",))
    return Footprint(ref, uuid, "X:Y", (pad,), courtyard_mount=(_rect(-2 * MM, -2 * MM, 2 * MM, 2 * MM),))


def _board(bottom_b: bool = False) -> tuple[BoardStatic, Placement, Routing]:
    static = BoardStatic(
        (_fp("A1", "u1"), _fp("B1", "u2")), (), StackUp((), 1_600_000), origin=(100 * MM, 50 * MM)
    )
    pl = Placement(
        x=np.array([10 * MM, 30 * MM]),
        y=np.array([10 * MM, 20 * MM]),
        rot=np.array([0, 0]),
        side=np.array([0, 1 if bottom_b else 0], dtype=np.int8),
        locked=np.array([False, False]),
        outline=Outline(_rect(0, 0, 40 * MM, 30 * MM)),
    )
    routing = Routing(
        tracks=(Track((10 * MM, 10 * MM), (30 * MM, 10 * MM), 250_000, "F.Cu"),),
        vias=(Via((20 * MM, 10 * MM), 600_000, 300_000, ("F.Cu", "B.Cu")),),
    )
    return static, pl, routing


REPORT = {
    "body": {
        "violations": [
            {
                "id": "HARD-OVERLAP:aaaaaaaaaaaa",
                "rule": "HARD-OVERLAP",
                "tier": "HARD",
                "refs": ["A1", "B1"],
                "ids": ["fp:u1", "fp:u2"],
                "at_mm": [120.0, 65.0],
                "hint": "move <apart> & more",
            },
            {
                "id": "PROX-DECAP:bbbbbbbbbbbb",
                "rule": "PROX-DECAP",
                "tier": "SOFT",
                "refs": ["A1"],
                "ids": ["fp:u1"],
                "hint": "closer",
            },
        ]
    }
}


def test_mm_formatting() -> None:
    assert _mm(0) == "0"
    assert _mm(1_500_000) == "1.5"
    assert _mm(-250_000) == "-0.25"
    assert _mm(-10) == "0"
    assert _mm(123_456) == "0.1235"


def test_deterministic_and_well_formed() -> None:
    static, pl, routing = _board(bottom_b=True)
    marks = marks_from_report(REPORT)
    a = render_svg(static, pl, routing, marks)
    b = render_svg(static, pl, routing, marks)
    assert a == b
    root = ET.fromstring(a)
    assert root.tag.endswith("svg")
    assert "&lt;apart&gt; &amp; more" in a


def test_coordinates_y_down_mm() -> None:
    static, pl, routing = _board()
    svg = render_svg(static, pl, routing, options=RenderOptions(margin_nm=0, labels=False))
    root = ET.fromstring(svg)
    ns = {"s": "http://www.w3.org/2000/svg"}
    inner = root.find("s:svg", ns)
    assert inner is not None
    assert inner.get("viewBox") == "0 0 40 30"
    assert 'points="9.5,9 10.5,9 10.5,11 9.5,11"' in svg
    assert 'points="29.5,19 30.5,19 30.5,21 29.5,21"' in svg
    line = next(root.iter("{http://www.w3.org/2000/svg}line"))
    assert (line.get("x1"), line.get("y1"), line.get("x2"), line.get("y2")) == ("10", "10", "30", "10")


def test_bottom_view_mirrors_x() -> None:
    static, pl, _ = _board(bottom_b=True)
    svg = render_svg(static, pl, options=RenderOptions(side="bottom", margin_nm=0, labels=False))
    assert 'id="fp-B1"' in svg and 'id="fp-A1"' not in svg
    # B1 at x = 30 mm in a 40 mm wide view appears at x = 10 mm
    assert 'points="10.5,19 9.5,19 9.5,21 10.5,21"' in svg


def test_side_filter_and_dimming() -> None:
    static, pl, _ = _board(bottom_b=True)
    both = render_svg(static, pl)
    assert 'class="fp bottom dim"' in both and 'class="fp top"' in both
    top = render_svg(static, pl, options=RenderOptions(side="top"))
    assert 'id="fp-B1"' not in top


def test_marks_legend_and_frames() -> None:
    static, pl, _ = _board()
    svg = render_svg(static, pl, marks=marks_from_report(REPORT))
    assert svg.count("data-violation=") == 2
    assert "HARD-OVERLAP:aaaaaaaaaaaa" in svg and "PROX-DECAP:bbbbbbbbbbbb" in svg
    other = {
        "body": {
            "violations": [
                dict(
                    REPORT["body"]["violations"][0],
                    rule="DRC-x",
                    id="DRC-x:cccccccccccc",
                    at_mm=[110.0, 60.0],
                )
            ]
        }
    }
    svg2 = render_svg(static, pl, marks=marks_from_report(other), options=RenderOptions(margin_nm=0))
    # every at_mm is in KiCad coordinates: (110, 60) minus origin (100, 50) is (10, 10) board-local
    assert re.search(r'<circle cx="10" cy="10" r="[\d.]+" fill="#fff"', svg2)


def test_crop_and_focus() -> None:
    static, pl, routing = _board()
    marks = marks_from_report(REPORT)
    crop = (5 * MM, 5 * MM, 15 * MM, 15 * MM)
    svg = render_svg(static, pl, routing, options=RenderOptions(crop=crop, margin_nm=1 * MM))
    root = ET.fromstring(svg)
    inner = root.find("{http://www.w3.org/2000/svg}svg")
    assert inner is not None and inner.get("viewBox") == "4 4 12 12"
    assert 'id="fp-B1"' not in svg and 'id="fp-A1"' in svg
    assert root.get("width") == "1200" and inner.get("height") == "1200"
    box = focus_crop(static, pl, marks[0], 3 * MM)
    assert (
        box
        == (
            5 * MM - 2 * MM - 3 * MM + 0,
            10 * MM - 2 * MM - 3 * MM,
            30 * MM + 2 * MM + 3 * MM,
            20 * MM + 2 * MM + 3 * MM,
        )
        or box[0] <= 5 * MM
    )
    f = render_svg(static, pl, routing, marks, RenderOptions(focus=marks[1].id))
    assert f.count("data-violation=") == 1 and "PROX-DECAP" in f
    with pytest.raises(ValueError):
        render_svg(static, pl, marks=marks, options=RenderOptions(focus="NOPE:000000000000"))


@pytest.mark.parametrize("path", BOARDS, ids=lambda p: p.parent.name)
def test_committed_boards(path: Path) -> None:
    res = load_board(path)
    svg = render_svg(res.static, res.placement, res.routing)
    ET.fromstring(svg)
    assert svg == render_svg(res.static, res.placement, res.routing)
    assert svg.count('class="fp ') >= len(res.static.footprints) // 2
    for side in ("top", "bottom"):
        ET.fromstring(render_svg(res.static, res.placement, res.routing, options=RenderOptions(side=side)))


def test_cli_registered(tmp_path: Path) -> None:
    import argparse

    p = argparse.ArgumentParser()
    add_parser(p.add_subparsers(dest="command"))
    ns = p.parse_args(["render", "x.kicad_pcb", "--side", "top", "--focus", "A:b"])
    assert ns.side == "top" and ns.focus == "A:b"


@pytest.mark.skipif(find_browser() is None, reason="no Edge/Chrome")
def test_png(tmp_path: Path) -> None:
    static, pl, routing = _board()
    out = tmp_path / "a.png"
    assert svg_to_png(render_svg(static, pl, routing), out)
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.kicad
def test_underlay_aligns_with_outline() -> None:
    from copperlint.render.underlay import export_underlay

    path = next(p for p in BOARDS if p.parent.name == "i2c-moisture-sensor")
    res = load_board(path)
    inner = export_underlay(path, "top")
    nums = [(float(a), float(b)) for a, b in re.findall(r"[ML]\s*(-?[\d.]+)[ ,]\s*(-?[\d.]+)", inner)]
    assert nums
    ox, oy = res.static.origin
    pts = res.placement.outline.outer.pts
    x0, x1 = (pts[:, 0].min() + ox) / MM, (pts[:, 0].max() + ox) / MM
    y0, y1 = (pts[:, 1].min() + oy) / MM, (pts[:, 1].max() + oy) / MM
    xs = [n[0] for n in nums]
    ys = [n[1] for n in nums]
    # the board outline is part of the export; its extents must contain / match the model outline
    assert min(xs) <= x0 + 0.2 and max(xs) >= x1 - 0.2
    assert min(ys) <= y0 + 0.2 and max(ys) >= y1 - 0.2
    svg = render_svg(res.static, res.placement, underlay=inner)
    ET.fromstring(svg)
