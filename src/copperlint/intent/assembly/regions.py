"""Region forms a planner writes in a spec, expanded into the regions of the plan contract. Pure.

The plan file (``model``) knows two region shapes: ``polygon_mm`` and a whole-edge ``edge_band``. A planner
usually knows a place on the board in words ("the top-left corner", "the left end of the bottom edge"), so a
spec may also say it that way; ``expand`` turns every such form into an ordinary ``polygon_mm`` region on the
board outline's bounding box, before the plan is checked. The runner only ever sees polygons and whole-edge
bands.

Frame: KiCad board coordinates in mm, the frame of ``polygon_mm`` (``get_netgraph`` summary and check heads
give the outline box as ``board.box_mm``). x grows to the right and y grows **down**, so the top edge (``N``)
is the box's ``y0`` and the bottom edge (``S``) its ``y1``.

Forms (besides ``id`` and ``domain``)::

    polygon_mm: [[x, y], ...]                          kept as written
    edge_band: {edge, depth_mm}                        kept: the whole edge, depth_mm into the board
    edge_band: {edge, depth_mm, from_pct, to_pct}      a span of the edge (percent of its length)
    edge_band: {edge, depth_mm, from_mm, to_mm}        the same span in mm
    corner: top_left, width_mm, depth_mm               a box in a corner: width along x, depth along y
    edge: bottom, at: left, length_mm, depth_mm        an end of an edge: length along it, depth inward

An edge is ``N``/``top``, ``E``/``right``, ``S``/``bottom`` or ``W``/``left``; a corner ``top_left``,
``top_right``, ``bottom_left``, ``bottom_right`` (or ``NW``, ``NE``, ``SW``, ``SE``). A span runs from the
edge's left end (top and bottom edges) or top end (left and right edges). Every value is checked as untrusted
input: types, finite numbers, ranges, at most ``MAX_REGIONS`` regions. Lengths are int nm inside, rounded to
1 nm in the output.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any, Final, cast

from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.intent.assembly import model

Box = tuple[int, int, int, int]
"""``(x0, y0, x1, y1)`` in nm, KiCad board coordinates (not board-local)."""
Err = Callable[[str, str], None]

MAX_REGIONS: Final = 64
EDGES: Final = {"N": "N", "top": "N", "E": "E", "right": "E", "S": "S", "bottom": "S", "W": "W", "left": "W"}
CORNERS: Final = {
    "top_left": ("N", "W"),
    "top_right": ("N", "E"),
    "bottom_left": ("S", "W"),
    "bottom_right": ("S", "E"),
    "NW": ("N", "W"),
    "NE": ("N", "E"),
    "SW": ("S", "W"),
    "SE": ("S", "E"),
}
KEYS: Final = (
    "id", "domain", "polygon_mm", "edge_band", "corner", "edge", "at", "width_mm", "depth_mm", "length_mm",
)  # fmt: skip
BAND_KEYS: Final = ("edge", "depth_mm", "from_pct", "to_pct", "from_mm", "to_mm")
FORMS: Final = ("polygon_mm", "edge_band", "corner", "edge")
_PCT: Final = 100_000
"""Percent in thousandths: ``from_pct: 37.5`` is 37500."""


def _num(v: Any, path: str, err: Err, lo: float, hi: float, *, open_lo: bool = False) -> float | None:
    """A finite number in ``[lo, hi]`` (``(lo, hi]`` with ``open_lo``), else an error and ``None``. An int
    too large for a float is compared exactly (``math.isfinite`` would raise on it)."""
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and (isinstance(v, int) or math.isfinite(v))
    if ok and (v > lo if open_lo else v >= lo) and v <= hi:
        return float(v)
    side = "(" if open_lo else "["
    err(path, f"must be a number in {side}{lo:g}, {hi:g}]")
    return None


def _edge(v: Any, path: str, err: Err) -> str | None:
    e = EDGES.get(v) if isinstance(v, str) else None
    if e is None:
        err(path, "an edge is N, E, S, W or top, right, bottom, left (y grows down: top is N)")
    return e


def _rect(x0: int, y0: int, x1: int, y1: int) -> list[list[float]]:
    return [[model.mm_value(x), model.mm_value(y)] for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]


def _along(e: str, box: Box) -> tuple[int, int]:
    """Start and length of an edge: from the left end (N, S) or the top end (E, W)."""
    x0, y0, x1, y1 = box
    return (x0, x1 - x0) if e in ("N", "S") else (y0, y1 - y0)


def _across(e: str, box: Box) -> int:
    x0, y0, x1, y1 = box
    return y1 - y0 if e in ("N", "S") else x1 - x0


def _band(e: str, a: int, b: int, d: int, box: Box) -> list[list[float]]:
    """The rectangle of edge ``e`` from ``a`` to ``b`` along it (absolute nm), ``d`` deep."""
    x0, y0, x1, y1 = box
    return {
        "N": lambda: _rect(a, y0, b, y0 + d),
        "S": lambda: _rect(a, y1 - d, b, y1),
        "W": lambda: _rect(x0, a, x0 + d, b),
        "E": lambda: _rect(x1 - d, a, x1, b),
    }[e]()


def _need_box(box: Box | None, path: str, err: Err) -> bool:
    if box is None:
        err(path, "this form needs the board outline, and the board has none: give polygon_mm")
        return False
    return True


def _edge_band(raw: Any, path: str, box: Box | None, err: Err) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        err(path, "must be an object {edge, depth_mm, from_pct?, to_pct?, from_mm?, to_mm?}")
        return None
    eb = cast(Mapping[str, Any], raw)
    bad = [str(k) for k in eb if k not in BAND_KEYS]
    for k in bad:
        err(f"{path}.{str(k)[:40]}", f"unknown field; fields: {', '.join(BAND_KEYS)}")
    e = _edge(eb.get("edge"), f"{path}.edge", err)
    span = [k for k in ("from_pct", "to_pct", "from_mm", "to_mm") if k in eb]
    if not span:  # the whole edge: the contract's own form
        d = _num(eb.get("depth_mm"), f"{path}.depth_mm", err, 0, 100, open_lo=True)
        if e is None or d is None or bad:
            return None
        # the depth as written (20 stays 20, not 20.0): the plan file and doc hash of a spec that uses only
        # the contract's own forms stay what they were before the forms existed
        return {"edge": e, "depth_mm": eb["depth_mm"]}
    if any(k.endswith("_pct") for k in span) and any(k.endswith("_mm") for k in span):
        err(path, "give the span in percent (from_pct, to_pct) or in mm (from_mm, to_mm), not both")
        return None
    if e is None or not _need_box(box, path, err) or bad:
        return None
    assert box is not None
    start, length = _along(e, box)
    cross = _across(e, box)
    d = _num(eb.get("depth_mm"), f"{path}.depth_mm", err, 0, nm_to_mm(cross), open_lo=True)
    if span[0].endswith("_pct"):
        f = _num(eb.get("from_pct", 0), f"{path}.from_pct", err, 0, 100)
        t = _num(eb.get("to_pct", 100), f"{path}.to_pct", err, 0, 100)
        a = None if f is None else start + length * round(f * 1000) // _PCT
        b = None if t is None else start + length * round(t * 1000) // _PCT
    else:
        f = _num(eb.get("from_mm", 0), f"{path}.from_mm", err, 0, nm_to_mm(length))
        t = _num(eb.get("to_mm", nm_to_mm(length)), f"{path}.to_mm", err, 0, nm_to_mm(length))
        a = None if f is None else start + mm_to_nm(f)
        b = None if t is None else start + mm_to_nm(t)
    if d is None or a is None or b is None:
        return None
    if b <= a:
        err(path, "the span must run forward: from < to")
        return None
    return {"polygon_mm": _band(e, a, b, mm_to_nm(d), box)}


def _corner(r: Mapping[str, Any], path: str, box: Box | None, err: Err) -> dict[str, Any] | None:
    c = r.get("corner")
    sides = CORNERS.get(c) if isinstance(c, str) else None
    if sides is None:
        err(f"{path}.corner", "a corner: top_left, top_right, bottom_left, bottom_right (or NW, NE, SW, SE)")
    if not _need_box(box, path, err) or sides is None:
        return None
    assert box is not None
    x0, y0, x1, y1 = box
    w = _num(r.get("width_mm"), f"{path}.width_mm", err, 0, nm_to_mm(x1 - x0), open_lo=True)
    d = _num(r.get("depth_mm"), f"{path}.depth_mm", err, 0, nm_to_mm(y1 - y0), open_lo=True)
    if w is None or d is None:
        return None
    wn, dn = mm_to_nm(w), mm_to_nm(d)
    xa, xb = (x0, x0 + wn) if sides[1] == "W" else (x1 - wn, x1)
    ya, yb = (y0, y0 + dn) if sides[0] == "N" else (y1 - dn, y1)
    return {"polygon_mm": _rect(xa, ya, xb, yb)}


def _end(r: Mapping[str, Any], path: str, box: Box | None, err: Err) -> dict[str, Any] | None:
    e = _edge(r.get("edge"), f"{path}.edge", err)
    at = EDGES.get(r.get("at")) if isinstance(r.get("at"), str) else None  # pyright: ignore[reportArgumentType]
    ends = {"N": ("W", "E"), "S": ("W", "E"), "E": ("N", "S"), "W": ("N", "S")}
    if e is not None and at not in ends[e]:
        names = "left or right" if e in ("N", "S") else "top or bottom"
        err(f"{path}.at", f"the end of this edge: {names}")
        return None
    if e is None or at is None or not _need_box(box, path, err):
        return None
    assert box is not None
    start, length = _along(e, box)
    n = _num(r.get("length_mm"), f"{path}.length_mm", err, 0, nm_to_mm(length), open_lo=True)
    d = _num(r.get("depth_mm"), f"{path}.depth_mm", err, 0, nm_to_mm(_across(e, box)), open_lo=True)
    if n is None or d is None:
        return None
    ln = mm_to_nm(n)
    a, b = (start, start + ln) if at in ("W", "N") else (start + length - ln, start + length)
    return {"polygon_mm": _band(e, a, b, mm_to_nm(d), box)}


def expand(regions: Any, box: Box | None, err: Err) -> list[dict[str, Any]]:
    """The contract regions of a spec's ``regions`` (see the module text), in spec order. ``box`` is the
    outline's bounding box in KiCad board nm (``None``: the board has no outline). Every problem goes to
    ``err(path, message)``; a region with a problem is left out."""
    if regions is None:
        return []
    if not isinstance(regions, list):
        err("regions", "must be a list")
        return []
    items = cast(list[Any], regions)
    if len(items) > MAX_REGIONS:
        err("regions", f"at most {MAX_REGIONS} regions")
        items = items[:MAX_REGIONS]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, raw in enumerate(items):
        path = f"regions[{i}]"
        if not isinstance(raw, Mapping):
            err(path, "a region is an object {id, domain?, and one of " + ", ".join(FORMS) + "}")
            continue
        r = cast(Mapping[str, Any], raw)
        bad = [str(k) for k in r if k not in KEYS]
        for k in bad:
            err(f"{path}.{k[:40]}", f"unknown field; fields: {', '.join(KEYS)}")
        rid = r.get("id")
        if not isinstance(rid, str) or not model.ID_RE.match(rid):
            err(f"{path}.id", "needs an id (letters, digits, _ . : -, up to 48)")
            rid = None
        elif rid in seen:
            err(f"{path}.id", "duplicate region id")
            rid = None
        if r.get("domain") not in model.DOMAINS:
            err(f"{path}.domain", "must be analog, digital, power, mixed or null")
            rid = None
        forms = [k for k in FORMS if k in r]
        if len(forms) != 1:
            err(path, "exactly one of " + ", ".join(FORMS) + (f"; found {', '.join(forms)}" if forms else ""))
            continue
        form = forms[0]
        extra = {"corner": ("width_mm", "depth_mm"), "edge": ("at", "length_mm", "depth_mm")}.get(form, ())
        stray = [k for k in ("at", "width_mm", "depth_mm", "length_mm") if k in r and k not in extra]
        for k in stray:
            err(f"{path}.{k}", f"not a field of the {form} form")
        if form == "polygon_mm":
            shape: dict[str, Any] | None = {"polygon_mm": r["polygon_mm"]}  # the model checks the points
        elif form == "edge_band":
            got = _edge_band(r["edge_band"], f"{path}.edge_band", box, err)
            shape = None if got is None else got if "polygon_mm" in got else {"edge_band": got}
        elif form == "corner":
            shape = _corner(r, path, box, err)
        else:
            shape = _end(r, path, box, err)
        if rid is None or shape is None or bad or stray:
            continue
        seen.add(rid)
        out.append({"id": rid, "domain": r.get("domain"), **shape})
    return out


def absolute(local: Box | None, origin: tuple[int, int]) -> Box | None:
    """A board-local box (``BoardStatic`` frame) in KiCad board coordinates."""
    if local is None:
        return None
    ox, oy = origin
    return (local[0] + ox, local[1] + oy, local[2] + ox, local[3] + oy)


def bbox(region: Mapping[str, Any], box: Box | None) -> Box | None:
    """The bounding box of a contract region in KiCad board nm (an edge band needs the outline box)."""
    if "polygon_mm" in region:
        try:
            xs = [mm_to_nm(float(p[0])) for p in region["polygon_mm"]]
            ys = [mm_to_nm(float(p[1])) for p in region["polygon_mm"]]
        except (TypeError, ValueError, IndexError, KeyError, OverflowError):  # a spec read leniently
            return None
        return (min(xs), min(ys), max(xs), max(ys)) if xs else None
    eb = region.get("edge_band")
    if box is None or not isinstance(eb, Mapping):
        return None
    band = cast(Mapping[str, Any], eb)
    e = EDGES.get(band.get("edge")) if isinstance(band.get("edge"), str) else None  # pyright: ignore[reportArgumentType]
    d = band.get("depth_mm")
    if e is None or isinstance(d, bool) or not isinstance(d, (int, float)) or not math.isfinite(d):
        return None
    start, length = _along(e, box)
    pts = _band(e, start, start + length, mm_to_nm(d), box)
    return (mm_to_nm(pts[0][0]), mm_to_nm(pts[0][1]), mm_to_nm(pts[2][0]), mm_to_nm(pts[2][1]))
