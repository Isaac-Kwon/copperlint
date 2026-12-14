"""HARD-OUTLINE: pad copper of a footprint crosses the board edge or comes closer than the allowed inset.

A footprint without any copper pad is judged by its non-plated holes, without holes by its mount-side
courtyard (discriminators ``hole`` and ``body``); one with neither is not checked.

Every copper pad (its outline, so a round pad's box corners do not count; non-plated holes carry no copper)
is checked against the outline region, cut-outs counting as outside. The courtyard of a part with copper or
holes that only overhangs the edge is not a hard finding: the soft rule EDGE-COURTYARD reports it. An approved
anchor with an overhang allowance lets its part's pads extend that far beyond the edge. Pads inside a part's
own edge tab (a card-edge connector's fingers) are not checked: they sit on the board material the tab adds,
and HARD-EDGE-TAB puts the tab on the edge.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from copperlint.core.geometry import outside_distance, penetration, point_in
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    Limit,
    Move,
    Param,
    Priority,
    RowFinding,
    RuleContext,
    RuleState,
    Side,
    Tier,
    Violation,
)
from copperlint.rules.builtin._courtyard import Piece, ShapeCache, group_box
from copperlint.rules.builtin._edge_tab import tab_region
from copperlint.rules.builtin._intent import approved, resolve_token
from copperlint.rules.builtin._outline import (
    OutlineIndex,
    Pt,
    nearest_on_rings,
    ring_boundary_gap,
    round_sqrt,
)
from copperlint.rules.builtin._parts import copper_pieces, copperless_pieces
from copperlint.rules.params import part_key, with_overrides
from copperlint.rules.registry import REGISTRY

FIX_MARGIN_NM = 1_000


@dataclass(frozen=True, slots=True)
class _Eval:
    m: int
    measured: int
    limit: int
    outside: bool


def anchor_overhangs(static: BoardStatic, intent: Mapping[str, Any]) -> dict[int, int]:
    """Row -> allowed overhang (nm) from approved anchors that name a part; the largest if repeated."""
    out: dict[int, int] = {}
    for entry in approved(intent, "anchors"):
        token = entry.get("component")
        if not isinstance(token, str):
            continue
        row = resolve_token(static, intent, token)
        if row is None:
            continue
        ov = entry.get("overhang_mm", 0)
        nm = mm_to_nm(ov) if isinstance(ov, (int, float)) and not isinstance(ov, bool) else 0
        out[row] = max(out.get(row, 0), nm)
    return out


def outline_pieces(cache: ShapeCache, row: int, x: int, y: int, rot: int, side: int) -> tuple[Piece, ...]:
    """The pieces this rule checks: every copper pad except those inside the part's own edge tab; for a part
    without copper, what ``copperless_pieces`` gives."""
    return checked_pieces(cache, row, x, y, rot, side)[1]


def checked_pieces(
    cache: ShapeCache, row: int, x: int, y: int, rot: int, side: int
) -> tuple[str, tuple[Piece, ...]]:
    """``outline_pieces`` with what they are: ``cy`` (copper), ``hole`` or ``body``."""
    pieces = copper_pieces(cache, row, x, y, rot, side)
    if not pieces:
        return copperless_pieces(cache, row, x, y, rot, side)
    fp = cache.static.footprints[row]
    if fp.edge_tab is None:
        return "cy", pieces
    region = tab_region(fp, x, y, rot, side)
    if region is None:
        return "cy", pieces
    return "cy", tuple(pc for pc in pieces if not all(point_in(v, region) >= 0 for v in _ring(pc)))


def off_board_rows(static: BoardStatic, placement: Placement, rows: Collection[int]) -> set[int]:
    """The rows of ``rows`` whose checked pieces are wholly or partly outside the board."""
    if len(placement.outline.outer.pts) < 3:
        return set()
    cache = ShapeCache(static)
    idx = OutlineIndex(placement.outline)
    out: set[int] = set()
    for r in rows:
        kind, pieces = checked_pieces(
            cache, r, int(placement.x[r]), int(placement.y[r]), int(placement.rot[r]), int(placement.side[r])
        )
        if outside_extent(idx, pieces, enclosed_holes=kind != "body") > 0:
            out.add(r)
    return out


def evaluate(
    idx: OutlineIndex, pieces: Sequence[Piece], e: int, a: int, *, enclosed_holes: bool = True
) -> _Eval | None:
    """Shortfall of one footprint's checked ``pieces``, or ``None`` when it is legal (or has none)."""
    box = group_box(pieces)
    if box is None:
        return None
    if idx.clear_of_edges(box, (pieces[0].x0, pieces[0].y0), e):
        return None
    o = outside_extent(idx, pieces, enclosed_holes=enclosed_holes)
    if o > 0:
        m = max(0, o - a) if a > 0 else o + e
        return _Eval(m, o, a if a > 0 else e, True) if m > 0 else None
    if a > 0 or e <= 0:
        return None
    gaps = [g for pc in pieces if (g := ring_boundary_gap(idx, _ring(pc), e)) is not None]
    if not gaps:
        return None
    c = min(gaps)
    return _Eval(e - c, c, e, False)


