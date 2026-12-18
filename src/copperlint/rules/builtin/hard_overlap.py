"""HARD-OVERLAP: courtyards of two footprints intersect on the same board side.

Every footprint with a courtyard takes part, do-not-populate parts included, except markers (mechanical
parts, fiducials, unnamed ``REF**`` placeholders, parts with no pad on a net) unless ``exempt_markers`` is
off. A mounting hole is never such a marker: its courtyard (screw head, washer, standoff) is an obstacle for
every other courtyard on the side, without the through-hole or stacked relaxations; two mounting holes on
each other are not reported (listed as unknowns). A marker hole whose courtyard does not contain the hole has
no known clearance: it is listed as unknown (``courtyard_detached``) and not checked.
A pair whose deepest penetration is below ``min_penetration_mm`` is courtyard-grid noise and is not
reported; two through-hole parts need ``min_penetration_tht_mm`` (their courtyards carry the library margin
of both bodies). A through-hole body that stands over free board area (pads at its rim: a socketed module,
a toroid, a potentiometer) may have a much smaller part under it: such a pair is a height question, not a
footprint collision, unless the small part's courtyard covers a pad of the big one; a shield frame
(a footprint of a shielding library, courtyard around the shielded region) is read the same way. These pairs
are listed as unknowns. A footprint with pads and no courtyard on either side takes a stand-in courtyard:
one rectangle per pad (see ``stand_in_courtyard``; a heuristic, the pads stand in for the body). A pair where
exactly one side is a stand-in is reported from ``min_penetration_stand_in_mm`` (the other part's courtyard
carries the library margin); two stand-ins use ``min_penetration_mm``; the through-hole allowance does not
apply when either part is a stand-in. A footprint with neither courtyard nor pads is listed as unknown and
not checked.
``measured`` is the summed overlap area (nm2) on one side, ``magnitude`` the largest penetration depth (nm).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import div_round, mm_to_nm, nm2_to_mm2, nm_to_mm
from copperlint.rules.base import (
    Delta,
    FixAction,
    KeyKind,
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
from copperlint.rules.builtin._canopy import free_span, is_through_hole
from copperlint.rules.builtin._courtyard import (
    NO_OVERLAP,
    Placed,
    ShapeCache,
    SideOverlap,
    courtyard_area,
    courtyard_missing,
    empty_box_arrays,
    group_box,
    groups_overlap,
    has_courtyard,
    is_stand_in,
    overlapping_rows,
    set_row_boxes,
)
from copperlint.rules.builtin._parts import (
    fact_roles,
    has_nets,
    is_courtyard_detached,
    is_mounting_hole,
    is_overlap_exempt,
)
from copperlint.rules.params import pair_key, part_key, with_overrides
from copperlint.rules.registry import REGISTRY

NUDGE_MARGIN_NM = 1_000
_SIDE_NAME: tuple[Side, Side] = ("top", "bottom")

Term = tuple[int, int]
Adjacency = Mapping[int, Mapping[int, Term]]
Pair = tuple[int, int]


@dataclass(frozen=True, slots=True)
class _Pen:
    """The deepest penetration (nm) below which an overlap is noise: the board value, and the pairs an
    approved per-instance value changes."""

    default: int
    ref: Limit
    over: Mapping[Pair, int]
    refs: Mapping[Pair, Limit]

    def of(self, pair: Pair) -> int:
        return self.over.get(pair, self.default)

    def ref_of(self, pair: Pair) -> Limit:
        return self.refs.get(pair, self.ref)


@dataclass(frozen=True)
class _State(RuleState):
    cache: ShapeCache
    keys: tuple[str, ...]
    refs: tuple[str, ...]
    locked: tuple[bool, ...]
    placed: tuple[Placed, ...]
    boxes: NDArray[np.int64]
    adj: Adjacency
    exempt: frozenset[tuple[int, int]]
    cfg: _Cfg


@dataclass(frozen=True)
class _Cfg:
    """Pose-independent facts and limits the pair test needs."""

    cache: ShapeCache
    min_area: int
    min_pen: _Pen
    min_pen_tht: _Pen
    min_pen_si: _Pen
    standin: tuple[bool, ...]
    """Rows whose courtyard is the stand-in made of their pads."""
    tht: tuple[bool, ...]
    canopy: tuple[bool, ...]
    area: tuple[int, ...]
    """Courtyard area per row (nm2, both sides), for the canopy size ratio."""
    ratio_ppm: int
    skip: tuple[bool, ...]
    """Rows that never take part (markers)."""
    hole: tuple[bool, ...]
    """Mounting holes: no relaxation applies to them, and two of them are not a pair."""


def _covers_pad(cfg: _Cfg, owner: int, po: Placed, other: Placed, s: int) -> bool:
    """True when a courtyard of ``other`` on side ``s`` covers a pad box of ``owner``."""
    gb = other.side(s)
    for _sides, pc in cfg.cache.pads(owner, *po.pose):
        if groups_overlap(gb, (pc,)).area > 0:
            return True
    return False


def _stacked(cfg: _Cfg, i: int, a: Placed, j: int, b: Placed, s: int) -> bool:
    """One part stands over free area, the other is clearly smaller and clear of the first one's pads."""
    if cfg.hole[i] or cfg.hole[j]:
        return False
    for big, pb, small, ps in ((i, a, j, b), (j, b, i, a)):
        if (
            cfg.canopy[big]
            and cfg.area[small] * 1_000_000 <= cfg.area[big] * cfg.ratio_ppm
            and not _covers_pad(cfg, big, pb, ps, s)
        ):
            return True
    return False


