"""HARD-PAD-SHORT: a plated through-hole pad overlaps a copper pad of another part on another net.

A plated hole carries copper on both outer layers, so a through-hole pad of one part shorts any pad of
another part it overlaps on either side: an SMD pad of a part on the other side of the board, or a pad of a
part on the same side. Courtyards do not catch the first case (a through-hole part usually has no courtyard
on its far side, and the courtyard rule compares parts on the same side only), nor parts without a courtyard
or pairs whose courtyard overlap is approved. Two pads are compared when they belong to different parts,
both are on a net and the nets differ, at least one is a plated through-hole pad, and both have copper on
the same outer layer. Copper is the pad's shape as KiCad draws it, with the part's rotation and side: rect,
rounded rect, circle and oval pads exactly (a rectangle, segment or point grown by the corner radius),
chamfered rect pads as their outline, a trapezoid as its bounding rectangle, a custom pad as its anchor
plus its polygon primitives. A pad pair is a short when the shortest move that separates the two pads is at
least ``min_penetration_mm``.

Not compared: pads of the same part (a net tie is drawn that way), pads on the same net, pads on no net
(they join the net they touch, which no rule reports), SMD pads against SMD pads (the courtyard rule's
case) and non-plated holes (a fabrication question, not a short).

One finding per pair of parts, listing every shorted pad pair (pins and nets). ``magnitude`` is the largest
of those shortest moves (nm): what clears the worst pad pair. ``measured`` is the summed overlap area of the
pad outlines (nm2, arcs drawn to about 1 um).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint.core.geometry import pad_copper_on_board
from copperlint.core.model import BoardStatic, PadKind, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm2_to_mm2, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    KeyKind,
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
from copperlint.rules.builtin._courtyard import (
    EMPTY_BIG,
    Piece,
    Rel,
    empty_box_arrays,
    groups_overlap,
    overlapping_rows,
    pad_copper_sides,
)
from copperlint.rules.builtin._pad_copper import Rounded, depth2, rounded_pad
from copperlint.rules.params import pair_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

NUDGE_MARGIN_NM = 1_000
HINT_PAIRS = 3
"""Pad pairs a hint names before it says how many more there are."""

Box = tuple[int, int, int, int]
Pair = tuple[int, int]
Term = tuple[int, int]
_SIDE_NAME: tuple[Side, Side] = ("top", "bottom")


def _meets(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _union(boxes: Sequence[Box]) -> Box | None:
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


@dataclass(frozen=True, slots=True)
class _PadRel:
    """One netted copper pad of a footprint for one rotation and side, around the footprint origin: its
    outline pieces (for the overlap area, and the depth of custom pads) and its grown core (doubled nm)."""

    pad: int
    """Index in ``Footprint.pads``."""
    net: int
    pth: bool
    sides: tuple[int, ...]
    rels: tuple[Rel, ...]
    box: Box
    rounded: Rounded | None


@dataclass(frozen=True, slots=True)
class _Pad:
    """A ``_PadRel`` on the board."""

    rel: _PadRel
    pieces: tuple[Piece, ...]
    box: Box
    ox: int
    oy: int


def _depth(p: _Pad, q: _Pad) -> int:
    """How deep two pads' copper overlaps (nm); 0 or less when they share no area."""
    a, b = p.rel.rounded, q.rel.rounded
    if a is not None and b is not None:
        return div_round(depth2(a, b, 2 * (q.ox - p.ox), 2 * (q.oy - p.oy)), 2)
    o = groups_overlap(p.pieces, q.pieces)  # a custom pad: its outline pieces
    return o.pen if o.area > 0 else 0


@dataclass(frozen=True, slots=True)
class _Placed:
    """The netted copper pads of one footprint on the board, per board side, with their boxes."""

    pads: tuple[tuple[_Pad, ...], tuple[_Pad, ...]]
    box: tuple[Box | None, Box | None]
    pth_box: tuple[Box | None, Box | None]
    """Box of the plated through-hole pads only, per side."""


_NONE = _Placed(((), ()), (None, None), (None, None))


