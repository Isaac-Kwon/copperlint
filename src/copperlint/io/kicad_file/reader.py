"""Read-only ``.kicad_pcb`` reader: builds ``BoardStatic``, ``Placement`` and ``Routing``.

Reads boards written by KiCad 8.0 to 10.0. Every number goes through ``mm_to_nm`` / ``deg_to_mdeg`` on the
file's own token text, never through ``float``. Arc and circle tessellation uses Decimal arithmetic (no libm),
so the result does not depend on the platform.

Frames follow ``copperlint.core.model``: placement and routing are board-local (file coordinates minus
``BoardStatic.origin``); pads and courtyards are in the top-side, unrotated footprint frame, so a footprint
on the bottom side is un-mirrored on the way in (``y -> -y``, ``F.*`` <-> ``B.*`` layer names, pad angle
negated relative to the footprint).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal, localcontext
from functools import lru_cache
from pathlib import Path

import numpy as np

from copperlint.core.geometry import DEC_PI, DEC_TWO_PI, arc_segments, dec_sincos, point_in
from copperlint.core.model import (
    Arc,
    BoardStatic,
    CopperArt,
    FilledPolygon,
    Footprint,
    LocalClearance,
    Net,
    Outline,
    Pad,
    PadKind,
    PadShape,
    PadZoneConnect,
    Placement,
    Point,
    Polygon,
    Routing,
    RuleArea,
    Side,
    StackLayer,
    StackUp,
    Track,
    Via,
    ViaKind,
    Zone,
    ZoneConnect,
)
from copperlint.core.units import (
    FULL_TURN_MDEG,
    KERNEL_LIMIT_NM,
    CoordinateBoundError,
    deg_to_mdeg,
    div_round,
    mm_to_nm,
    nm_to_mm,
)
from copperlint.io.kicad_file.copper_art import board_art, footprint_art
from copperlint.io.kicad_file.sexpr import Node, QStr, SExprError, arg, atoms, find, head, lists, parse

MIN_VERSION = 20240108
"""``(version N)`` written by KiCad 8.0."""

_ENDPOINT_TOL_NM = 1_000
_OUTLINE_TOL_NM = 10_000
"""Edge.Cuts endpoints this close (0.01 mm) are joined: KiCad's own default outline chaining epsilon
(``DEFAULT_CHAINING_EPSILON_MM`` = 0.01, "the max dist between 2 end points to see them connected").
A larger gap is a real open outline in KiCad too, and stays an error.
Bridged gaps above 1 um are warned about."""
_ARC_SAG_NM = 5_000
_DEFAULT_THICKNESS_NM = 1_600_000
_SYMBOL_PATH_RE = re.compile(r"^(/[0-9A-Za-z-]+)+$")
_HEIGHT_RE = re.compile(r"^\s*(\d+(?:\.\d*)?|\.\d+)\s*(?:mm)?\s*$", re.IGNORECASE)

_TOP_KNOWN = frozenset(
    "version generator generator_version general paper title_block layers setup net footprint segment arc "
    "via zone group dimension target image embedded_fonts embedded_files gr_text gr_text_box gr_line gr_arc "
    "gr_rect gr_circle gr_poly gr_curve gr_bbox table generated tenting teardrops".split()
)
_FP_KNOWN = frozenset(
    "layer uuid tstamp at descr tags property path attr fp_line fp_arc fp_rect fp_circle fp_poly fp_curve "
    "fp_text fp_text_box fp_text_private pad model locked placed sheetname sheetfile version generator "
    "generator_version zone group embedded_fonts embedded_files duplicate_pad_numbers_are_jumpers "
    "net_tie_pad_groups solder_mask_margin solder_paste_margin solder_paste_ratio clearance zone_connect "
    "teardrops private_layers component_classes dimension image stackup thermal_width thermal_gap "
    "solder_paste_margin_ratio autoplace_cost90 autoplace_cost180 net_tie_pad_groups".split()
)
_PAD_KNOWN = frozenset(
    "at size drill layers net pinfunction pintype uuid tstamp roundrect_rratio chamfer_ratio chamfer "
    "rect_delta primitives options die_length solder_mask_margin solder_paste_margin "
    "solder_paste_margin_ratio "
    "clearance thermal_bridge_width thermal_gap thermal_width zone_connect remove_unused_layers "
    "keep_end_layers remove_unused_layer keep_end_layer teardrops property locked tstamp "
    "zone_layer_connections thermal_bridge_angle thermal_bridge_angle front_post_machining "
    "back_post_machining padstack".split()
)
_PAD_ZONE_CONNECT: dict[str, PadZoneConnect] = {"0": "none", "1": "thermal", "2": "solid", "3": "tht_only"}
_ZONE_CONNECT: dict[str, ZoneConnect] = {"yes": "solid", "thru_hole_only": "tht_only", "no": "none"}
_ZONE_KNOWN = frozenset(
    "net net_name layer layers uuid tstamp name priority hatch connect_pads min_thickness "
    "filled_areas_thickness "
    "fill polygon filled_polygon keepout placement attr fill_segments island teardrop locked "
    "filled_polygon smoothing radius".split()
)


class ReadError(ValueError):
    """The board file cannot be read."""


class UnsupportedVersion(ReadError):
    """The file was written by a KiCad older than 8.0 (or has no version)."""


class DuplicateIdentity(ReadError):
    """Two footprints share a symbol path or footprint uuid."""


class OutlineOpen(ReadError):
    """The Edge.Cuts outline is not closed."""


class BoardTooLarge(ReadError):
    """A coordinate is outside the supported range after moving the origin."""


@dataclass(frozen=True)
class ReadWarning:
    kind: str
    key: str | None
    ref: str | None
    detail: str


@dataclass(frozen=True)
class ReadResult:
    static: BoardStatic
    placement: Placement
    routing: Routing
    warnings: tuple[ReadWarning, ...]


# --------------------------------------------------------------------------- numbers and trig (no libm)

_nm = lru_cache(maxsize=1 << 16)(mm_to_nm)
_PI = DEC_PI
_TWO_PI = DEC_TWO_PI
_dec_sincos = dec_sincos
_PREC = 50


def _dec_atan(x: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = _PREC
        for _ in range(3):
            x = x / (1 + (1 + x * x).sqrt())
        eps = Decimal(10) ** -(_PREC - 2)
        term = x
        s = x
        k = 1
        x2 = x * x
        while abs(term) > eps:
            term = -term * x2
            s += term / (2 * k + 1)
            k += 1
        return s * 8


def _dec_atan2(y: Decimal, x: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = _PREC
        if x == 0:
            if y == 0:
                return Decimal(0)
            return _PI / 2 if y > 0 else -_PI / 2
        a = _dec_atan(y / x)
        if x < 0:
            a += _PI if y >= 0 else -_PI
        return a


def _round_nm(d: Decimal) -> int:
    return int(d.to_integral_value(rounding=ROUND_HALF_EVEN))


def _segments_per_turn(radius_nm: int) -> int:
    return arc_segments(radius_nm, _ARC_SAG_NM, cap=None)


IPt = tuple[int, int]


def _arc_points(a: IPt, m: IPt, b: IPt) -> list[IPt]:
    """Polyline through the circular arc a -> m -> b, endpoints included (exact), interior rounded."""
    d = 2 * (a[0] * (m[1] - b[1]) + m[0] * (b[1] - a[1]) + b[0] * (a[1] - m[1]))
    if d == 0:
        return [a, b]
    with localcontext() as ctx:
        ctx.prec = _PREC
        sa = a[0] ** 2 + a[1] ** 2
        sm = m[0] ** 2 + m[1] ** 2
        sb = b[0] ** 2 + b[1] ** 2
        ux = Decimal(sa * (m[1] - b[1]) + sm * (b[1] - a[1]) + sb * (a[1] - m[1])) / d
        uy = Decimal(sa * (b[0] - m[0]) + sm * (a[0] - b[0]) + sb * (m[0] - a[0])) / d
        av = (Decimal(a[0]) - ux, Decimal(a[1]) - uy)
        mv = (Decimal(m[0]) - ux, Decimal(m[1]) - uy)
        bv = (Decimal(b[0]) - ux, Decimal(b[1]) - uy)
        r = int((av[0] ** 2 + av[1] ** 2).sqrt())
        n_full = _segments_per_turn(r)
        sigma = (m[0] - a[0]) * (b[1] - m[1]) - (m[1] - a[1]) * (b[0] - m[0])

        def turn(u: tuple[Decimal, Decimal], v: tuple[Decimal, Decimal]) -> Decimal:
            t = _dec_atan2(u[0] * v[1] - u[1] * v[0], u[0] * v[0] + u[1] * v[1])
            if sigma > 0 and t < 0:
                t += _TWO_PI
            elif sigma < 0 and t > 0:
                t -= _TWO_PI
            return t

        sweep = turn(av, mv) + turn(mv, bv)
        n = int((n_full * abs(sweep) / _TWO_PI).to_integral_value(rounding=ROUND_CEILING))
        n = max(2, n)
        pts = [a]
        for k in range(1, n):
            s, c = _dec_sincos(sweep * k / n)
            pts.append(
                (
                    _round_nm(ux + av[0] * c - av[1] * s),
                    _round_nm(uy + av[0] * s + av[1] * c),
                )
            )
        pts.append(b)
        return pts


def _circle_points(center: IPt, edge: IPt) -> list[IPt]:
    with localcontext() as ctx:
        ctx.prec = _PREC
        vx = Decimal(edge[0] - center[0])
        vy = Decimal(edge[1] - center[1])
        r = int((vx * vx + vy * vy).sqrt())
        n = _segments_per_turn(max(r, 1))
        pts = [edge]
        for k in range(1, n):
            s, c = _dec_sincos(_TWO_PI * k / n)
            pts.append((_round_nm(center[0] + vx * c - vy * s), _round_nm(center[1] + vx * s + vy * c)))
        return pts


# --------------------------------------------------------------------------- polylines and rings


def _dedupe(pts: list[IPt]) -> list[IPt]:
    out: list[IPt] = []
    for p in pts:
        if not out or out[-1] != p:
            out.append(p)
    while len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out


def _near(p: IPt, q: IPt, tol: int = _ENDPOINT_TOL_NM) -> bool:
    dx = p[0] - q[0]
    dy = p[1] - q[1]
    return dx * dx + dy * dy <= tol * tol


def _dist(p: IPt, q: IPt) -> int:
    return math.isqrt((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2)


def _chain(
    paths: list[list[IPt]],
    tol: int = _ENDPOINT_TOL_NM,
    gaps: list[int] | None = None,
) -> tuple[list[list[IPt]], list[list[IPt]]]:
    """Join open paths at matching endpoints. Returns (closed rings, leftover open chains).

    ``gaps`` (when given) collects the distance of every join that bridged more than ``_ENDPOINT_TOL_NM``."""
    remaining = [list(p) for p in paths if len(p) >= 2]
    rings: list[list[IPt]] = []
    opens: list[list[IPt]] = []

    def note(a: IPt, b: IPt) -> None:
        if gaps is not None and (d := _dist(a, b)) > _ENDPOINT_TOL_NM:
            gaps.append(d)

    return _chain_loop(remaining, rings, opens, tol, note)


def _chain_loop(
    remaining: list[list[IPt]],
    rings: list[list[IPt]],
    opens: list[list[IPt]],
    tol: int,
    note: Callable[[IPt, IPt], None],
) -> tuple[list[list[IPt]], list[list[IPt]]]:
    while remaining:
        cur = remaining.pop(0)
        while True:
            if len(cur) >= 3 and _near(cur[0], cur[-1], tol):
                note(cur[0], cur[-1])
                while len(cur) > 3 and _near(cur[0], cur[-1], tol):
                    cur.pop()
                rings.append(_dedupe(cur))
                break
            for j, other in enumerate(remaining):
                if _near(cur[-1], other[0], tol):
                    note(cur[-1], other[0])
                    cur.extend(other[1:])
                elif _near(cur[-1], other[-1], tol):
                    note(cur[-1], other[-1])
                    cur.extend(reversed(other[:-1]))
                elif _near(cur[0], other[-1], tol):
                    note(cur[0], other[-1])
                    cur[:0] = other[:-1]
                elif _near(cur[0], other[0], tol):
                    note(cur[0], other[0])
                    cur[:0] = list(reversed(other[1:]))
                else:
                    continue
                del remaining[j]
                break
            else:
                opens.append(cur)
                break
    return [r for r in rings if len(r) >= 3], opens


def _convex_hull(pts: list[IPt]) -> list[IPt]:
    p = sorted(set(pts))
    if len(p) < 3:
        return p

    def half(seq: list[IPt]) -> list[IPt]:
        h: list[IPt] = []
        for q in seq:
            while len(h) >= 2 and (
                (h[-1][0] - h[-2][0]) * (q[1] - h[-2][1]) - (h[-1][1] - h[-2][1]) * (q[0] - h[-2][0]) <= 0
            ):
                h.pop()
            h.append(q)
        return h

    lower = half(p)
    upper = half(p[::-1])
    return lower[:-1] + upper[:-1]


_SNAP_GRID_NM = 10
_SNAP_TOL_NM = 1


def _snap(v: int) -> int:
    """Pull a value within 1 nm of a 10 nm multiple onto it (KiCad re-saves floats with +-1 nm noise)."""
    r = div_round(v, _SNAP_GRID_NM) * _SNAP_GRID_NM
    return r if abs(v - r) <= _SNAP_TOL_NM else v


def _canonical_ring(ring: list[IPt]) -> list[IPt]:
    """Snap 1 nm noise, then fix winding (counter-clockwise) and the start vertex (lexicographic minimum),
    so a ring re-saved with another vertex order or a 1 nm wobble hashes the same."""
    pts = _dedupe([(_snap(x), _snap(y)) for x, y in ring])
    if len(pts) < 3:
        return pts
    if _area2(pts) < 0:
        pts.reverse()
    i = pts.index(min(pts))
    return pts[i:] + pts[:i]


def _canonical_chain(chain: list[IPt]) -> tuple[IPt, ...]:
    """Snap 1 nm noise and fix the direction (first point lexicographically below the last one), so a chain
    re-saved in the other order hashes the same."""
    pts = _dedupe([(_snap(x), _snap(y)) for x, y in chain])
    return tuple(pts if pts[0] <= pts[-1] else pts[::-1])


def _fp_ref(fp: list[Node]) -> str:
    for p in lists(fp, "property"):
        if len(p) >= 3 and p[1] == "Reference" and isinstance(p[2], str):
            return str(p[2])
    return arg(find(fp, "uuid")) or "?"


def _area2(r: list[IPt]) -> int:
    return sum(r[i][0] * r[(i + 1) % len(r)][1] - r[(i + 1) % len(r)][0] * r[i][1] for i in range(len(r)))


@lru_cache(maxsize=256)
def _rot_sincos(rot_mdeg: int) -> tuple[Decimal, Decimal]:
    return _dec_sincos(Decimal(rot_mdeg) * _PI / 180_000)


def _xform(pts: list[IPt], fx: int, fy: int, rot_mdeg: int) -> list[IPt]:
    """Footprint-file-local points to the board file frame: ``T + R(rot) . p``."""
    if rot_mdeg == 0:
        return [(fx + x, fy + y) for x, y in pts]
    with localcontext() as ctx:
        ctx.prec = _PREC
        s, c = _rot_sincos(rot_mdeg)
        return [(fx + _round_nm(x * c + y * s), fy + _round_nm(-x * s + y * c)) for x, y in pts]


def _swap_layer(name: str) -> str:
    if name.startswith("F."):
        return "B." + name[2:]
    if name.startswith("B."):
        return "F." + name[2:]
    return name


# --------------------------------------------------------------------------- reader


class _Reader:
    def __init__(self) -> None:
        self.warnings: list[ReadWarning] = []
        self.unknown: Counter[str] = Counter()
        self.degenerate = 0
        self.art: list[CopperArt] = []
        self.local_clearances: list[LocalClearance] = []
        self.mask_margin = 0
        """The board's ``pad_to_mask_clearance``."""
        self.nets_by_num: dict[int, str] = {}
        self.net_names: set[str] = set()
        self.ox = 0
        self.oy = 0
        self.maxabs = 0

    # -- helpers

    def warn(self, kind: str, detail: str, key: str | None = None, ref: str | None = None) -> None:
        self.warnings.append(ReadWarning(kind, key, ref, detail))

    def count_unknown(self, node: list[Node], known: frozenset[str], where: str) -> None:
        for c in node[1:]:
            if isinstance(c, list):
                h = head(c)
                if h not in known:
                    self.unknown[f"{where}.{h}"] += 1

    def pt(self, node: list[Node] | None) -> IPt | None:
        if node is None or len(node) < 3:
            return None
        x, y = node[1], node[2]
        if not isinstance(x, str) or not isinstance(y, str):
            return None
        return (_nm(x), _nm(y))

    def req_pt(self, parent: list[Node], name: str) -> IPt:
        p = self.pt(find(parent, name))
        if p is None:
            raise ReadError(f"{head(parent)} without ({name} x y)")
        return p

    def to_local(self, p: IPt) -> IPt:
        return (p[0] - self.ox, p[1] - self.oy)

    def polygon_local(self, pts: list[IPt]) -> Polygon | None:
        ring = _dedupe(pts)
        if len(ring) < 3:
            self.degenerate += 1
            return None
        try:
            arr = np.array(ring, dtype=np.int64)
        except OverflowError as exc:
            raise BoardTooLarge("coordinate does not fit 64 bits") from exc
        arr -= np.array([self.ox, self.oy], dtype=np.int64)
        self.maxabs = max(self.maxabs, int(np.abs(arr).max()))
        try:
            return Polygon(arr)
        except CoordinateBoundError as exc:
            raise BoardTooLarge(str(exc)) from exc

    def touch(self, *pts: IPt) -> None:
        for p in pts:
            self.maxabs = max(self.maxabs, abs(p[0]), abs(p[1]))

    def pts_of(self, node: list[Node] | None) -> list[IPt]:
        """Points of a ``(pts (xy x y) (arc (start) (mid) (end)) ...)`` node, arcs tessellated."""
        out: list[IPt] = []
        if node is None:
            return out
        for c in node:
            if not isinstance(c, list) or not c:
                continue
            h = c[0]
            if h == "xy":
                out.append((_nm(c[1]), _nm(c[2])))  # type: ignore[arg-type]
            elif h == "arc":
                s = self.pt(find(c, "start"))
                m = self.pt(find(c, "mid"))
                e = self.pt(find(c, "end"))
                if s and m and e:
                    seg = _arc_points(s, m, e)
                    out.extend(seg if not out or out[-1] != seg[0] else seg[1:])
        return out

    def net_name(self, node: list[Node]) -> str | None:
        n = find(node, "net")
        name: str | None = None
        if n is not None:
            args = [c for c in n[1:] if isinstance(c, str)]
            if len(args) >= 2:
                name = args[1]
            elif len(args) == 1:
                a = args[0]
                if isinstance(a, QStr):
                    name = str(a)
                elif a.lstrip("-").isdigit():
                    name = self.nets_by_num.get(int(a))
                else:
                    name = a
        if not name:
            nn = arg(find(node, "net_name"))
            name = str(nn) if nn else None
        if not name:
            return None
        name = str(name)
        self.net_names.add(name)
        return name

    def art_net(self, node: list[Node]) -> str | None:
        """The net a graphic names, without adding it to the board's nets."""
        before = set(self.net_names)
        name = self.net_name(node)
        self.net_names = before
        return name

    # -- primitives on a layer (outline, courtyards)

    def shape_paths(
        self, items: list[list[Node]], tol: int = _ENDPOINT_TOL_NM
    ) -> tuple[list[list[IPt]], list[list[IPt]]]:
        """(closed rings, open chains) for gr_/fp_ line, arc, rect, circle and poly items, file frame."""
        rings, paths = self.raw_shapes(items)
        closed, opens = _chain(paths, tol)
        return [r for r in rings + closed if len(r) >= 3], opens

    def raw_shapes(self, items: list[list[Node]]) -> tuple[list[list[IPt]], list[list[IPt]]]:
        """(rings, open paths) before chaining."""
        rings: list[list[IPt]] = []
        paths: list[list[IPt]] = []
        for it in items:
            h = it[0]
            kind = h[3:] if isinstance(h, str) else ""
            if kind == "line":
                paths.append([self.req_pt(it, "start"), self.req_pt(it, "end")])
            elif kind == "arc":
                s, m, e = self.req_pt(it, "start"), self.req_pt(it, "mid"), self.req_pt(it, "end")
                paths.append(_arc_points(s, m, e))
            elif kind == "rect":
                s, e = self.req_pt(it, "start"), self.req_pt(it, "end")
                rings.append([(s[0], s[1]), (e[0], s[1]), (e[0], e[1]), (s[0], e[1])])
            elif kind == "circle":
                rings.append(_circle_points(self.req_pt(it, "center"), self.req_pt(it, "end")))
            elif kind == "poly":
                rings.append(self.pts_of(find(it, "pts")))
            else:
                self.unknown[f"shape.{h}"] += 1
        return [_dedupe(r) for r in rings], paths

    # -- outline

    def outline(
        self, items: list[list[Node]], footprints: list[list[Node]]
    ) -> tuple[list[list[IPt]], dict[int, tuple[IPt, ...]]]:
        """Closed Edge.Cuts rings in the file frame, and the edge tab of each footprint that has one.

        Graphics inside footprints count: a ring a footprint closes on its own (a slot) is part of the
        outline, and so is a footprint chain that closes together with the board's own Edge.Cuts (an edge
        connector whose tab the board edge already meets). A footprint whose Edge.Cuts form exactly one open
        chain has an edge tab (footprint frame, keyed by footprint index); when that chain closes with
        nothing, the part is simply not on the edge yet. That is a lint finding (HARD-EDGE-TAB), not a read
        error, so a board whose parts are not placed yet can still be read. Any other open chain is an open
        outline."""
        rings, paths = self.raw_shapes(items)
        gaps: list[int] = []
        tabs: dict[int, tuple[IPt, ...]] = {}
        placed_tabs: dict[tuple[IPt, ...], str] = {}
        for k, f in enumerate(footprints):
            fitems = [
                c
                for c in f
                if isinstance(c, list) and head(c).startswith("fp_") and arg(find(c, "layer")) == "Edge.Cuts"
            ]
            at = find(f, "at")
            if not fitems or at is None or len(at) < 3:
                continue
            fx, fy = _nm(at[1]), _nm(at[2])  # type: ignore[arg-type]
            rot = deg_to_mdeg(at[3]) if len(at) > 3 and isinstance(at[3], str) else 0
            r2, p2 = self.raw_shapes(fitems)
            closed2, open2 = _chain(p2, _OUTLINE_TOL_NM, gaps)
            rings += [_xform(r, fx, fy, rot) for r in r2 + closed2]
            if len(open2) == 1 and len(_dedupe(open2[0])) >= 3:
                bottom = arg(find(f, "layer")) == "B.Cu"
                tabs[k] = _canonical_chain([(x, -y) for x, y in open2[0]] if bottom else open2[0])
                placed = _xform(open2[0], fx, fy, rot)
                placed_tabs[tuple(placed)] = _fp_ref(f)
                paths.append(placed)
            else:
                paths += [_xform(p, fx, fy, rot) for p in open2]
        closed, opens = _chain(paths, _OUTLINE_TOL_NM, gaps)
        rings = [r for r in rings + closed if len(r) >= 3]
        opens = [o for o in opens if tuple(o) not in placed_tabs and tuple(reversed(o)) not in placed_tabs]
        if opens:
            o = opens[0]
            ends = {o[0], o[-1]}
            refs = sorted({ref for chain, ref in placed_tabs.items() if ends & {chain[0], chain[-1]}})
            owner = f"; the chain includes the Edge.Cuts tab of {', '.join(refs)}" if refs else ""
            raise OutlineOpen(
                f"Edge.Cuts outline is not closed ({len(opens)} open chains, tolerance "
                f"{nm_to_mm(_OUTLINE_TOL_NM)} mm): gap between "
                f"({nm_to_mm(o[0][0])}, {nm_to_mm(o[0][1])}) and "
                f"({nm_to_mm(o[-1][0])}, {nm_to_mm(o[-1][1])}) mm{owner}"
            )
        if gaps:
            self.warn(
                "outline_gap_closed",
                f"{len(gaps)} Edge.Cuts joins bridged a gap (largest {nm_to_mm(max(gaps))} mm, "
                f"within the {nm_to_mm(_OUTLINE_TOL_NM)} mm KiCad chaining tolerance)",
            )
        return rings, tabs

    # -- footprints

    def courtyards(
        self, node: list[Node], bottom: bool, ref: str, key: str
    ) -> tuple[tuple[Polygon, ...], tuple[Polygon, ...]]:
        by_layer: dict[str, list[list[Node]]] = {"F.CrtYd": [], "B.CrtYd": []}
        for c in node:
            if isinstance(c, list) and c and isinstance(c[0], str) and c[0].startswith("fp_"):
                lay = arg(find(c, "layer"))
                if lay in by_layer:
                    by_layer[lay].append(c)
        # file layer -> footprint-frame layer: swap on the bottom
        out: dict[str, tuple[Polygon, ...]] = {}
        for file_layer, items in by_layer.items():
            frame_layer = _swap_layer(file_layer) if bottom else file_layer
            if not items:
                out[frame_layer] = ()
                continue
            rings, opens = self.shape_paths(items)
            polys: list[Polygon] = []
            for r in rings:
                pts = [(x, -y) for x, y in r] if bottom else r
                p = self._fp_poly(pts)
                if p is not None:
                    polys.append(p)
            for o in opens:
                hull = _convex_hull([(x, -y) for x, y in o] if bottom else o)
                p = self._fp_poly(hull) if len(hull) >= 3 else None
                self.warn("courtyard_open", f"{frame_layer} chain is open; convex hull used", key, ref)
                if p is not None:
                    polys.append(p)
            polys.sort(key=lambda q: q.pts.tolist())
            out[frame_layer] = tuple(polys)
        if not out["F.CrtYd"]:
            self.warn("courtyard_missing", "no courtyard on the mounting side", key, ref)
        return out["F.CrtYd"], out["B.CrtYd"]

    def _fp_poly(self, pts: list[IPt]) -> Polygon | None:
        ring = _canonical_ring(pts)
        if len(ring) < 3:
            self.degenerate += 1
            return None
        try:
            return Polygon(np.array(ring, dtype=np.int64))
        except (CoordinateBoundError, OverflowError) as exc:
            raise BoardTooLarge(str(exc)) from exc

    def pad(self, node: list[Node], bottom: bool, rot: int, ref: str, key: str) -> Pad | None:
        a = [c for c in node[1:4] if isinstance(c, str)]
        if len(a) < 3:
            self.warn("pad_malformed", "pad without number, type and shape", key, ref)
            return None
        number, kind_s, shape_s = str(a[0]), a[1], a[2]
        try:
            kind = PadKind(kind_s)
        except ValueError:
            self.warn("pad_kind_unknown", f"pad {number}: {kind_s}", key, ref)
            return None
        try:
            shape = PadShape(shape_s)
        except ValueError:
            self.warn("pad_shape_unknown", f"pad {number}: {shape_s}; treated as rect", key, ref)
            shape = PadShape.RECT
        self.count_unknown(node, _PAD_KNOWN, "pad")
        at = find(node, "at")
        if at is None or len(at) < 3:
            self.warn("pad_malformed", f"pad {number} without position", key, ref)
            return None
        px, py = _nm(at[1]), _nm(at[2])  # type: ignore[arg-type]
        a_abs = deg_to_mdeg(at[3]) if len(at) > 3 and isinstance(at[3], str) else 0
        a_loc = (a_abs - rot) % FULL_TURN_MDEG
        if bottom:
            py = -py
            a_loc = (-a_loc) % FULL_TURN_MDEG
        size = self.pt(find(node, "size")) or (0, 0)
        drill = self._drill(find(node, "drill"))
        if size[0] <= 0 or size[1] <= 0:
            fallback = max(drill) if drill else 1
            self.warn("pad_size_zero", f"pad {number}: size {size}; using {fallback} nm", key, ref)
            size = (size[0] if size[0] > 0 else fallback, size[1] if size[1] > 0 else fallback)
        layers_n = find(node, "layers")
        layers = (
            sorted({_swap_layer(str(x)) if bottom else str(x) for x in atoms(layers_n)}) if layers_n else []
        )
        ratio = 0
        rr = arg(find(node, "roundrect_rratio"))
        cr = arg(find(node, "chamfer_ratio"))
        if cr is not None and Decimal(cr) > 0:
            shape = PadShape.CHAMFERED_RECT
            ratio = _round_nm(Decimal(cr) * 1_000_000)
        elif rr is not None and shape == PadShape.ROUNDRECT:
            ratio = _round_nm(Decimal(rr) * 1_000_000)
        if shape == PadShape.CHAMFERED_RECT and rr is not None and Decimal(rr) > 0:
            ratio = max(ratio, _round_nm(Decimal(rr) * 1_000_000))
        ratio = min(max(ratio, 0), 500_000)
        prims: list[Polygon] = []
        pn = find(node, "primitives")
        if pn is not None:
            for g in lists(pn):
                if head(g) == "gr_poly":
                    pts = self.pts_of(find(g, "pts"))
                    if bottom:  # a flipped pad's primitives are mirrored in the file, like its position
                        pts = [(x, -y) for x, y in pts]
                    p = self._fp_poly(pts)
                    if p is not None:
                        prims.append(p)
        zc = arg(find(node, "zone_connect"))
        tbw, tg, dl = (arg(find(node, n)) for n in ("thermal_bridge_width", "thermal_gap", "die_length"))
        return Pad(
            number=number,
            kind=kind,
            shape=shape,
            at=(px, py),
            angle=a_loc,
            size=size,
            layers=tuple(layers),
            net=self.net_name(node),
            pinfunction=_opt(arg(find(node, "pinfunction"))),
            pintype=_opt(arg(find(node, "pintype"))),
            drill=drill,
            roundrect_ratio_ppm=ratio,
            primitives=tuple(prims),
            uuid=_opt(arg(find(node, "uuid")) or arg(find(node, "tstamp"))),
            zone_connect=_PAD_ZONE_CONNECT.get(str(zc), "inherit") if zc is not None else "inherit",
            thermal_bridge_width=_nonneg_nm(tbw),
            thermal_gap=_nonneg_nm(tg),
            die_length=_nonneg_nm(dl),
        )

    def _drill(self, node: list[Node] | None) -> tuple[int, int] | None:
        if node is None:
            return None
        a = atoms(node)
        if a and a[0] == "oval":
            a = a[1:]
        try:
            vals = [_nm(x) for x in a[:2]]
        except ValueError:
            return None
        if not vals or vals[0] <= 0:
            return None
        if len(vals) == 1:
            return (vals[0], vals[0])
        return (vals[0], vals[1] if vals[1] > 0 else vals[0])

    def footprint(
        self, node: list[Node], edge_tab: tuple[IPt, ...] | None = None
    ) -> tuple[Footprint, int, int, int, int, bool]:
        self.count_unknown(node, _FP_KNOWN, "footprint")
        lib_id = str(node[1]) if len(node) > 1 and isinstance(node[1], str) else ""
        bottom = arg(find(node, "layer")) == "B.Cu"
        at = find(node, "at")
        if at is None or len(at) < 3:
            raise ReadError(f"footprint {lib_id}: no position")
        fx, fy = _nm(at[1]), _nm(at[2])  # type: ignore[arg-type]
        rot = deg_to_mdeg(at[3]) if len(at) > 3 and isinstance(at[3], str) else 0
        uuid = arg(find(node, "uuid")) or arg(find(node, "tstamp"))
        if not uuid:
            raise ReadError(f"footprint {lib_id}: no uuid")
        props: dict[str, str] = {}
        for p in lists(node, "property"):
            if len(p) >= 3 and isinstance(p[1], str) and isinstance(p[2], str):
                props[str(p[1])] = str(p[2])
        ref = props.get("Reference", "")
        for h, fname in (("sheetname", "Sheetname"), ("sheetfile", "Sheetfile")):
            v = arg(find(node, h))
            if v is not None:
                props.setdefault(fname, str(v))
        path = arg(find(node, "path"))
        symbol_path: str | None = None
        if path:
            if _SYMBOL_PATH_RE.match(path):
                symbol_path = str(path)
            else:
                self.warn("symbol_path_unusable", f"path {path!r} ignored", f"fp:{uuid}", ref)
        key = symbol_path if symbol_path else f"fp:{uuid}"
        locked = any(c == "locked" for c in node[1:] if isinstance(c, str))
        lk = find(node, "locked")
        if lk is not None and arg(lk) != "no":
            locked = True
        attrs = sorted({str(x) for x in atoms(find(node, "attr") or [])})
        model = arg(find(node, "model"))
        height: int | None = None
        hv = next((v for k, v in props.items() if k.lower() == "height"), None)
        if hv is not None:
            m = _HEIGHT_RE.match(hv)
            if m is not None and Decimal(m.group(1)) > 0:
                height = _nm(m.group(1))
            elif hv.strip():
                self.warn("height_unparsed", f"Height {hv!r} not understood", key, ref)
        pads: list[Pad] = []
        read_pads: list[tuple[list[Node], IPt, int, tuple[str, ...], str | None]] = []
        for p in lists(node, "pad"):
            pad = self.pad(p, bottom, rot, ref, key)
            if pad is not None:
                pads.append(pad)
                read_pads.append((p, pad.at, pad.angle, pad.layers, pad.net))
        art, clearances = footprint_art(
            node,
            key,
            rot,
            bottom,
            read_pads,
            _swap_layer,
            self.art_net,
            self.mask_margin,
            arc_points=_arc_points,
            circle_points=_circle_points,
            hull=_convex_hull,
        )
        self.art += art
        self.local_clearances += clearances
        mount, opposite = self.courtyards(node, bottom, ref, key)
        for z in lists(node, "zone"):
            if find(z, "keepout") is not None:
                self.warn("footprint_keepout", "rule area inside a footprint ignored", key, ref)
        fp = Footprint(
            ref=ref,
            fp_uuid=str(uuid),
            lib_id=lib_id,
            pads=tuple(pads),
            courtyard_mount=mount,
            courtyard_opposite=opposite,
            symbol_path=symbol_path,
            height=height,
            fields=tuple(sorted(props.items())),
            attributes=tuple(attrs),
            model_path=_opt(model),
            edge_tab=edge_tab,
        )
        return fp, fx, fy, rot, int(Side.BOTTOM if bottom else Side.TOP), locked

    # -- routing

    def routing(self, segs: list[list[Node]], arcs: list[list[Node]], vias: list[list[Node]]) -> tuple:
        tracks: list[Track] = []
        for s in segs:
            width = _nm(arg(find(s, "width")) or "0")
            if width <= 0:
                self.warn("track_width_zero", "segment with no width skipped")
                continue
            a, b = self.to_local(self.req_pt(s, "start")), self.to_local(self.req_pt(s, "end"))
            self.touch(a, b)
            tracks.append(
                Track(a, b, width, str(arg(find(s, "layer"))), self.net_name(s), _opt(arg(find(s, "uuid"))))
            )
        arc_out: list[Arc] = []
        for s in arcs:
            width = _nm(arg(find(s, "width")) or "0")
            if width <= 0:
                self.warn("track_width_zero", "arc with no width skipped")
                continue
            pa = tuple(self.to_local(self.req_pt(s, n)) for n in ("start", "mid", "end"))
            self.touch(*pa)
            arc_out.append(
                Arc(*pa, width, str(arg(find(s, "layer"))), self.net_name(s), _opt(arg(find(s, "uuid"))))  # type: ignore[arg-type]
            )
        via_out: list[Via] = []
        for v in vias:
            at = self.to_local(self.req_pt(v, "at"))
            self.touch(at)
            size = _nm(arg(find(v, "size")) or "0")
            drill = _nm(arg(find(v, "drill")) or "0")
            if size <= 0 or drill <= 0 or drill >= size:
                self.warn("via_dimensions", f"via at {at} has size {size} drill {drill}; skipped")
                continue
            ls = atoms(find(v, "layers") or [])
            flags = {c for c in v[1:] if isinstance(c, str)}
            kind = (
                ViaKind.MICRO
                if "micro" in flags
                else ViaKind.BLIND_BURIED
                if "blind" in flags
                else ViaKind.THROUGH
            )
            layers = (str(ls[0]), str(ls[1])) if len(ls) >= 2 else ("F.Cu", "B.Cu")
            via_out.append(
                Via(
                    at,
                    size,
                    drill,
                    layers,
                    kind,
                    self.net_name(v),
                    _opt(arg(find(v, "uuid"))),
                    filling=_yes_no(find(v, "filling")),
                    capping=_yes_no(find(v, "capping")),
                    plugging=_front_back(find(v, "plugging")),
                    covering=_front_back(find(v, "covering")),
                )
            )
        return tracks, arc_out, via_out

    def zones(self, nodes: list[list[Node]]) -> tuple[list[Zone], list[RuleArea]]:
        zones: list[Zone] = []
        areas: list[RuleArea] = []
        for z in nodes:
            self.count_unknown(z, _ZONE_KNOWN, "zone")
            layers_n = find(z, "layers")
            layers = sorted({str(x) for x in atoms(layers_n)}) if layers_n else []
            one = arg(find(z, "layer"))
            if one and str(one) not in layers:
                layers.append(str(one))
                layers.sort()
            polys = [self.polygon_local(self.pts_of(find(p, "pts"))) for p in lists(z, "polygon")]
            outline = next((p for p in polys if p is not None), None)
            if outline is None:
                self.warn("zone_without_outline", "zone skipped")
                continue
            keep = find(z, "keepout")
            uuid = _opt(arg(find(z, "uuid")) or arg(find(z, "tstamp")))
            name = str(arg(find(z, "name")) or "")
            if keep is not None:
                forbids = sorted(
                    n
                    for n in ("copperpour", "footprints", "pads", "tracks", "vias")
                    if arg(find(keep, n)) == "not_allowed"
                )
                areas.append(RuleArea(name, tuple(layers), outline, tuple(forbids), uuid))
                continue
            filled: list[FilledPolygon] = []
            for fp in lists(z, "filled_polygon"):
                lay = str(arg(find(fp, "layer")) or one or "")
                poly = self.polygon_local(self.pts_of(find(fp, "pts")))
                if poly is not None:
                    filled.append(FilledPolygon(lay, poly))
            prio = arg(find(z, "priority"))
            net = self.net_name(z)
            fill = find(z, "fill")
            cp = find(z, "connect_pads")
            cp_mode: ZoneConnect = (
                _ZONE_CONNECT.get(next((a for a in atoms(cp) if a in _ZONE_CONNECT), ""), "thermal")
                if cp
                else "thermal"
            )
            attr = find(z, "attr")
            base = Zone(
                tuple(layers),
                outline,
                tuple(filled),
                net,
                name,
                int(prio) if prio else 0,
                uuid,
                is_filled=fill is not None and "yes" in atoms(fill),
                hatched=fill is not None and arg(find(fill, "mode")) == "hatch",
                connect_pads=cp_mode,
                thermal_gap=_nonneg_nm(arg(find(fill, "thermal_gap")) if fill else None),
                thermal_bridge_width=_nonneg_nm(arg(find(fill, "thermal_bridge_width")) if fill else None),
                min_thickness=_nonneg_nm(arg(find(z, "min_thickness"))),
                teardrop=(attr is not None and find(attr, "teardrop") is not None)
                or find(z, "teardrop") is not None,
            )
            zones.append(base)
            for extra in polys[1:]:
                if extra is not None:
                    zones.append(replace(base, outline=extra, filled=(), uuid=None))
        return zones, areas

    def grid_origin(self, root: list[Node]) -> IPt | None:
        """``(setup (grid_origin x y))`` in KiCad board coordinates, ``None`` when absent or unreadable."""
        setup = find(root, "setup")
        try:
            p = self.pt(find(setup, "grid_origin")) if setup is not None else None
        except (ValueError, ArithmeticError):
            return None
        if p is not None and not all(-KERNEL_LIMIT_NM < c < KERNEL_LIMIT_NM for c in p):
            return None  # outside the supported coordinate range: ignore rather than fail the read
        return p

    # -- stack-up

    def stackup(self, root: list[Node]) -> StackUp:
        general = find(root, "general")
        thick = arg(find(general, "thickness")) if general else None
        setup = find(root, "setup")
        su = find(setup, "stackup") if setup else None
        layers: list[StackLayer] = []
        usages: dict[str, str] = {}
        for n in lists(find(root, "layers") or []):
            a = [x for x in n if isinstance(x, str)]
            if len(a) >= 3 and a[1].endswith(".Cu") and a[2] in ("signal", "power", "mixed", "jumper"):
                usages[str(a[1])] = str(a[2])
        if su is not None:
            kinds = {
                "top solder mask": "soldermask",
                "bottom solder mask": "soldermask",
                "top silk screen": "silkscreen",
                "bottom silk screen": "silkscreen",
                "top solder paste": "solderpaste",
                "bottom solder paste": "solderpaste",
            }
            for ln in lists(su, "layer"):
                name = str(arg(ln) or "")
                ty = str(arg(find(ln, "type")) or "")
                t = arg(find(ln, "thickness"))
                eps = arg(find(ln, "epsilon_r"))
                layers.append(
                    StackLayer(
                        name,
                        kinds.get(ty.lower(), ty.lower()),
                        _nm(t) if t else None,
                        _opt(arg(find(ln, "material"))),
                        _round_nm(Decimal(eps) * 1000) if eps else None,
                        usages.get(name) if ty.lower() == "copper" else None,
                    )
                )
        else:
            names: list[tuple[int, str]] = []
            lay_node = find(root, "layers")
            for n in lists(lay_node) if lay_node else []:
                a = [x for x in n if isinstance(x, str)]
                if len(a) >= 2 and a[1].endswith(".Cu"):
                    names.append((int(a[0]) if a[0].isdigit() else 0, str(a[1])))
            if not names:
                names = [(0, "F.Cu"), (2, "B.Cu")]

            def order(item: tuple[int, str]) -> tuple[int, int]:
                return (-1, 0) if item[1] == "F.Cu" else (1 << 30, 0) if item[1] == "B.Cu" else (item[0], 0)

            layers = [StackLayer(n, "copper", usage=usages.get(n)) for _, n in sorted(names, key=order)]
        if thick:
            total = _nm(thick)
        else:
            total = sum(layer.thickness or 0 for layer in layers)
        if total <= 0:
            self.warn("thickness_default", "board thickness not in the file; 1.6 mm assumed")
            total = _DEFAULT_THICKNESS_NM
        return StackUp(tuple(layers), total, from_file=su is not None)