def _pen_limit(cfg: _Cfg, pair: Pair) -> int:
    """Deepest penetration (nm) below which the pair is noise (not the through-hole allowance): the stand-in
    value when exactly one of the two is a stand-in, else the plain one."""
    base = cfg.min_pen.of(pair)
    if cfg.standin[pair[0]] != cfg.standin[pair[1]]:
        return max(base, cfg.min_pen_si.of(pair))
    return base


def _pen_ref(cfg: _Cfg, pair: Pair) -> Limit:
    if cfg.standin[pair[0]] != cfg.standin[pair[1]] and cfg.min_pen_si.of(pair) >= cfg.min_pen.of(pair):
        return cfg.min_pen_si.ref_of(pair)
    return cfg.min_pen.ref_of(pair)


def _pair_side(cfg: _Cfg, i: int, a: Placed, j: int, b: Placed, s: int) -> tuple[SideOverlap, str]:
    """Overlap on one side and its verdict: ``hard`` is reported; ``noise``, ``tht``, ``stacked`` are not."""
    ga, gb = a.side(s), b.side(s)
    if not ga or not gb:
        return NO_OVERLAP, "none"
    o = groups_overlap(ga, gb)
    if o.area <= cfg.min_area:
        return o, "none"
    pair = (i, j) if i < j else (j, i)
    if o.pen < _pen_limit(cfg, pair):
        return o, "noise"
    if (
        cfg.tht[i]
        and cfg.tht[j]
        and not (cfg.standin[i] or cfg.standin[j])
        and o.pen < cfg.min_pen_tht.of(pair)
    ):
        return o, "tht"
    if _stacked(cfg, i, a, j, b, s):
        return o, "stacked"
    return o, "hard"


def _pair_term(cfg: _Cfg, i: int, a: Placed, j: int, b: Placed) -> Term:
    count = 0
    mag = 0
    for s in (0, 1):
        o, verdict = _pair_side(cfg, i, a, j, b, s)
        if verdict == "hard":
            count += 1
            mag += o.pen
    return count, mag


def _terms_for(
    boxes: NDArray[np.int64],
    moved: Mapping[int, Placed],
    lookup: tuple[Placed, ...],
    exempt: frozenset[tuple[int, int]],
    cfg: _Cfg,
) -> dict[tuple[int, int], Term]:
    """Non-zero pair terms of the rows in ``moved`` against every other row (pairs between two moved rows
    once). ``boxes`` already holds the new boxes of the moved rows."""
    out: dict[tuple[int, int], Term] = {}
    for r, p in moved.items():
        if cfg.skip[r]:
            continue
        cand: set[int] = set()
        for s in (0, 1):
            gb = group_box(p.side(s))
            if gb is not None:
                cand.update(overlapping_rows(boxes, s, gb).tolist())
        cand.discard(r)
        for j in cand:
            if cfg.skip[j] or (j in moved and j < r) or (cfg.hole[r] and cfg.hole[j]):
                continue
            pair = (r, j) if r < j else (j, r)
            if pair in exempt:
                continue
            q = moved.get(j) or lookup[j]
            t = _pair_term(cfg, pair[0], p if r < j else q, pair[1], q if r < j else p)
            if t[0]:
                out[pair] = t
    return out