class _PadCache:
    """Netted copper pads of every footprint row per ``(rot, side)``, built on first use. Memoisation only."""

    def __init__(self, static: BoardStatic, nets: Mapping[str, int]) -> None:
        self.static = static
        self.nets = nets
        self._rel: dict[tuple[int, int, int], tuple[_PadRel, ...]] = {}

    def rel(self, i: int, rot: int, side: int) -> tuple[_PadRel, ...]:
        key = (i, rot, side)
        hit = self._rel.get(key)
        if hit is None:
            out: list[_PadRel] = []
            for k, pad in enumerate(self.static.footprints[i].pads):
                if pad.net is None or pad.kind == PadKind.NPTH:
                    continue
                sides = pad_copper_sides(pad, side)
                if not sides:
                    continue
                rels = tuple(
                    Rel(np.asarray(p.pts, dtype=np.int64)) for p in pad_copper_on_board(pad, 0, 0, rot, side)
                )
                box = (
                    min(r.x0 for r in rels),
                    min(r.y0 for r in rels),
                    max(r.x1 for r in rels),
                    max(r.y1 for r in rels),
                )
                rounded = rounded_pad(pad, rot, side)
                out.append(_PadRel(k, self.nets[pad.net], pad.kind == PadKind.THT, sides, rels, box, rounded))
            hit = tuple(out)
            self._rel[key] = hit
        return hit

    def place(self, i: int, x: int, y: int, rot: int, side: int) -> _Placed:
        rels = self.rel(i, rot, side)
        if not rels:
            return _NONE
        per: tuple[list[_Pad], list[_Pad]] = ([], [])
        for pr in rels:
            b = pr.box
            pad = _Pad(
                pr, tuple(Piece(r, x, y) for r in pr.rels), (b[0] + x, b[1] + y, b[2] + x, b[3] + y), x, y
            )
            for s in pr.sides:
                per[s].append(pad)
        return _Placed(
            (tuple(per[0]), tuple(per[1])),
            (_union([p.box for p in per[0]]), _union([p.box for p in per[1]])),
            (
                _union([p.box for p in per[0] if p.rel.pth]),
                _union([p.box for p in per[1] if p.rel.pth]),
            ),
        )


@dataclass(frozen=True, slots=True)
class _Hit:
    """One shorted pad pair of a part pair: pad indices of the lower and the higher row."""

    pad_a: int
    pad_b: int
    pen: int
    sides: tuple[int, ...]
    box: Box
    """Where the two pads' boxes meet."""
    axis_x: bool
    sign: int
    """Way out for the lower row's pad: along x or y, in this direction (from the pad centres)."""


@dataclass(frozen=True)
class _Cfg:
    cache: _PadCache
    min_pen: int
    pth: tuple[bool, ...]
    """Rows with a netted plated through-hole pad."""


def _hit(p: _Pad, q: _Pad, pen: int, s: int) -> _Hit:
    pb, qb = p.box, q.box
    box = (max(pb[0], qb[0]), max(pb[1], qb[1]), min(pb[2], qb[2]), min(pb[3], qb[3]))
    dx = (pb[0] + pb[2]) - (qb[0] + qb[2])
    dy = (pb[1] + pb[3]) - (qb[1] + qb[3])
    axis_x = abs(dx) >= abs(dy)
    d = dx if axis_x else dy
    return _Hit(p.rel.pad, q.rel.pad, pen, (s,), box, axis_x, -1 if d < 0 else 1)


def _hits(cfg: _Cfg, a: _Placed, b: _Placed) -> list[tuple[_Hit, _Pad, _Pad]]:
    """The shorted pad pairs of two parts (``a`` the lower row) with their pads, sorted by pad indices."""
    found: dict[tuple[int, int], tuple[_Hit, _Pad, _Pad]] = {}
    for s in (0, 1):
        ba, bb = a.box[s], b.box[s]
        if ba is None or bb is None or not _meets(ba, bb):
            continue
        pa = [p for p in a.pads[s] if _meets(p.box, bb)]
        pb = [q for q in b.pads[s] if _meets(q.box, ba)]
        for p in pa:
            for q in pb:
                if p.rel.net == q.rel.net or not (p.rel.pth or q.rel.pth) or not _meets(p.box, q.box):
                    continue
                key = (p.rel.pad, q.rel.pad)
                prev = found.get(key)
                if prev is not None:  # two plated pads meet on both sides: one short
                    h = prev[0]
                    found[key] = (replace(h, sides=(*h.sides, s)), p, q)
                    continue
                pen = _depth(p, q)
                if pen > 0 and pen >= cfg.min_pen:
                    found[key] = (_hit(p, q, pen, s), p, q)
    return [found[k] for k in sorted(found)]


def _term(cfg: _Cfg, a: _Placed, b: _Placed) -> Term:
    hits = _hits(cfg, a, b)
    if not hits:
        return 0, 0
    return 1, max(h[0].pen for h in hits)


