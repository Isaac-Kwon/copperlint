"""What the planner proposes for a board fresh from the schematic: most parts lie off the outline, so their
positions carry no intent. Pure.

* an outline size from the parts' area (``max_area_ratio`` of AREA bounds it from above);
* anchors the label miner read from those positions are corrected: a mounting hole goes to a free corner of
  the outline (when there is an outline that fits), a connector anchor is dropped.

All numbers here are heuristics. Locked parts are left as they are.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping
from typing import Any, Final

from copperlint.core.geometry import area2, courtyards_on_board
from copperlint.core.model import BoardStatic, Placement
from copperlint.intent.entries import as_list, as_map
from copperlint.rules.tokens import resolve

Box = tuple[int, int, int, int]

MM: Final = 1_000_000
RATIO_TARGET: Final = 1.5
"""(heuristic) Proposed outline area over the parts' area; ``RATIO_LOW..RATIO_HIGH`` is taken as fitting."""
RATIO_LOW: Final = 1.3
RATIO_HIGH: Final = 1.6
ASPECT: Final = 1.5
"""(heuristic) Width over height when there is no outline to take it from."""
HOLE_GAP_NM: Final = MM // 2
"""(heuristic) Between a corner hole's courtyard and the two edges."""


def _is_hole(lib_id: str) -> bool:
    return "mountinghole" in lib_id.lower().replace("_", "").replace("-", "")


def _inside(box: Box, x: int, y: int) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _off(placement: Placement, box: Box | None, row: int) -> bool:
    return box is None or not _inside(box, int(placement.x[row]), int(placement.y[row]))


def is_fresh(static: BoardStatic, placement: Placement, box: Box | None) -> bool:
    """No outline, or more than half of the unlocked parts have their origin outside its box."""
    rows = [i for i in range(len(static.footprints)) if not placement.locked[i]]
    return bool(rows) and 2 * sum(_off(placement, box, i) for i in rows) > len(rows)


def _ceil_mm(nm: int) -> int:
    return -(-nm // MM)


def _longest_side(static: BoardStatic, placement: Placement, row: int) -> int:
    top, bottom = courtyards_on_board(static, placement, row)
    pts = [(int(x), int(y)) for poly in (*top, *bottom) for x, y in poly.pts]
    if not pts:
        return 0
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def outline_advice(static: BoardStatic, placement: Placement, box: Box | None) -> str | None:
    """One sentence on the outline size for a fresh board, or ``None`` (not fresh, or no part has an area)."""
    from copperlint.rules.builtin._extent import cover_area

    need = sum(cover_area(fp) for fp in static.footprints)
    if need <= 0 or not is_fresh(static, placement, box):
        return None
    w0, h0 = (box[2] - box[0], box[3] - box[1]) if box is not None else (0, 0)
    aspect = w0 / h0 if w0 > 0 and h0 > 0 else ASPECT
    area = RATIO_TARGET * need
    least = max(_ceil_mm(_longest_side(static, placement, i)) for i in range(len(static.footprints))) + 1
    width = max(math.ceil(math.sqrt(area * aspect) / MM), least)
    height = max(math.ceil(area / (width * MM) / MM), least)
    head = f"parts need {need / MM**2:.0f} mm2"
    if w0 > 0 and h0 > 0:
        ratio = w0 * h0 / need
        now = f"the outline box is {w0 / MM:.1f} x {h0 / MM:.1f} mm ({ratio:.1f}x)"
        if RATIO_LOW <= ratio <= RATIO_HIGH:
            return f"{head}; {now}: keep it"
        head = f"{head}; {now}"
    return (
        f"{head}; propose an outline of about {width} x {height} mm ({RATIO_LOW} to {RATIO_HIGH} times the "
        "parts, heuristic). A person draws it in KiCad; a connector, documented size or enclosure wins"
    )


def _corners_usable(placement: Placement, box: Box, need: int) -> bool:
    """A near-rectangular outline no larger than AREA allows: anchors on its corners will not go stale."""
    from copperlint.rules.builtin.area import PARAMS

    boxed = (box[2] - box[0]) * (box[3] - box[1])
    ring = abs(area2(placement.outline.outer)) // 2
    return boxed > 0 and 20 * ring >= 19 * boxed and boxed <= float(PARAMS["max_area_ratio"].default) * need


def fix_fresh_anchors(
    doc: Mapping[str, Any], static: BoardStatic, placement: Placement, box: Box | None
) -> dict[str, Any]:
    """``doc`` (the miner's draft) with the anchors read from off-outline positions corrected. A board that is
    not fresh comes back unchanged."""
    from copperlint.rules.builtin._extent import cover_area

    out = copy.deepcopy(dict(doc))
    if not is_fresh(static, placement, box):
        return out
    need = sum(cover_area(fp) for fp in static.footprints)
    usable = box is not None and _corners_usable(placement, box, need)
    kept: list[Any] = []
    holes: list[tuple[int, dict[str, Any]]] = []
    for raw in as_list(out.get("anchors")):
        anchor = dict(as_map(raw))
        row = resolve(static, out, str(anchor.get("component"))).row
        if row is None or placement.locked[row] or not _off(placement, box, row):
            kept.append(anchor)
        elif _is_hole(static.footprints[row].lib_id):
            holes.append((row, anchor))
    if box is not None and usable:
        x0, y0, x1, y1 = box
        free = [(x0, y0, 1, 1), (x1, y0, -1, 1), (x1, y1, -1, -1), (x0, y1, 1, -1)]
        for i, fp in enumerate(static.footprints):
            if _is_hole(fp.lib_id) and not _off(placement, box, i):
                x, y = int(placement.x[i]), int(placement.y[i])
                free.remove(min(free, key=lambda c: abs(c[0] - x) + abs(c[1] - y))) if free else None
        ox, oy = static.origin
        for (row, anchor), (cx, cy, sx, sy) in zip(holes, free, strict=False):
            half = (_longest_side(static, placement, row) + 1) // 2
            inset = -(-(half + HOLE_GAP_NM) // (MM // 2)) * (MM // 2)
            anchor["at_mm"] = [(cx + sx * inset + ox) / MM, (cy + sy * inset + oy) / MM]
            prov = dict(as_map(anchor.get("provenance")))
            prov["evidence"] = (
                f"mounting hole in an outline corner, {inset / MM:g} mm from both edges (heuristic)"
            )
            anchor["provenance"] = prov
            kept.append(anchor)
    if kept:
        out["anchors"] = kept
    else:
        out.pop("anchors", None)
    return out
