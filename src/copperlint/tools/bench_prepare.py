"""Board preparer for the large-board benchmarks: a copy with every movable part off the board.

The result looks like a board right after "Update PCB from Schematic": parts stacked in columns beside the
outline, no copper. Locked parts, mounting holes, edge tabs and every other part the placer would not move in
scratch mode stay where they are. The output goes to a folder the caller names (never next to the source) and
is deterministic: same board bytes give the same copy bytes.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from copperlint.core.model import Routing
from copperlint.io.kicad_file.writer import apply_poses, strip_copper
from copperlint.pipeline import (
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
)
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.constraints import build_constraints
from copperlint.solver.place.geom import outline_box

GAP_NM: Final = 1_000_000
MARGIN_NM: Final = 5_000_000
MIN_COLUMN_NM: Final = 100_000_000
_EMPTY_INTENT: Final = {"schema": "copperlint/intent@0", "attestations": [], "anchors": []}


@dataclass(frozen=True, slots=True)
class Prepared:
    path: Path
    parts: int
    moved: int
    kept: dict[str, int]
    """Reason -> number of parts that stayed (a part counts under each of its reasons)."""


def _extent(polys: tuple[object, ...], axis: int) -> tuple[int, int]:
    lo, hi = 0, 0
    for p in polys:
        pts = p.pts  # type: ignore[attr-defined]
        lo, hi = min(lo, int(pts[:, axis].min())), max(hi, int(pts[:, axis].max()))
    return lo, hi


def prepare_board(source: Path, out_dir: Path) -> Prepared:
    """Write ``out_dir / source.name`` with every movable part moved beside the outline and all copper
    removed. Refuses an ``out_dir`` that is the source folder."""
    source = source.resolve()
    out_dir = out_dir.resolve()
    if out_dir == source.parent:
        raise ValueError("the prepared copy must not be written next to the source board")
    text, read = _load_text_and_board(source)
    static, start = read.static, read.placement
    rt = Routing()
    facts = _board_provider(text, read, None)(static, start, rt, _EMPTY_INTENT)
    cons = build_constraints(
        static, start, rt, _EMPTY_INTENT, facts, PlaceConfig(mode="scratch", move_routed=True)
    )
    kept: dict[str, int] = {}
    movable: list[int] = []
    for i, fp in enumerate(static.footprints):
        reasons = list(cons.reasons[i])
        if "mountinghole" in fp.lib_id.lower().replace("_", "").replace("-", ""):
            reasons.append("mounting_hole")
        if reasons:
            for r in reasons:
                kept[r] = kept.get(r, 0) + 1
        else:
            movable.append(i)
    x0, y0, x1, y1 = outline_box(start.outline)
    column = max(MIN_COLUMN_NM, y1 - y0)
    ox, oy = static.origin
    poses: dict[str, tuple[int, int, int]] = {}
    cx, cy, col_w = x1 + MARGIN_NM, y0, 0
    for i in sorted(movable, key=lambda r: static.footprints[r].key):
        fp = static.footprints[i]
        xlo, xhi = _extent(fp.courtyard_mount + fp.courtyard_opposite, 0)  # type: ignore[arg-type]
        ylo, yhi = _extent(fp.courtyard_mount + fp.courtyard_opposite, 1)  # type: ignore[arg-type]
        w, h = max(xhi - xlo, GAP_NM), max(yhi - ylo, GAP_NM)
        if cy > y0 and cy + h > y0 + column:
            cx, cy, col_w = cx + col_w + GAP_NM, y0, 0
        poses[fp.fp_uuid] = (cx - xlo + ox, cy - ylo + oy, int(start.rot[i]))
        cy += h + GAP_NM
        col_w = max(col_w, w)
    patched = apply_poses(text, poses)
    patched, _ = strip_copper(patched, sorted(n.name for n in static.nets))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / source.name
    out.write_bytes(patched.encode("utf-8"))
    return Prepared(out, len(static.footprints), len(movable), dict(sorted(kept.items())))