def _opt(v: str | None) -> str | None:
    return str(v) if v else None


def _nonneg_nm(v: object) -> int | None:
    """Length token in mm to nm; None when absent, unparsable or negative."""
    if not isinstance(v, str):
        return None
    try:
        n = _nm(v)
    except ValueError:
        return None
    return n if n >= 0 else None


def _yes_no(node: list[Node] | None) -> bool | None:
    """``(token yes)`` / ``(token no)`` to bool; None when the token is absent or odd."""
    v = arg(node) if node is not None else None
    return True if v == "yes" else False if v == "no" else None


def _front_back(node: list[Node] | None) -> tuple[bool, bool] | None:
    """``(token (front yes) (back no))`` to ``(front, back)``; None when the token is absent."""
    if node is None:
        return None
    return (_yes_no(find(node, "front")) is True, _yes_no(find(node, "back")) is True)


# --------------------------------------------------------------------------- entry points


def select_outline(polys: list[Polygon], anchors: list[Point], warn: Callable[[str, str], None]) -> Outline:
    """Pick the board region from Edge.Cuts rings by nesting depth (even-odd, as KiCad fills them).

    Depth 0 is material bounded by an outline, depth 1 a cut-out, depth 2 an island inside a cut-out.
    The model holds one outer ring with holes, so exactly one region is kept: the one holding the most
    footprint origins (ties: the shallower, then the larger). Its direct children are its holes. KiCad
    itself would treat a ring that contains every footprint as a cut-out; such a board is read with that
    ring as the outline and a warning, because lint against an outline that has no part on it says nothing.
    """
    if not polys:
        raise ReadError("no usable Edge.Cuts ring")
    order = sorted(range(len(polys)), key=lambda i: (-abs(_area2(polys[i].pts.tolist())), i))
    rings = [polys[i] for i in order]
    parent: list[int | None] = []
    for i, r in enumerate(rings):
        probe = (int(r.pts[0][0]), int(r.pts[0][1]))
        par = None
        for j in range(i - 1, -1, -1):  # smallest enclosing ring: larger rings come first
            if point_in(probe, rings[j]) > 0:
                par = j
                break
        parent.append(par)
    depth = [0] * len(rings)
    for i, par in enumerate(parent):
        depth[i] = 0 if par is None else depth[par] + 1
    children: list[list[int]] = [[] for _ in rings]
    for i, par in enumerate(parent):
        if par is not None:
            children[par].append(i)

    def held(i: int) -> int:
        n = 0
        for a in anchors:
            if point_in(a, rings[i]) >= 0 and not any(point_in(a, rings[c]) > 0 for c in children[i]):
                n += 1
        return n

    score = [held(i) for i in range(len(rings))]
    best = min(range(len(rings)), key=lambda i: (-score[i], depth[i], i))
    if score[best] == 0:
        best = 0
    kept = {best, *children[best]}
    if depth[best] % 2 == 1:
        warn(
            "outline_nested",
            f"{score[best]} footprints lie inside a ring KiCad treats as a cut-out; used as outline",
        )
    elif depth[best] > 0:
        warn(
            "outline_island",
            "footprints sit on an island inside a cut-out; the island is used as the outline",
        )
    if len(kept) < len(rings):
        warn(
            "outline_rings_dropped",
            f"{len(rings) - len(kept)} Edge.Cuts rings outside the chosen region ignored",
        )
    return Outline(rings[best], tuple(rings[c] for c in children[best]))