def _set_box(arr: NDArray[np.int64], s: int, row: int, box: Box | None) -> None:
    if box is None:
        arr[s, 0, row] = arr[s, 1, row] = EMPTY_BIG
        arr[s, 2, row] = arr[s, 3, row] = -EMPTY_BIG
    else:
        arr[s, 0, row], arr[s, 1, row], arr[s, 2, row], arr[s, 3, row] = box


@dataclass(frozen=True)
class _Boxes:
    """Row boxes per side for the candidate search: every netted pad, and the plated through-hole pads."""

    all: NDArray[np.int64]
    pth: NDArray[np.int64]

    @staticmethod
    def build(placed: Sequence[_Placed]) -> _Boxes:
        out = _Boxes(empty_box_arrays(len(placed)), empty_box_arrays(len(placed)))
        for r, p in enumerate(placed):
            out.set(r, p)
        return out

    def set(self, row: int, p: _Placed) -> None:
        for s in (0, 1):
            _set_box(self.all, s, row, p.box[s])
            _set_box(self.pth, s, row, p.pth_box[s])

    def with_rows(self, moved: Mapping[int, _Placed]) -> _Boxes:
        out = _Boxes(self.all.copy(), self.pth.copy())
        for r, p in moved.items():
            out.set(r, p)
        return out

    def candidates(self, cfg: _Cfg, row: int, p: _Placed) -> set[int]:
        """Rows that may share a short with ``row`` at ``p``: any row with netted copper near a plated
        hole of ``row``, and the rows with a plated hole near any netted pad of ``row``."""
        out: set[int] = set()
        for s in (0, 1):
            box = p.box[s]
            if box is None:
                continue
            out.update(overlapping_rows(self.pth, s, box).tolist())
            pbox = p.pth_box[s]
            if cfg.pth[row] and pbox is not None:
                out.update(overlapping_rows(self.all, s, pbox).tolist())
        out.discard(row)
        return out


def _terms_for(
    boxes: _Boxes,
    moved: Mapping[int, _Placed],
    lookup: Sequence[_Placed],
    exempt: frozenset[Pair],
    cfg: _Cfg,
) -> dict[Pair, Term]:
    """Non-zero pair terms of the rows in ``moved`` against every other row (pairs of two moved rows once).
    ``boxes`` already holds the new boxes of the moved rows."""
    out: dict[Pair, Term] = {}
    for r, p in moved.items():
        if p.box == (None, None):
            continue
        for j in boxes.candidates(cfg, r, p):
            if j in moved and j < r:
                continue
            pair = (r, j) if r < j else (j, r)
            if pair in exempt:
                continue
            q = moved.get(j) or lookup[j]
            t = _term(cfg, p, q) if r < j else _term(cfg, q, p)
            if t[0]:
                out[pair] = t
    return out


def _adjacency(terms: Mapping[Pair, Term]) -> dict[int, dict[int, Term]]:
    adj: dict[int, dict[int, Term]] = {}
    for (i, j), t in terms.items():
        adj.setdefault(i, {})[j] = t
        adj.setdefault(j, {})[i] = t
    return adj


@dataclass(frozen=True)
class _State(RuleState):
    cfg: _Cfg
    keys: tuple[str, ...]
    refs: tuple[str, ...]
    locked: tuple[bool, ...]
    placed: tuple[_Placed, ...]
    boxes: _Boxes
    adj: Mapping[int, Mapping[int, Term]]
    exempt: frozenset[Pair]


_KEYS: frozenset[KeyKind] = frozenset({"pair", "part"})

PARAMS: Mapping[str, Param] = {
    "exempt": Param(
        False,
        "none",
        "instance only: the two parts (or every pair of the part) are meant to share copper, e.g. two "
        "footprints drawn as one net tie; set by a limits entry",
        keys=_KEYS,
        board=False,
    ),
    "min_penetration_mm": Param(
        0.001,
        "mm",
        "(heuristic) pad outlines are rounded to 1 nm after rotation and arcs are drawn to about 1 um, so "
        "pads that only touch can overlap by a few nm; anything deeper is copper on copper",
        minimum=0.0,
        stricter="lower",
    ),
}


