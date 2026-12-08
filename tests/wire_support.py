"""Helpers for the wiring tests: boards with their copper removed, and an independent clearance check."""

from __future__ import annotations

from fractions import Fraction

from copperlint.copper.kernels import segment_segment_dist2
from copperlint.core.model import BoardStatic, Placement, Polygon, Routing, Track
from copperlint.io.kicad_file.writer import _top_level  # pyright: ignore[reportPrivateUsage]


def strip_copper(text: str) -> str:
    """``text`` without any top-level segment, arc or via (zones and footprints stay)."""
    spans = sorted((n.start, n.end) for n in _top_level(text, frozenset({"segment", "via", "arc"})))
    out: list[str] = []
    pos = 0
    for a, b in spans:
        while a > pos and text[a - 1] in " \t":
            a -= 1
        if a > pos and text[a - 1] == "\n":
            a -= 1
        out.append(text[pos:a])
        pos = b
    out.append(text[pos:])
    return "".join(out)


def _seg_poly_d2(a: tuple[int, int], b: tuple[int, int], poly: Polygon) -> Fraction:
    """Squared distance from segment ``ab`` to a polygon region (0 when they share a point)."""
    pts = [(int(x), int(y)) for x, y in poly.pts.tolist()]
    best: Fraction | None = None
    for p, q in zip(pts, pts[1:] + pts[:1], strict=True):
        d = segment_segment_dist2(a, b, p, q)
        best = d if best is None or d < best else best
    inside = _inside(a, pts)
    return Fraction(0) if inside or best is None else best


def _inside(p: tuple[int, int], pts: list[tuple[int, int]]) -> bool:
    x, y = p
    res = False
    for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1], strict=True):
        if (y0 > y) != (y1 > y) and x < x0 + Fraction((y - y0) * (x1 - x0), (y1 - y0)):
            res = not res
    return res


def too_close(
    static: BoardStatic, placement: Placement, routing: Routing, track: Track, clearance: int
) -> list[str]:
    """Items of other nets on the track's layer whose copper gap to ``track`` is below ``clearance`` (exact
    rational arithmetic, a different code path from the planner's capsule tests). Other tracks of the
    routing are compared only when they are not ``track`` itself."""
    from copperlint.copper import CopperModel, PadRef

    model = CopperModel(static, placement, routing)
    li = model.layer_of(track.layer)
    assert li is not None
    reach = Fraction(track.width, 2) + clearance
    bad: list[str] = []

    def check(d2: Fraction, radius: int, name: str) -> None:
        if d2 < (reach + radius) ** 2:
            bad.append(name)

    for i, fp in enumerate(static.footprints):
        for j, pad in enumerate(fp.pads):
            if pad.net == track.net:
                continue
            pc = model.pad(PadRef(i, j))
            if li in pc.layers and pc.kind.value != "np_thru_hole":
                check(_seg_poly_d2(track.start, track.end, pc.polygon), 0, f"pad {fp.ref}.{pad.number}")
    for t in routing.tracks:
        if t.net != track.net and t.layer == track.layer:
            check(
                segment_segment_dist2(track.start, track.end, t.start, t.end), t.width // 2, f"track {t.uuid}"
            )
    for v in routing.vias:
        if v.net != track.net and li in model.via_span(v):
            check(segment_segment_dist2(track.start, track.end, v.at, v.at), v.size // 2, "via")
    return bad
