"""Synthetic board text for the proposer tests: a part with numbered pads, a board with an outline."""

# ruff: noqa: E501

from __future__ import annotations

import zlib

OUTLINE = '(gr_rect (start 0 0) (end 60 40) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts") (uuid "e1"))\n'


def part(
    ref: str,
    x: float,
    y: float,
    pads: list[tuple[str, ...]],
    *,
    value: str = "x",
    lib: str = "Lib:Part",
    extra: str = "",
) -> str:
    """``pads``: (number, pin function or "", net or "") or with a fourth item, the pin type."""
    out = ""
    for i, (num, fn, net, *kind) in enumerate(pads):
        f = f'(pinfunction "{fn}")' if fn else ""
        k = f'(pintype "{kind[0]}")' if kind else ""
        n = f'(net "{net}")' if net else ""
        out += f'(pad "{num}" smd rect (at {i * 1.5} 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask") {f} {k} {n} (uuid "{ref}-p{num}"))\n'
    return f"""(footprint "{lib}" (layer "F.Cu") (uuid "00000000-0000-0000-0000-{zlib.crc32(ref.encode()):012d}")
 (at {x} {y})
 (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS"))
 (property "Value" "{value}" (at 0 0 0) (layer "F.Fab"))
 {extra}
 (attr smd)
 {out}
 (fp_rect (start -1 -1) (end 12 1) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") (uuid "{ref}-c"))
)
"""


def board(*parts: str) -> str:
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A4")\n'
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n(setup)\n' + OUTLINE + "".join(parts) + ")\n"
    )
