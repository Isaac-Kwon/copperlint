"""Tiny hand-built boards for the oracle tests."""

from __future__ import annotations

import numpy as np

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Net,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    StackUp,
)

MM = 1_000_000


def rect(x0: int, y0: int, x1: int, y1: int) -> Polygon:
    return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.int64))


def two_part_board(
    dx: int = 10 * MM,
    *,
    side1: int = 0,
    size: tuple[int, int] = (40 * MM, 20 * MM),
    net_class: str = "Default",
) -> tuple[BoardStatic, Placement]:
    """R1 at (5, 10) mm and R2 ``dx`` to its right, joined by net N1; N2 and GND on a single pad each."""

    def fp(ref: str, i: int, n1: str, other: str | None) -> Footprint:
        pads = (
            Pad("1", PadKind.SMD, PadShape.RECT, (-500_000, 0), 0, (600_000, 800_000), ("F.Cu",), net=n1),
            Pad(
                "2",
                PadKind.SMD,
                PadShape.ROUNDRECT,
                (500_000, 0),
                0,
                (600_000, 800_000),
                ("F.Cu",),
                net=other,
                roundrect_ratio_ppm=250_000,
            ),
        )
        return Footprint(ref, f"9b0f3e11-0000-4000-8000-{i:012d}", "Resistor_SMD:R_0402_1005Metric", pads)

    static = BoardStatic(
        (fp("R1", 1, "N1", "GND"), fp("R2", 2, "N1", None)),
        (Net("GND"), Net("N1", net_class=net_class)),
        StackUp((), 1_600_000),
    )
    p = Placement(
        x=np.array([5 * MM, 5 * MM + dx], dtype=np.int64),
        y=np.array([10 * MM, 10 * MM], dtype=np.int64),
        rot=np.array([0, 0], dtype=np.int64),
        side=np.array([0, side1], dtype=np.int8),
        locked=np.zeros(2, dtype=np.bool_),
        outline=Outline(rect(0, 0, *size)),
    )
    return static, p


def sx(text: str):  # noqa: ANN201
    """Parse DSN text. The standard ``(string_quote ")`` declaration holds a lone quote, which the KiCad
    s-expression reader cannot tokenise, so it is replaced for the test."""
    from copperlint.io.kicad_file.sexpr import parse

    return parse(text.replace('(string_quote ")', "(string_quote q)"))