def outside_extent(idx: OutlineIndex, pieces: Sequence[Piece], *, enclosed_holes: bool = True) -> int:
    """Deepest distance (nm) any of ``pieces`` reaches outside the outline region; 0 when all are inside.

    A piece that swallows a whole cut-out also counts (``enclosed_holes``): copper cannot cover a slot, but
    a courtyard may (a buzzer or a microphone over its sound hole).
    """
    o = 0
    for pc in pieces:
        poly = pc.poly()
        o = max(o, outside_distance(poly, idx.outline))
        for hole in idx.outline.holes if enclosed_holes else ():
            if any(point_in((int(x), int(y)), poly) == 1 for x, y in hole.pts.tolist()):
                o = max(o, penetration(poly, hole))
    return o


def _term(
    cache: ShapeCache,
    idx: OutlineIndex,
    row: int,
    pose: tuple[int, int, int, int],
    e: int,
    a: int,
) -> int:
    kind, pieces = checked_pieces(cache, row, *pose)
    ev = evaluate(idx, pieces, e, a, enclosed_holes=kind != "body")
    return ev.m if ev else 0


def _ring(pc: Piece) -> list[Pt]:
    return [(int(x) + pc.ox, int(y) + pc.oy) for x, y in pc.rel.pts.tolist()]


def _in_region(idx: OutlineIndex, p: Pt) -> bool:
    out = idx.outline
    if point_in(p, out.outer) < 0:
        return False
    return all(point_in(p, h) <= 0 for h in out.holes)


@dataclass(frozen=True)
class _State(RuleState):
    cache: ShapeCache
    idx: OutlineIndex
    e: tuple[int, ...]
    """Inset (nm) per footprint row."""
    refs: tuple[Limit, ...]
    """Where each row's inset came from."""
    overhang: tuple[int, ...]
    terms: tuple[int, ...]


def _side_name(cache: ShapeCache, row: int, side: int, kind: str) -> Side:
    """Board sides the checked pieces of ``row`` reach (through-hole pads and holes reach both)."""
    if kind == "hole":
        return "both"
    sides: set[int] = set()
    for pad_sides, _ in cache.pads(row, 0, 0, 0, side):
        sides.update(pad_sides)
    if len(sides) == 2:
        return "both"
    return "bottom" if sides == {1} else "top"