class HardPadShort:
    id = "HARD-PAD-SHORT"
    tier: Tier = "HARD"
    version = 1
    default_priority: Priority | None = None
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    # ------------------------------------------------------------------ state

    @staticmethod
    def _exempt(static: BoardStatic, ctx: RuleContext) -> frozenset[Pair]:
        """Pairs an approved per-instance ``exempt`` names (only the parts and pairs some override names are
        looked up, so the cost does not grow with the square of the board)."""
        fps = static.footprints
        parts: set[int] = set()
        pairs: set[Pair] = set()
        index = ctx.overrides
        if index is not None:
            for rule, param, key in index.table:
                if rule != HardPadShort.id or param != "exempt":
                    continue
                if key.kind == "part":
                    row = static.index.get(key.value)
                    if row is not None:
                        parts.add(row)
                elif key.kind == "pair":
                    ends = [static.index.get(v.partition("#")[0]) for v in key.value.split("|")]
                    if len(ends) == 2 and ends[0] is not None and ends[1] is not None and ends[0] != ends[1]:
                        pairs.add((min(ends[0], ends[1]), max(ends[0], ends[1])))
        for r in parts:
            pairs.update((min(r, j), max(r, j)) for j in range(len(fps)) if j != r)
        out: set[Pair] = set()
        for i, j in sorted(pairs):
            keys = (pair_key(part_key(fps[i]), part_key(fps[j])), part_key(fps[i]), part_key(fps[j]))
            if ctx.limit_for("exempt", PARAMS, keys).value is True:
                out.add((i, j))
        return frozenset(out)

    @staticmethod
    def _cfg(static: BoardStatic, ctx: RuleContext) -> _Cfg:
        names = sorted({p.net for fp in static.footprints for p in fp.pads if p.net is not None})
        cache = _PadCache(static, {n: k for k, n in enumerate(names)})
        pth = tuple(
            any(p.kind == PadKind.THT and p.net is not None for p in fp.pads) for fp in static.footprints
        )
        return _Cfg(cache, mm_to_nm(float(ctx.param("min_penetration_mm", PARAMS))), pth)

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        ctx = with_overrides(ctx, static, intent, PARAMS)
        cfg = self._cfg(static, ctx)
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        placed = tuple(cfg.cache.place(i, xs[i], ys[i], rots[i], sides[i]) for i in range(len(xs)))
        boxes = _Boxes.build(placed)
        exempt = self._exempt(static, ctx) if any(cfg.pth) else frozenset[Pair]()
        terms = _terms_for(boxes, dict(enumerate(placed)), placed, exempt, cfg) if any(cfg.pth) else {}
        return _State(
            cfg,
            tuple(fp.key for fp in static.footprints),
            tuple(fp.ref for fp in static.footprints),
            tuple(bool(v) for v in placement.locked.tolist()),
            placed,
            boxes,
            _adjacency(terms),
            exempt,
        )

    # ------------------------------------------------------------------ full evaluation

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
        fps = static.footprints
        out: list[Violation] = []
        for i in sorted(st.adj):
            for j in sorted(k for k in st.adj[i] if k > i):
                found = _hits(st.cfg, st.placed[i], st.placed[j])
                hits = [h for h, _p, _q in found]
                area = sum(groups_overlap(p.pieces, q.pieces).area for _h, p, q in found)
                pads_i, pads_j = fps[i].pads, fps[j].pads
                shorts = [
                    (
                        f"{st.refs[i]}.{pads_i[h.pad_a].number}",
                        pads_i[h.pad_a].net or "",
                        f"{st.refs[j]}.{pads_j[h.pad_b].number}",
                        pads_j[h.pad_b].net or "",
                    )
                    for h in hits
                ]
                sides = sorted({s for h in hits for s in h.sides})
                side: Side = _SIDE_NAME[sides[0]] if len(sides) == 1 else "both"
                x0 = min(h.box[0] for h in hits)
                y0 = min(h.box[1] for h in hits)
                x1 = max(h.box[2] for h in hits)
                y1 = max(h.box[3] for h in hits)
                worst = max(hits, key=lambda h: h.pen)  # first of the deepest: hits are in pad order
                out.append(
                    Violation(
                        self.id,
                        (st.keys[i], st.keys[j]),
                        (st.refs[i], st.refs[j]),
                        "pads",
                        area,
                        0,
                        "mm2",
                        (div_round(x0 + x1, 2), div_round(y0 + y1, 2)),
                        magnitude=worst.pen,
                        side=side,
                        nets=tuple(sorted({n for s in shorts for n in (s[1], s[3])})),
                        pins=tuple(sorted({p for s in shorts for p in (s[0], s[2])})),
                        extra={"shorts": [list(s) for s in shorts], **self._fix_for(st, i, j, worst)},
                    )
                )
        return out

    @staticmethod
    def _fix_for(st: _State, i: int, j: int, worst: _Hit) -> dict[str, Any]:
        a_wins = st.locked[j] and not st.locked[i]
        step = worst.pen + NUDGE_MARGIN_NM
        sign = worst.sign if a_wins else -worst.sign
        dx, dy = (sign * step, 0) if worst.axis_x else (0, sign * step)
        return {
            "nudge_ref": st.refs[i] if a_wins else st.refs[j],
            "dx": dx,
            "dy": dy,
            "both_locked": st.locked[i] and st.locked[j],
        }

    def row_findings(self, state: RuleState, placement: Placement, rows: Collection[int]) -> list[RowFinding]:
        """The reported pairs with a row of ``rows`` (``LocalRule``): a pair is decided by its two poses."""
        assert isinstance(state, _State)
        pairs: set[Pair] = set()
        for r in rows:
            for j in state.adj.get(r, {}):
                pairs.add((r, j) if r < j else (j, r))
        return [
            RowFinding((i, j), (state.keys[i], state.keys[j]), state.adj[i][j][1]) for i, j in sorted(pairs)
        ]

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the parts with a pad on a net; one fires when it is in a shorted pair."""
        checked = sum(1 for fp in static.footprints if any(p.net is not None for p in fp.pads))
        return checked, len({k for v in violations for k in v.ids})

    # ------------------------------------------------------------------ search face

    def _moved(self, state: _State, move: Move) -> tuple[dict[int, _Placed], _Boxes]:
        moved = {
            r: state.cfg.cache.place(r, x, y, rot, sd)
            for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        if len(moved) == 1:
            return moved, state.boxes  # the moved row's own old box is left out of its candidates
        return moved, state.boxes.with_rows(moved)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        if not any(state.cfg.pth):
            return Delta()
        rows = set(move.rows)
        old_c = old_m = 0
        for r in move.rows:
            for j, (c, m) in state.adj.get(r, {}).items():
                if j in rows and j < r:
                    continue
                old_c += c
                old_m += m
        moved, boxes = self._moved(state, move)
        new = _terms_for(boxes, moved, state.placed, state.exempt, state.cfg)
        return Delta(sum(t[0] for t in new.values()) - old_c, sum(t[1] for t in new.values()) - old_m, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
        if not any(state.cfg.pth):
            return state
        moved, boxes = self._moved(state, move)
        new = _terms_for(boxes, moved, state.placed, state.exempt, state.cfg)
        adj: dict[int, Mapping[int, Term]] = dict(state.adj)
        for r in move.rows:
            for j in list(adj.get(r, {})):
                if j not in moved:
                    inner = dict(adj[j])
                    del inner[r]
                    if inner:
                        adj[j] = inner
                    else:
                        del adj[j]
            adj.pop(r, None)
        for (i, j), t in new.items():
            for a, b in ((i, j), (j, i)):
                inner = dict(adj.get(a, {}))
                inner[b] = t
                adj[a] = inner
        placed = list(state.placed)
        for r, p in moved.items():
            placed[r] = p
        return _State(
            state.cfg,
            state.keys,
            state.refs,
            state.locked,
            tuple(placed),
            boxes if len(moved) > 1 else state.boxes.with_rows(moved),
            adj,
            state.exempt,
        )

    # ------------------------------------------------------------------ report text

    def hint(self, v: Violation) -> str:
        shorts: list[list[str]] = [list(s) for s in v.extra.get("shorts", ())]
        named = "; ".join(f"{a} ({na}) touches {b} ({nb})" for a, na, b, nb in shorts[:HINT_PAIRS])
        more = f" and {len(shorts) - HINT_PAIRS} more pad pairs" if len(shorts) > HINT_PAIRS else ""
        where = "both sides" if v.side == "both" else f"the {v.side} side"
        text = (
            f"Pad copper of {v.refs[0]} and {v.refs[1]} overlaps on {where}, shorting nets: {named}{more}. "
            "A plated hole carries copper on both sides; move one part by at least "
            f"{nm_to_mm(v.magnitude or 0):g} mm ({nm2_to_mm2(v.measured):g} mm² of copper overlaps)."
        )
        if v.extra.get("both_locked"):
            text += " Both parts are locked."
        return text

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if not v.extra or v.extra.get("both_locked"):
            return []
        ref, dx, dy = v.extra["nudge_ref"], v.extra["dx"], v.extra["dy"]
        return [
            FixAction("nudge", {"ref": ref, "dx_mm": nm_to_mm(dx), "dy_mm": nm_to_mm(dy)}),
            FixAction("legalise", {"ref": ref}),
        ]


REGISTRY.register(HardPadShort())
