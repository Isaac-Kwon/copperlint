"""Courtyard boxes and ring points used by the legaliser, the constructive start and the move generators."""

from __future__ import annotations

from copperlint.core.geometry import pad_box_on_board, to_board
from copperlint.core.model import BoardStatic, Outline, PadKind, Polygon
from copperlint.rules.builtin._courtyard import has_courtyard, stand_in_courtyard

Box = tuple[int, int, int, int]
"""``(x0, y0, x1, y1)`` in nm."""


def outline_box(outline: Outline) -> Box:
    pts = outline.outer.pts
    return (int(pts[:, 0].min()), int(pts[:, 1].min()), int(pts[:, 0].max()), int(pts[:, 1].max()))


def _union(a: Box | None, b: Box | None) -> Box | None:
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


class Shapes:
    """Courtyard bounding boxes of every row per ``(rot, side)`` relative to the footprint origin
    (memoised). ``top`` and ``bottom`` are the boxes on the board sides, ``None`` when empty."""

    def __init__(self, static: BoardStatic) -> None:
        self._static = static
        self._rel: dict[tuple[int, int, int], tuple[Box | None, Box | None]] = {}
        self._pads: dict[tuple[int, int, int], Box | None] = {}

    def rel(self, row: int, rot: int, side: int) -> tuple[Box | None, Box | None]:
        key = (row, rot, side)
        hit = self._rel.get(key)
        if hit is None:
            fp = self._static.footprints[row]

            def box(polys: tuple[Polygon, ...]) -> Box | None:
                out: Box | None = None
                for p in polys:
                    pts = to_board(p.pts, 0, 0, rot, side)
                    out = _union(
                        out,
                        (
                            int(pts[:, 0].min()),
                            int(pts[:, 1].min()),
                            int(pts[:, 0].max()),
                            int(pts[:, 1].max()),
                        ),
                    )
                return out

            # a part with pads and no courtyard takes the stand-in the lint uses (box of its pad boxes)
            mount_polys = fp.courtyard_mount if has_courtyard(fp) else stand_in_courtyard(fp)
            mount, opposite = box(mount_polys), box(fp.courtyard_opposite)
            hit = (opposite, mount) if side == 1 else (mount, opposite)
            self._rel[key] = hit
        return hit

    def placed(self, row: int, x: int, y: int, rot: int, side: int) -> tuple[Box | None, Box | None]:
        top, bottom = self.rel(row, rot, side)
        return (_shift(top, x, y), _shift(bottom, x, y))

    def pad_rel(self, row: int, rot: int, side: int) -> Box | None:
        """Bounding box of the copper pads (not the non-plated holes) relative to the footprint origin,
        ``None`` when the part has none. The outline rule judges pads, not courtyards."""
        key = (row, rot, side)
        if key not in self._pads:
            out: Box | None = None
            for pad in self._static.footprints[row].pads:
                if pad.kind is PadKind.NPTH:
                    continue
                pts = pad_box_on_board(pad, 0, 0, rot, side).pts
                out = _union(
                    out,
                    (int(pts[:, 0].min()), int(pts[:, 1].min()), int(pts[:, 0].max()), int(pts[:, 1].max())),
                )
            self._pads[key] = out
        return self._pads[key]

    def pads_placed(self, row: int, x: int, y: int, rot: int, side: int) -> Box | None:
        return _shift(self.pad_rel(row, rot, side), x, y)

    def box_on(self, row: int, x: int, y: int, rot: int, side: int, board_side: int) -> Box | None:
        """Courtyard box of the row on ``board_side`` at the given pose."""
        return self.placed(row, x, y, rot, side)[board_side]

    def mount_box(self, row: int, x: int, y: int, rot: int, side: int) -> Box | None:
        """Courtyard box on the side the part is mounted on."""
        return self.placed(row, x, y, rot, side)[side]

    def both(self, row: int, x: int, y: int, rot: int, side: int) -> Box | None:
        top, bottom = self.placed(row, x, y, rot, side)
        return _union(top, bottom)


def _shift(b: Box | None, x: int, y: int) -> Box | None:
    return None if b is None else (b[0] + x, b[1] + y, b[2] + x, b[3] + y)


def boxes_overlap(a: Box, b: Box) -> bool:
    """Positive-area overlap of two boxes."""
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]