def parse_board(text: str) -> ReadResult:
    try:
        root = parse(text)
    except SExprError as exc:
        raise ReadError(f"not a KiCad board file: {exc}") from exc
    if head(root) != "kicad_pcb":
        raise ReadError("not a KiCad board file: expected (kicad_pcb ...)")
    ver = arg(find(root, "version"))
    if ver is None or not ver.isdigit():
        raise UnsupportedVersion("board file has no (version ...); KiCad 8.0 or newer is required")
    if int(ver) < MIN_VERSION:
        raise UnsupportedVersion(f"board file version {ver} is older than KiCad 8.0 ({MIN_VERSION})")

    rd = _Reader()
    setup = find(root, "setup")
    clearance = arg(find(setup, "pad_to_mask_clearance")) if setup is not None else None
    rd.mask_margin = _nonneg_nm(clearance) or 0
    fps: list[list[Node]] = []
    segs: list[list[Node]] = []
    arcs: list[list[Node]] = []
    vias: list[list[Node]] = []
    zones: list[list[Node]] = []
    edge: list[list[Node]] = []
    graphics: list[list[Node]] = []
    for c in root[1:]:
        if not isinstance(c, list) or not c:
            continue
        h = c[0]
        if h == "footprint":
            fps.append(c)
        elif h == "segment":
            segs.append(c)
        elif h == "arc":
            arcs.append(c)
        elif h == "via":
            vias.append(c)
        elif h == "zone":
            zones.append(c)
        elif h == "net":
            a = [x for x in c[1:] if isinstance(x, str)]
            if len(a) >= 2 and a[0].isdigit() and a[1]:
                rd.nets_by_num[int(a[0])] = str(a[1])
                rd.net_names.add(str(a[1]))
        elif isinstance(h, str) and h.startswith("gr_") and arg(find(c, "layer")) == "Edge.Cuts":
            edge.append(c)
        elif isinstance(h, str) and h.startswith("gr_"):
            graphics.append(c)
            if h not in _TOP_KNOWN:
                rd.unknown[f"board.{h}"] += 1
        elif h not in _TOP_KNOWN:
            rd.unknown[f"board.{h}"] += 1

    # origin: Edge.Cuts bounding box centre snapped to whole mm, else footprint-position bounding box
    rings, tabs = rd.outline(edge, fps)
    if rings:
        xs = [p[0] for r in rings for p in r]
        ys = [p[1] for r in rings for p in r]
    else:
        pos = [rd.pt(find(f, "at")) for f in fps]
        xs = [p[0] for p in pos if p]
        ys = [p[1] for p in pos if p]
    if xs:
        rd.ox = div_round(min(xs) + max(xs), 2_000_000) * 1_000_000
        rd.oy = div_round(min(ys) + max(ys), 2_000_000) * 1_000_000

    try:
        if rings:
            polys = [rd.polygon_local(r) for r in rings]
            anchors = [(p[0] - rd.ox, p[1] - rd.oy) for p in (rd.pt(find(f, "at")) for f in fps) if p]
            outline = select_outline([p for p in polys if p is not None], anchors, rd.warn)
        else:
            rd.warn("outline_missing", "no Edge.Cuts outline; bounding box of footprint positions used")
            x0, x1 = (min(xs), max(xs)) if xs else (0, 0)
            y0, y1 = (min(ys), max(ys)) if ys else (0, 0)
            x1 = max(x1, x0 + 1_000_000)
            y1 = max(y1, y0 + 1_000_000)
            box = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            outline = Outline(rd.polygon_local(box))  # type: ignore[arg-type]

        built = [rd.footprint(f, tabs.get(k)) for k, f in enumerate(fps)]
        built.sort(key=lambda t: t[0].key)
        seen: dict[str, list[str]] = {}
        for fp, *_ in built:
            seen.setdefault(fp.key, []).append(fp.ref)
        dup = {k: v for k, v in seen.items() if len(v) > 1}
        if dup:
            raise DuplicateIdentity(
                "duplicate footprint identity: "
                + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(dup.items()))
            )
        for _, x, y, _r, _s, _l in built:
            rd.touch((x - rd.ox, y - rd.oy))
        tracks, arc_out, via_out = rd.routing(segs, arcs, vias)
        zone_out, areas = rd.zones(zones)
        stack = rd.stackup(root)
        nets = tuple(Net(n) for n in sorted(rd.net_names))
        static = BoardStatic(
            footprints=tuple(b[0] for b in built),
            nets=nets,
            stackup=stack,
            rule_areas=tuple(areas),
            origin=(rd.ox, rd.oy),
            grid_origin=rd.grid_origin(root),
            copper_art=tuple(
                sorted(
                    rd.art
                    + board_art(
                        graphics,
                        (rd.ox, rd.oy),
                        rd.art_net,
                        arc_points=_arc_points,
                        circle_points=_circle_points,
                        hull=_convex_hull,
                    ),
                    key=repr,
                )
            ),
            local_clearances=tuple(sorted(rd.local_clearances, key=repr)),
        )
        placement = Placement(
            x=np.array([b[1] - rd.ox for b in built], dtype=np.int64),
            y=np.array([b[2] - rd.oy for b in built], dtype=np.int64),
            rot=np.array([b[3] for b in built], dtype=np.int64),
            side=np.array([b[4] for b in built], dtype=np.int8),
            locked=np.array([b[5] for b in built], dtype=np.bool_),
            outline=outline,
        )
        routing = Routing(tuple(tracks), tuple(arc_out), tuple(via_out), tuple(zone_out))
    except CoordinateBoundError as exc:
        raise BoardTooLarge(str(exc)) from exc
    if rd.maxabs >= KERNEL_LIMIT_NM:
        raise BoardTooLarge(f"coordinate {rd.maxabs} nm from the origin exceeds the kernel limit")
    if rd.degenerate:
        rd.warn("degenerate_polygon", f"{rd.degenerate} polygons with fewer than 3 distinct points skipped")
    if rd.unknown:
        names = sorted(rd.unknown)
        shown = ", ".join(names[:20]) + (", ..." if len(names) > 20 else "")
        rd.warn("unknown_tokens", f"{sum(rd.unknown.values())} unknown tokens ignored: {shown}")
    return ReadResult(static, placement, routing, tuple(rd.warnings))


def load_board(path: Path) -> ReadResult:
    """Read a board file and parse it. Never writes."""
    return parse_board(Path(path).read_text(encoding="utf-8"))