class HardOutline:
    id = "HARD-OUTLINE"
    tier: Tier = "HARD"
    version = 1
    default_priority: Priority | None = None
    params: Mapping[str, Param] = {
        "edge_inset_mm": Param(
            0,
            "mm",
            "provisional default: copper to the edge distance is the fab's (kicad-cli DRC); this rule only "
            "asks that no pad leaves the board",
            minimum=0.0,
            keys=frozenset({"part"}),
            stricter="higher",
        ),
    }
    needs: frozenset[str] = frozenset()

    def _insets(self, ctx: RuleContext, static: BoardStatic) -> tuple[tuple[int, ...], tuple[Limit, ...]]:
        """Courtyard-to-edge inset in nm of every footprint row (``edge_inset_mm``, per part)."""
        refs = tuple(ctx.limit_for("edge_inset_mm", self.params, (part_key(fp),)) for fp in static.footprints)
        return tuple(mm_to_nm(float(r.value)) for r in refs), refs

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        cache = ShapeCache(static)
        idx = OutlineIndex(placement.outline)
        ov = anchor_overhangs(static, intent)
        ctx = with_overrides(ctx, static, intent, self.params)
        inset, refs = self._insets(ctx, static)
        n = len(static.footprints)
        overhang = tuple(ov.get(i, 0) for i in range(n))
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        terms = [
            _term(cache, idx, i, (xs[i], ys[i], rots[i], sides[i]), inset[i], overhang[i]) for i in range(n)
        ]
        return _State(cache, idx, inset, refs, overhang, tuple(terms))

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        out: list[Violation] = []
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        for i, fp in enumerate(static.footprints):
            if st.terms[i] <= 0:
                continue
            kind, pieces = checked_pieces(st.cache, i, xs[i], ys[i], rots[i], sides[i])
            ev = evaluate(st.idx, pieces, st.e[i], st.overhang[i], enclosed_holes=kind != "body")
            assert ev is not None
            at, fix = self._locate(st.idx, pieces, ev, fp.ref, st.overhang[i] > 0, bool(placement.locked[i]))
            out.append(
                Violation(
                    self.id,
                    (fp.key,),
                    (fp.ref,),
                    kind,
                    ev.measured,
                    ev.limit,
                    "mm",
                    at,
                    magnitude=ev.m,
                    side=_side_name(st.cache, i, sides[i], kind),
                    extra=fix,
                    limit_ref=st.refs[i] if st.overhang[i] <= 0 else None,
                )
            )
        return out

    def row_findings(self, state: RuleState, placement: Placement, rows: Collection[int]) -> list[RowFinding]:
        """``LocalRule``: one finding per row, decided by its own pose."""
        assert isinstance(state, _State)
        fps = state.cache.static.footprints
        return [
            RowFinding((i,), (fps[i].key,), state.terms[i]) for i in sorted(set(rows)) if state.terms[i] > 0
        ]

    def _locate(
        self, idx: OutlineIndex, pieces: Sequence[Piece], ev: _Eval, ref: str, anchored: bool, locked: bool
    ) -> tuple[Pt, dict[str, Any]]:
        """The vertex that realises the measure, and the inward fix vector from it."""
        verts = [(int(x) + pc.ox, int(y) + pc.oy) for pc in pieces for x, y in pc.rel.pts.tolist()]
        best: tuple[Fraction, Pt, tuple[Fraction, Fraction]] | None = None
        for v in verts:
            if ev.outside == _in_region(idx, v):
                continue
            near = nearest_on_rings(v, idx.rings)
            assert near is not None
            d2, q = near
            better = best is None or (d2 > best[0] if ev.outside else d2 < best[0])
            if better:
                best = (d2, v, q)
        if best is None:
            box = group_box(pieces)
            assert box is not None
            centre = (div_round(box[0] + box[2], 2), div_round(box[1] + box[3], 2))
            near = nearest_on_rings(centre, idx.rings)
            assert near is not None
            best = (near[0], centre, near[1])
        d2, at, q = best
        norm = round_sqrt(d2)
        dx, dy = (0, 0)
        if norm > 0:
            sign = 1 if ev.outside else -1  # outside: toward the boundary point; inside: away from it
            length = ev.m + FIX_MARGIN_NM
            fx = sign * (q[0] - at[0]) * length / norm
            fy = sign * (q[1] - at[1]) * length / norm
            dx = div_round(fx.numerator, fx.denominator)
            dy = div_round(fy.numerator, fy.denominator)
        fix = {"ref": ref, "dx": dx, "dy": dy, "outside": ev.outside, "anchored": anchored, "locked": locked}
        return at, fix

    # ------------------------------------------------------------------ search face

    def _new_terms(self, st: _State, move: Move) -> list[int]:
        return [
            _term(st.cache, st.idx, r, (x, y, rot, sd), st.e[r], st.overhang[r])
            for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        ]

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        count = mag = 0
        for r, new in zip(move.rows, self._new_terms(state, move), strict=True):
            old = state.terms[r]
            count += (new > 0) - (old > 0)
            mag += new - old
        return Delta(count, mag, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        terms = list(state.terms)
        for r, new in zip(move.rows, self._new_terms(state, move), strict=True):
            terms[r] = new
        return _State(state.cache, state.idx, state.e, state.refs, state.overhang, tuple(terms))

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the parts with a pad, hole or mount-side courtyard; each is one check against the
        outline."""
        checked = sum(1 for fp in static.footprints if fp.pads or fp.courtyard_mount)
        return checked, len(violations)

    # ------------------------------------------------------------------ report text

    def hint(self, v: Violation) -> str:
        fix = v.extra
        ref = v.refs[0]
        measured = f"{nm_to_mm(v.measured):g}"
        limit = f"{nm_to_mm(v.limit or 0):g}"
        what = {"hole": "hole", "body": "courtyard"}.get(v.discriminator, "pad copper")
        if fix and not fix["outside"]:
            text = f"{ref} {what} is {measured} mm from the edge; needs {limit} mm."
        else:
            text = f"{ref} {what} extends {measured} mm beyond the board edge"
            if fix and fix["anchored"]:
                text += f" (allowed overhang {limit} mm)"
            text += "."
        if fix and fix["locked"]:
            text += " (locked)"
        return text

    def fix_actions(self, v: Violation) -> list[FixAction]:
        fix = v.extra
        if not fix or fix["locked"] or (fix["dx"] == 0 and fix["dy"] == 0):
            return []
        dx, dy = fix["dx"], fix["dy"]
        if fix["anchored"]:
            # The inward vector points away from the edge the part belongs to.
            if abs(dx) >= abs(dy):
                side = "W" if dx > 0 else "E"
            else:
                side = "N" if dy > 0 else "S"
            return [FixAction("snap_to_edge", {"ref": fix["ref"], "side": side})]
        return [FixAction("move_inward", {"ref": fix["ref"], "dx_mm": nm_to_mm(dx), "dy_mm": nm_to_mm(dy)})]


REGISTRY.register(HardOutline())
