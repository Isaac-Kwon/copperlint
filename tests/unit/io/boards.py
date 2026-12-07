"""Hand-written board snippets for reader tests."""

from __future__ import annotations

import zlib

OUTLINE = """
	(gr_line (start 100 100) (end 120 100) (layer "Edge.Cuts") (uuid "e1"))
	(gr_line (start 120 100) (end 120 120) (layer "Edge.Cuts") (uuid "e2"))
	(gr_line (start 120 120) (end 100 120) (layer "Edge.Cuts") (uuid "e3"))
	(gr_line (start 100 120) (end 100 100) (layer "Edge.Cuts") (uuid "e4"))
"""

# Asymmetric part: pad 1 left, pad 2 right and offset, courtyard shifted to +y.
_FP_BODY = """
		(property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS"))
		(property "Value" "10k" (at 0 0 0) (layer "F.Fab"))
		{extra}
		(attr smd)
		{pads}
		{courtyard}
"""

COURTYARD_TOP = """
		(fp_rect (start -1 -0.5) (end 3 1.5) (stroke (width 0.05) (type solid)) (fill no)
			(layer "F.CrtYd") (uuid "c1"))
"""
COURTYARD_BOTTOM_FILE = """
		(fp_rect (start -1 -1.5) (end 3 0.5) (stroke (width 0.05) (type solid)) (fill no)
			(layer "B.CrtYd") (uuid "c1"))
"""


def pads(bottom: bool, file_angle: str = "") -> str:
    """Pad 1 at library (-1, 0.5) and pad 2 at (2, 1), both 1 x 0.6 mm; file frame for ``bottom``."""
    y1, y2 = ("-0.5", "-1") if bottom else ("0.5", "1")
    lay = '"B.Cu" "B.Paste" "B.Mask"' if bottom else '"F.Cu" "F.Paste" "F.Mask"'
    return f"""
		(pad "1" smd roundrect (at -1 {y1}{file_angle}) (size 1 0.6) (layers {lay}) (roundrect_rratio 0.25)
			(net "N1") (pinfunction "A") (pintype "passive") (uuid "p1"))
		(pad "2" smd rect (at 2 {y2}{file_angle}) (size 1 0.6) (layers {lay}) (uuid "p2"))
"""


def footprint(
    ref: str,
    at: str,
    *,
    bottom: bool = False,
    path: str | None = None,
    uuid: str | None = None,
    extra: str = "",
    pad_angle: str = "",
    courtyard: str | None = None,
) -> str:
    layer = "B.Cu" if bottom else "F.Cu"
    uuid = uuid or f"00000000-0000-0000-0000-{zlib.crc32(ref.encode()):012d}"
    p = f'(path "{path}")' if path else ""
    court = courtyard if courtyard is not None else (COURTYARD_BOTTOM_FILE if bottom else COURTYARD_TOP)
    body = _FP_BODY.format(ref=ref, extra=p + extra, pads=pads(bottom, pad_angle), courtyard=court)
    return f'\n\t(footprint "Lib:Part" (layer "{layer}") (uuid "{uuid}") (at {at}){body}\t)\n'


def board(
    body: str = "",
    *,
    version: str = "20260206",
    outline: str = OUTLINE,
    setup: str = "",
    general: str = "(general (thickness 1.6))",
) -> str:
    return (
        f'(kicad_pcb (version {version}) (generator "pcbnew") {general} (paper "A4")\n'
        f'\t(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (2 "B.Cu" signal))\n\t(setup {setup})\n'
        f"{outline}{body})\n"
    )