def _adjacency(terms: Mapping[tuple[int, int], Term]) -> dict[int, dict[int, Term]]:
    adj: dict[int, dict[int, Term]] = {}
    for (i, j), t in terms.items():
        adj.setdefault(i, {})[j] = t
        adj.setdefault(j, {})[i] = t
    return adj


_KEYS: frozenset[KeyKind] = frozenset({"pair", "part"})

PARAMS: Mapping[str, Param] = {
    "exempt": Param(
        False,
        "none",
        "instance only: the pair (or every pair of the part) is meant to overlap, e.g. a shield can or a "
        "socketed module; set by a limits entry or a KiCad DRC exclusion",
        keys=_KEYS,
        board=False,
    ),
    "min_area_nm2": Param(0, "nm2", "provisional default: any positive overlap counts", minimum=0),
    "min_penetration_mm": Param(
        0.05,
        "mm",
        "courtyards are drawn on a 0.01 mm grid; of 84 overlaps on 15 public boards 16 were 0.05 mm or "
        "less deep (largest 0.049 mm), all of them rounding and library noise",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_penetration_stand_in_mm": Param(
        0.25,
        "mm",
        "a part with pads and no courtyard stands in with one rectangle per pad; against a part with a real "
        "courtyard it is reported from this depth, since that courtyard carries the library excess over the "
        "body (heuristic: 0.25 mm is the usual nominal courtyard excess, cited from memory as KiCad library "
        "convention F5.3 and IPC-7351B, not re-checked against the texts); "
        "per-pad stand-ins on 8 public boards gave 24 new pairs, 20 of them under 0.25 mm",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "min_penetration_tht_mm": Param(
        1.0,
        "mm",
        "two through-hole parts: library courtyards carry the margin of each body, so bodies that touch "
        "overlap by up to twice the margin; 16 of 16 such overlaps on the funbox board are 0.999 mm or less "
        "(15 are 0.66 mm or less) once stacked parts are set aside, and those packed parts are built and "
        "working",
        minimum=0.0,
        keys=_KEYS,
        stricter="lower",
    ),
    "stack_free_span_mm": Param(
        6.0,
        "mm",
        "a through-hole footprint counts as standing over free area when some courtyard point is this far "
        "from every one of its pads; of 115 public-board through-hole footprint types 6.4 to 21.7 mm were "
        "socketed modules, a toroid, potentiometers and connectors, ordinary parts stayed below 5.6 mm",
        minimum=0.0,
    ),
    "stack_size_ratio": Param(
        0.5,
        "none",
        "a part under such a body must have at most this fraction of its courtyard area; two big bodies "
        "side by side are a real conflict",
        minimum=0.0,
    ),
    "exempt_markers": Param(
        True,
        "none",
        "mechanical parts, fiducials, unnamed REF** placeholders and parts with no netted pad carry no "
        "electrical placement; about 14 of 84 overlaps on 15 public boards involved one; except mounting "
        "holes, whose courtyard is the screw clearance",
    ),
}


class HardOverlap:
    id = "HARD-OVERLAP"
    tier: Tier = "HARD"
    version = 2
    default_priority: Priority | None = None
    params: Mapping[str, Param] = PARAMS
    needs: frozenset[str] = frozenset()

    # ------------------------------------------------------------------ state

    @staticmethod
    def _instance(
        static: BoardStatic, ctx: RuleContext
    ) -> tuple[frozenset[tuple[int, int]], _Pen, _Pen, _Pen]:
        """Exempt pairs and per-pair penetration limits (plain and through-hole) from the approved
        per-instance values.

        Only parts and pairs some override names are looked up (``limit_for`` with the pair, then each
        part), so the cost does not grow with the square of the board.
        """
        fps = static.footprints
        names = ("exempt", "min_penetration_mm", "min_penetration_tht_mm", "min_penetration_stand_in_mm")
        parts: set[int] = set()
        pairs: set[Pair] = set()
        index = ctx.overrides
        if index is not None:
            for rule, param, key in index.table:
                if rule != "HARD-OVERLAP" or param not in names:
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
        exempt: set[Pair] = set()
        over: dict[str, dict[Pair, int]] = {n: {} for n in names[1:]}
        refs: dict[str, dict[Pair, Limit]] = {n: {} for n in names[1:]}
        for i, j in sorted(pairs):
            keys = (pair_key(part_key(fps[i]), part_key(fps[j])), part_key(fps[i]), part_key(fps[j]))
            if ctx.limit_for("exempt", PARAMS, keys).value is True:
                exempt.add((i, j))
            for n in names[1:]:
                lim = ctx.limit_for(n, PARAMS, keys)
                if lim.layer == "instance":
                    over[n][(i, j)] = mm_to_nm(float(lim.value))
                    refs[n][(i, j)] = lim
        pens: list[_Pen] = []
        for n in names[1:]:
            base = ctx.limit_for(n, PARAMS)
            pens.append(_Pen(mm_to_nm(float(base.value)), base, over[n], refs[n]))
        return frozenset(exempt), pens[0], pens[1], pens[2]

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        ctx = with_overrides(ctx, static, intent, PARAMS)
        n = len(static.footprints)
        cache = ShapeCache(static, stand_in=True)
        xs, ys = placement.x.tolist(), placement.y.tolist()
        rots, sides = placement.rot.tolist(), placement.side.tolist()
        placed = tuple(cache.place(i, xs[i], ys[i], rots[i], sides[i]) for i in range(n))
        boxes = empty_box_arrays(n)
        for i, p in enumerate(placed):
            set_row_boxes(boxes, i, p)
        exempt, pen, pen_tht, pen_si = self._instance(static, ctx)
        cfg = self._cfg(static, cache, ctx, pen, pen_tht, pen_si)
        terms = _terms_for(boxes, dict(enumerate(placed)), placed, exempt, cfg)
        return _State(
            cache,
            tuple(fp.key for fp in static.footprints),
            tuple(fp.ref for fp in static.footprints),
            tuple(bool(v) for v in placement.locked.tolist()),
            placed,
            boxes,
            _adjacency(terms),
            exempt,
            cfg,
        )

    @staticmethod
    def _cfg(
        static: BoardStatic, cache: ShapeCache, ctx: RuleContext, pen: _Pen, pen_tht: _Pen, pen_si: _Pen
    ) -> _Cfg:
        fps = static.footprints
        span = mm_to_nm(float(ctx.param("stack_free_span_mm", PARAMS)))
        hole = tuple(is_mounting_hole(fp) for fp in fps)
        tht = tuple(is_through_hole(fp) and not h for fp, h in zip(fps, hole, strict=True))
        # a through-hole body that stands over free area, or a shield frame (an SMD footprint of a shielding
        # library whose courtyard encloses the shielded region), covers the parts under it
        canopy = tuple(
            (t or "shield" in fp.lib_id.lower()) and free_span(fp) >= span if span > 0 else False
            for fp, t in zip(fps, tht, strict=True)
        )
        area = tuple(courtyard_area(fp) for fp in fps)
        return _Cfg(
            cache,
            int(ctx.param("min_area_nm2", PARAMS)),
            pen,
            pen_tht,
            pen_si,
            tuple(is_stand_in(fp) for fp in fps),
            tht,
            canopy,
            area,
            round(float(ctx.param("stack_size_ratio", PARAMS)) * 1_000_000),
            HardOverlap._markers(static, ctx),
            hole,
        )

    @staticmethod
    def _markers(static: BoardStatic, ctx: RuleContext) -> tuple[bool, ...]:
        if not ctx.param("exempt_markers", PARAMS):
            return (False,) * len(static.footprints)
        roles = fact_roles(ctx.facts)
        nets = has_nets(static)
        return tuple(is_overlap_exempt(fp, roles.get(fp.key), nets) for fp in static.footprints)

    # ------------------------------------------------------------------ full evaluation

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        for fp in static.footprints:
            if not has_courtyard(fp):
                note = "no courtyard, pads stand in" if fp.pads else "no courtyard and no pads, not checked"
                ctx.unknown("courtyard_missing", f"{self.id}: {note}", refs=(fp.ref,), ids=(fp.key,))
        st = self.prepare(static, placement, routing, intent, ctx)
        assert isinstance(st, _State)
        for i, fp in enumerate(static.footprints):
            if st.cfg.skip[i] and is_mounting_hole(fp) and is_courtyard_detached(fp):
                ctx.unknown(
                    "courtyard_detached",
                    f"{self.id}: mounting hole courtyard does not contain the hole, footprint not checked",
                    refs=(fp.ref,),
                    ids=(fp.key,),
                )
        self._list_stacked(st, ctx)
        out: list[Violation] = []
        for i in sorted(st.adj):
            for j in sorted(k for k in st.adj[i] if k > i):
                a, b = st.placed[i], st.placed[j]
                for s in (0, 1):
                    o, verdict = _pair_side(st.cfg, i, a, j, b, s)
                    if verdict != "hard":
                        continue
                    ids = (st.keys[i], st.keys[j])
                    cfg = st.cfg
                    tht = cfg.tht[i] and cfg.tht[j] and not (cfg.standin[i] or cfg.standin[j])
                    ref = _pen_ref(cfg, (i, j))
                    if tht and st.cfg.min_pen_tht.of((i, j)) >= st.cfg.min_pen.of((i, j)):
                        ref = st.cfg.min_pen_tht.ref_of((i, j))  # the through-hole limit decided
                    disc = _SIDE_NAME[s]
                    at = (div_round(o.box[0] + o.box[2], 2), div_round(o.box[1] + o.box[3], 2))
                    out.append(
                        Violation(
                            self.id,
                            ids,
                            (st.refs[i], st.refs[j]),
                            disc,
                            o.area,
                            0,
                            "mm2",
                            at,
                            magnitude=o.pen,
                            side=disc,
                            limit_ref=ref,
                            extra={
                                **self._fix_for(st, i, j, o, a_wins=st.locked[j] and not st.locked[i]),
                                "tht": tht,
                                "min_tht_nm": st.cfg.min_pen_tht.of((i, j)),
                            },
                        )
                    )
        return out

    def row_findings(self, state: RuleState, placement: Placement, rows: Collection[int]) -> list[RowFinding]:
        """The reported pairs with a row of ``rows`` (``LocalRule``): a pair is decided by its two poses."""
        assert isinstance(state, _State)
        pairs: set[Pair] = set()
        for r in rows:
            for j in state.adj.get(r, {}):
                pairs.add((r, j) if r < j else (j, r))
        out: list[RowFinding] = []
        for i, j in sorted(pairs):
            a, b = state.placed[i], state.placed[j]
            for s in (0, 1):
                o, verdict = _pair_side(state.cfg, i, a, j, b, s)
                if verdict == "hard":
                    out.append(RowFinding((i, j), (state.keys[i], state.keys[j]), o.pen))
        return out

    @staticmethod
    def _list_stacked(st: _State, ctx: RuleContext) -> None:
        """Pairs set aside as a stack are listed, never silently dropped; so are stacked mounting holes."""
        cfg = st.cfg
        holes: set[Pair] = set()
        for i in range(len(st.placed)):
            if cfg.skip[i]:
                continue
            for s in (0, 1):
                gb = group_box(st.placed[i].side(s))
                if gb is None:
                    continue
                near: set[int] = set(overlapping_rows(st.boxes, s, gb).tolist())
                for j in sorted(near):
                    if j <= i or cfg.skip[j] or (i, j) in st.exempt:
                        continue
                    o, verdict = _pair_side(cfg, i, st.placed[i], j, st.placed[j], s)
                    if cfg.hole[i] and cfg.hole[j]:
                        if verdict == "hard" and (i, j) not in holes:
                            holes.add((i, j))
                            ctx.unknown(
                                "overlap_hole_stack",
                                f"{HardOverlap.id}: mounting holes {st.refs[i]} and {st.refs[j]} courtyards "
                                "overlap; not reported",
                                refs=(st.refs[i], st.refs[j]),
                                ids=(st.keys[i], st.keys[j]),
                            )
                        continue
                    if verdict == "stacked" and o.pen >= cfg.min_pen.of((i, j)):
                        ctx.unknown(
                            "overlap_stacked",
                            f"{HardOverlap.id}: {st.refs[i]} and {st.refs[j]} courtyards overlap, one part "
                            "stands over free board area with the other clear of its pads; not reported "
                            "(list the pair in exempt_pairs to document it, or check the heights)",
                            refs=(st.refs[i], st.refs[j]),
                            ids=(st.keys[i], st.keys[j]),
                        )

    @staticmethod
    def _fix_for(st: _State, i: int, j: int, o: SideOverlap, a_wins: bool) -> dict[str, Any]:
        both = st.locked[i] and st.locked[j]
        step = o.pen + NUDGE_MARGIN_NM
        # Direction that moves part i out of part j along the shortest way; part j moves the other way.
        hole = st.cfg.hole
        if hole[i] != hole[j]:  # the hole stays where the board wants it, unless only the hole may move
            other, part = (i, j) if hole[i] else (j, i)
            a_wins = (other if st.locked[part] and not st.locked[other] else part) == i
        sign = o.sign if a_wins else -o.sign
        dx, dy = (sign * step, 0) if o.axis_x else (0, sign * step)
        r = i if a_wins else j
        # a reference several footprints share names none of them
        by_id = hole[i] or hole[j] or st.refs.count(st.refs[r]) > 1
        who = ("id", st.keys[r]) if by_id else ("ref", st.refs[r])
        return {"nudge": who, "dx": dx, "dy": dy, "both_locked": both}

    # ------------------------------------------------------------------ search face

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, _State)
        moved, boxes = self._moved(state, move)
        rows = set(move.rows)
        old_c = old_m = 0
        for r in move.rows:
            for j, (c, m) in state.adj.get(r, {}).items():
                if j in rows and j < r:
                    continue
                old_c += c
                old_m += m
        new = _terms_for(boxes, moved, state.placed, state.exempt, state.cfg)
        new_c = sum(t[0] for t in new.values())
        new_m = sum(t[1] for t in new.values())
        return Delta(new_c - old_c, new_m - old_m, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, _State)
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
            state.cache,
            state.keys,
            state.refs,
            state.locked,
            tuple(placed),
            boxes if len(move.rows) > 1 else _with_boxes(state.boxes, moved),
            adj,
            state.exempt,
            state.cfg,
        )

    @staticmethod
    def _moved(state: _State, move: Move) -> tuple[dict[int, Placed], NDArray[np.int64]]:
        moved = {
            r: state.cache.place(r, x, y, rot, sd)
            for r, x, y, rot, sd in zip(move.rows, move.x, move.y, move.rot, move.side, strict=True)
        }
        if len(moved) == 1:
            return moved, state.boxes  # the moved row's own old box is excluded by the query
        return moved, _with_boxes(state.boxes, moved)

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """Instances are the non-marker parts with a courtyard or pads; one fires when in an
        overlapping pair."""
        skip = self._markers(static, ctx)
        missing = {fp.key for fp in courtyard_missing(static) if not fp.pads}
        checked = sum(
            1 for fp, sk in zip(static.footprints, skip, strict=True) if not sk and fp.key not in missing
        )
        return checked, len({i for v in violations for i in v.ids})

    # ------------------------------------------------------------------ report text

    def hint(self, v: Violation) -> str:
        text = (
            f"{v.refs[0]} and {v.refs[1]} courtyards overlap on {v.side} by "
            f"{nm2_to_mm2(v.measured):g} mm² (needs {nm_to_mm(v.magnitude or 0):g} mm separation)."
        )
        if v.extra.get("tht"):
            text += (
                f" Through-hole pair: courtyards of two through-hole parts count from "
                f"{nm_to_mm(int(v.extra['min_tht_nm'])):g} mm, each carries the library margin of its body."
            )
        if v.extra.get("both_locked"):
            text += " Both parts are locked."
        return text

    def fix_actions(self, v: Violation) -> list[FixAction]:
        if not v.extra or v.extra["both_locked"]:
            return []
        (by, who), dx, dy = v.extra["nudge"], v.extra["dx"], v.extra["dy"]
        return [
            FixAction("nudge", {by: who, "dx_mm": nm_to_mm(dx), "dy_mm": nm_to_mm(dy)}),
            FixAction("legalise", {by: who}),
        ]


def _with_boxes(boxes: NDArray[np.int64], moved: Mapping[int, Placed]) -> NDArray[np.int64]:
    out = boxes.copy()
    for r, p in moved.items():
        set_row_boxes(out, r, p)
    return out


REGISTRY.register(HardOverlap())
