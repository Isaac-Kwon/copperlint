"""Known-defect generator: inject labelled defects into a board model and measure the lint's recall.

Rules have so far been checked only for false positives on boards that humans made. This module checks
recall: a generator edits the in-memory model (``BoardStatic`` / ``Placement`` / intent) so that exactly one
known defect exists, labels it with the rule that must fire, the parts involved and the intended magnitude,
and ``evaluate`` compares the lint report before and after.

Design points
-------------
* Pure model edits. Nothing is written to a board file; the user's files are never touched.
* Thresholds are read from the rules' resolved parameters (``Limits``), never hard-coded, so the harness
  stays valid when defaults change. A generator that needs a parameter a rule does not declare falls back
  to absolute magnitudes and says so in the label.
* Deterministic: candidate choice and direction order come from a ``random.Random`` seeded with a string
  of (seed, board, kind, variant); geometry uses the integer kernel only.
* Side effects: a defect is placed in the free direction with the fewest courtyard conflicts; whatever
  conflict is left is recorded in ``Defect.side_effects``. After the lint run, ``evaluate`` lists every
  other violation the injection created, changed or removed (cross-talk).
* The generators for the routing-stage rules and the later placement rules live in ``defects_m2`` and are
  registered into ``GENERATORS`` at the end of this module.
"""

from __future__ import annotations

import random
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

import numpy as np

from copperlint.core.geometry import (
    courtyards_on_board,
    gap,
    outside_distance,
    pad_box_on_board,
    penetration,
    point_to_board,
    sincos_q30,
    to_board,
)
from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Outline,
    PadKind,
    Placement,
    Point,
    Polygon,
    Routing,
    RuleArea,
    Side,
)
from copperlint.core.units import FULL_TURN_MDEG, div_round, mm_to_nm, nm_to_mm
from copperlint.pipeline import NO_FAB, lint_model
from copperlint.rules.builtin.prox_decap import is_grid_array
from copperlint.rules.engine import active_rules
from copperlint.rules.registry import RuleSet

Pose = tuple[int, int, int, int]
Box = tuple[int, int, int, int]
Report = Mapping[str, Any]

Q30: Final = 1 << 30
FIXED_TIME: Final = "2026-01-01T00:00:00Z"
EXCLUDED_RULES: Final = frozenset({"AREA", "CROSS", "HPWL", "PLACE-SPREAD"})
"""Left out of the run: HPWL is one aggregate and CROSS counts ratsnest crossings, so every move changes both
and neither can be judged per instance (PLACE-SPREAD, one board hull, likewise);
AREA depends on the outline, which no part move changes. They are
reported as excluded, not as cross-talk."""
DIRECTIONS: Final = 16
BAND_MARGIN_NM: Final = 300_000
"""Preferred clearance to other courtyards; a spot with less is a fallback and is recorded."""
SWEEP_FACTORS: Final = (1.1, 2.0, 5.0)
"""Multiples of a distance-type limit: just above, 2x, 5x."""
SHORTFALL_FRACTIONS: Final = (0.8, 0.5, 0.2)
"""For gap-type rules: the injected gap as a fraction of the required gap."""
ABS_DEPTHS_MM: Final = (0.1, 0.4, 1.0)
"""Penetration depths used when the rule declares no minimum to scale from."""


# --------------------------------------------------------------------------- values


@dataclass(frozen=True)
class Defect:
    """One injected defect and what the lint must say about it."""

    kind: str
    variant: int
    magnitude: str
    factor: float | None
    rule: str
    tier: str
    refs: tuple[str, ...]
    """References that must all appear in a matching violation."""
    involved: tuple[str, ...]
    """Every part the injection moved or anchored (cross-talk on these is local, not unexpected)."""
    intended_nm: int | None
    limit_nm: int | None
    unit: str
    static: BoardStatic
    placement: Placement
    routing: Routing
    intent: Mapping[str, Any]
    side_effects: tuple[str, ...] = ()
    note: str = ""
    ordered: bool = False
    """The first reference must be the violation's first reference (the part, not its partner)."""
    nets: tuple[str, ...] = ()
    """Nets that must all appear in a matching violation (rules that judge a net and name no part)."""
    hint_has: str = ""
    """Text the matching violation's hint must contain (tells the checks of one rule apart)."""
    reference_intent: Mapping[str, Any] | None = None
    """Intent of the reference lint when the defect needs intent entries: the unmodified board is linted
    with it, so a violation that exists only because an entry was added is not counted as a detection."""

    @property
    def label(self) -> str:
        return f"{self.kind}#{self.variant}@{self.magnitude}"


@dataclass(frozen=True)
class Skip:
    kind: str
    variant: int
    magnitude: str
    reason: str


@dataclass(frozen=True)
class Limits:
    """Resolved rule parameters of the run: ``get(rule, name)`` is the value the lint will use."""

    values: Mapping[str, Mapping[str, Any]]

    @staticmethod
    def of(ruleset: RuleSet, intent: Mapping[str, Any], routing: Routing) -> Limits:
        out: dict[str, dict[str, Any]] = {}
        for act in active_rules(ruleset, intent, routing):
            out[act.rule.id] = {name: p.value for name, p in act.params.items()}
        return Limits(out)

    def get(self, rule: str, name: str, default: Any = None) -> Any:
        return self.values.get(rule, {}).get(name, default)

    def mm(self, rule: str, name: str) -> int | None:
        v = self.get(rule, name)
        return None if v is None else mm_to_nm(float(v))


@dataclass
class BoardCtx:
    """A board as the generators see it. ``baseline`` is the lint body of the unmodified board."""

    name: str
    static: BoardStatic
    placement: Placement
    routing: Routing
    intent: Mapping[str, Any]
    facts: Mapping[str, Any]
    baseline: Mapping[str, Any]
    limits: Limits
    seed: str = "0"
    _occ: Occupancy | None = field(default=None, repr=False)
    ruleset: RuleSet | None = field(default=None, repr=False)
    """The ruleset of the run (probes lint the unmodified board with other parameters)."""

    @property
    def occ(self) -> Occupancy:
        if self._occ is None:
            self._occ = Occupancy(self.static, self.placement)
        return self._occ

    def rng(self, kind: str, variant: int) -> random.Random:
        return random.Random(f"{self.seed}|{self.name}|{kind}|{variant}")

    def pose(self, row: int) -> Pose:
        p = self.placement
        return (int(p.x[row]), int(p.y[row]), int(p.rot[row]), int(p.side[row]))

    def base_refs(self, rule: str) -> set[str]:
        return {r for v in self.baseline["violations"] if v["rule"] == rule for r in v["refs"]}

    def components(self) -> dict[str, Mapping[str, Any]]:
        return {str(c["id"]): c for c in self.facts.get("components", ())}

    def role(self, row: int) -> str:
        return str(self.components().get(self.static.footprints[row].key, {}).get("role", ""))

    def height_nm(self, row: int) -> int | None:
        fp = self.static.footprints[row]
        c = self.components().get(fp.key)
        if c is not None:
            if c.get("height_nm") is not None:
                return int(c["height_nm"])
            if c.get("height_mm") is not None:
                return mm_to_nm(float(c["height_mm"]))
            return None
        return fp.height

    def base_max(self, rule: str, ref: str, position: int = 0) -> float:
        """Largest measured value of ``rule`` in the baseline whose violation has ``ref`` at ``position``."""
        vals = [
            float(v["measured"])
            for v in self.baseline["violations"]
            if v["rule"] == rule and len(v["refs"]) > position and v["refs"][position] == ref
        ]
        return max(vals, default=0.0)

    def bottom_share(self) -> float:
        n = self.placement.n
        return float(int((self.placement.side == int(Side.BOTTOM)).sum())) / n if n else 0.0


# --------------------------------------------------------------------------- geometry helpers


def _unit(k: int, n: int, phase: int) -> tuple[int, int]:
    """Direction ``k`` of ``n`` as a Q30 vector (integer kernel, same on every platform)."""
    s, c = sincos_q30((k * FULL_TURN_MDEG // n + phase) % FULL_TURN_MDEG)
    return (c, s)


def _along(p: Point, u: tuple[int, int], r: int) -> Point:
    return (p[0] + div_round(u[0] * r, Q30), p[1] + div_round(u[1] * r, Q30))


def _polys_at(fp: Footprint, pose: Pose) -> tuple[Polygon, ...]:
    return tuple(Polygon(to_board(p.pts, *pose)) for p in fp.courtyard_mount)


def _bbox_of(polys: Sequence[Polygon]) -> Box | None:
    if not polys:
        return None
    pts = np.vstack([p.pts for p in polys])
    return (int(pts[:, 0].min()), int(pts[:, 1].min()), int(pts[:, 0].max()), int(pts[:, 1].max()))


def _centre(b: Box) -> Point:
    return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)


def _rect(b: Box) -> Polygon:
    return Polygon(np.array([[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]], dtype=np.int64))


def _pad_centres(fp: Footprint, pads: Sequence[int], pose: Pose) -> list[Point]:
    return [point_to_board(fp.pads[i].at, *pose) for i in pads]


def _dist2(p: Point, q: Point) -> int:
    return (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2


def _dist(p: Point, q: Point) -> int:
    from math import isqrt

    return isqrt(_dist2(p, q))


def solve_monotone(f: Callable[[int], int], lo: int, hi: int, target: int, tol: int) -> int | None:
    """``s`` in ``[lo, hi]`` with ``|f(s) - target| <= tol`` for a monotone ``f``, or None."""
    flo, fhi = f(lo), f(hi)
    if (flo - target) * (fhi - target) > 0:
        return None
    increasing = fhi >= flo
    a, b = lo, hi
    for _ in range(64):
        m = (a + b) // 2
        fm = f(m)
        if abs(fm - target) <= tol:
            return m
        if (fm < target) == increasing:
            a = m
        else:
            b = m
        if b - a <= 1:
            break
    for m in (a, b):
        if abs(f(m) - target) <= tol:
            return m
    return None


def _tol(target: int) -> int:
    return max(5_000, target // 50)


class Occupancy:
    """Mount-side courtyard boxes of the unmodified board, to find free spots for a moved part."""

    def __init__(self, static: BoardStatic, placement: Placement) -> None:
        self.static = static
        self.placement = placement
        n = placement.n
        self.box = np.zeros((n, 4), dtype=np.int64)
        self.has = np.zeros(n, dtype=bool)
        self.side = placement.side.astype(np.int64)
        for i, fp in enumerate(static.footprints):
            b = _bbox_of(
                _polys_at(
                    fp,
                    (int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i])),
                )
            )
            if b is not None:
                self.box[i] = b
                self.has[i] = True
        self.areas = [
            (a.name or "area", _bbox_of([a.polygon]), a.layers, a.forbids)
            for a in static.rule_areas
            if "footprints" in a.forbids or "pads" in a.forbids
        ]

    def box_at(self, row: int, pose: Pose) -> Box | None:
        return _bbox_of(_polys_at(self.static.footprints[row], pose))

    def conflicts(self, moves: Mapping[int, Pose], margin: int = 0) -> list[str]:
        """References of parts whose courtyard comes within ``margin`` of a moved part's courtyard, plus
        ``outline`` and ``keepout:<name>`` when the moved part leaves the outline or enters a keepout."""
        out: list[str] = []
        outline = self.placement.outline
        for row, pose in moves.items():
            b = self.box_at(row, pose)
            if b is None:
                continue
            hit = (
                self.has
                & (self.side == pose[3])
                & (self.box[:, 0] < b[2] + margin)
                & (self.box[:, 2] > b[0] - margin)
                & (self.box[:, 1] < b[3] + margin)
                & (self.box[:, 3] > b[1] - margin)
            )
            for r in np.nonzero(hit)[0].tolist():
                if r != row and r not in moves:
                    out.append(self.static.footprints[r].ref)
            if margin == 0:
                if outside_distance(_rect(b), outline) > 0:
                    out.append("outline")
                for name, ab, layers, _ in self.areas:
                    if ab is None:
                        continue
                    on_side = (
                        ("F.Cu" in layers or "*.Cu" in layers)
                        if pose[3] == 0
                        else ("B.Cu" in layers or "*.Cu" in layers)
                    )
                    if on_side and b[0] < ab[2] and b[2] > ab[0] and b[1] < ab[3] and b[3] > ab[1]:
                        out.append(f"keepout:{name}")
        return sorted(set(out))


def _shift(ctx: BoardCtx, rows: Sequence[int], delta: Point) -> dict[int, Pose]:
    out: dict[int, Pose] = {}
    for r in rows:
        x, y, rot, side = ctx.pose(r)
        out[r] = (x + delta[0], y + delta[1], rot, side)
    return out


def _apply(placement: Placement, moves: Mapping[int, Pose]) -> Placement:
    x, y, rot, side = (placement.x.copy(), placement.y.copy(), placement.rot.copy(), placement.side.copy())
    for r, (px, py, pr, ps) in moves.items():
        x[r], y[r], rot[r], side[r] = px, py, pr, ps
    return Placement(x=x, y=y, rot=rot, side=side, locked=placement.locked, outline=placement.outline)


def _score(ctx: BoardCtx, moves: Mapping[int, Pose]) -> tuple[int, int, list[str]]:
    c0 = ctx.occ.conflicts(moves, 0)
    c1 = ctx.occ.conflicts(moves, BAND_MARGIN_NM)
    return (len(c0), len(c1), c0)


def _best(
    ctx: BoardCtx, options: Sequence[tuple[int, Mapping[int, Pose], Any]]
) -> tuple[Mapping[int, Pose], Any, list[str]] | None:
    """The option with the fewest conflicts (hard first, then within the clearance band); ties by order."""
    best: tuple[tuple[int, int, int], Mapping[int, Pose], Any, list[str]] | None = None
    for order, moves, payload in options:
        c0, c1, names = _score(ctx, moves)
        key = (c0, c1, order)
        if best is None or key < best[0]:
            best = (key, moves, payload, names)
    return None if best is None else (best[1], best[2], best[3])


def _eligible_rows(ctx: BoardCtx, roles: Sequence[str] | None, smd_only: bool = True) -> list[int]:
    rows: list[int] = []
    for i, fp in enumerate(ctx.static.footprints):
        if bool(ctx.placement.locked[i]) or not fp.courtyard_mount:
            continue
        if {"dnp", "board_only"} & set(fp.attributes):
            continue
        if roles is not None and ctx.role(i) not in roles:
            continue
        if smd_only and "through_hole" in fp.attributes:
            continue
        rows.append(i)
    return rows


def _pick(rng: random.Random, rows: Sequence[int], variant: int) -> int | None:
    """Candidate for ``variant``: a seeded shuffle of the sorted rows (variants differ, sweeps repeat)."""
    if not rows:
        return None
    order = sorted(rows)
    random.Random(rng.random()).shuffle(order)
    return order[variant % len(order)] if variant < len(order) else None


def _label_mm(nm: int) -> str:
    return f"{nm_to_mm(nm):g}mm"


CONTROL_FACTOR: Final = 0.9
CONTROL_SUFFIX: Final = " control"
"""A magnitude just below the limit: the rule must stay quiet there, which checks the harness itself."""


def is_control(defect: Defect) -> bool:
    return defect.magnitude.endswith(CONTROL_SUFFIX.strip())


def _sweep_mm(
    limits: Limits, rule: str, names: Sequence[str], absolute: Sequence[float], control: bool = False
) -> list[tuple[str, int, float | None]]:
    """``(label, nm, factor)`` magnitudes: multiples of the first declared parameter in ``names`` when it is
    positive, else absolute depths. ``control`` adds a magnitude just below the limit."""
    for name in names:
        base = limits.mm(rule, name)
        if base:
            out: list[tuple[str, int, float | None]] = [
                (f"{f:g}x", round(base * f), f) for f in SWEEP_FACTORS
            ]
            if control:
                out.insert(
                    0, (f"{CONTROL_FACTOR:g}x{CONTROL_SUFFIX}", round(base * CONTROL_FACTOR), CONTROL_FACTOR)
                )
            return out
    return [(f"{a:g}mm", mm_to_nm(a), None) for a in absolute]


# --------------------------------------------------------------------------- placing a part at a distance


PadTargets = Mapping[int, Sequence[Point]]
"""Pad index of the moving part to the points it is compared with."""


def _place_at_distance(
    ctx: BoardCtx,
    moving: Sequence[int],
    ref_row: int,
    groups: Sequence[PadTargets],
    distance: int,
    rng: random.Random,
) -> tuple[Mapping[int, Pose], int, list[str]] | None:
    """Translate the rows in ``moving`` (rigidly) so that the worst group is ``distance`` away, where a
    group's distance is the closest (pad, target) pair in it and a rule fires when any group is too far.
    Returns ``(moves, achieved distance, conflicts)`` for the direction with the fewest conflicts, or None
    when no direction reaches the distance."""
    fp = ctx.static.footprints[ref_row]
    pose0 = ctx.pose(ref_row)
    glist: list[list[tuple[Point, Point]]] = []  # per group: (pad offset from the part origin, target)
    for g in groups:
        pairs: list[tuple[Point, Point]] = []
        for pad in sorted(g):
            c = point_to_board(fp.pads[pad].at, *pose0)
            pairs.extend(((c[0] - pose0[0], c[1] - pose0[1]), t) for t in g[pad])
        if pairs:
            glist.append(pairs)
    if not glist:
        return None

    def metric(origin: Point) -> int:
        return max(min(_dist((origin[0] + o[0], origin[1] + o[1]), t) for o, t in g) for g in glist)

    worst = max(glist, key=lambda g: min(_dist((pose0[0] + o[0], pose0[1] + o[1]), t) for o, t in g))
    off0, anchor = min(worst, key=lambda ot: _dist2((pose0[0] + ot[0][0], pose0[1] + ot[0][1]), ot[1]))
    phase = rng.randrange(FULL_TURN_MDEG // DIRECTIONS)
    tol = max(10_000, distance // 500)
    options: list[tuple[int, Mapping[int, Pose], Any]] = []
    for k in range(DIRECTIONS):
        u = _unit(k, DIRECTIONS, phase)
        r = distance
        ok = False
        origin = (pose0[0], pose0[1])
        dm = 0
        for _ in range(12):
            q = _along(anchor, u, r)
            origin = (q[0] - off0[0], q[1] - off0[1])
            dm = metric(origin)
            if abs(dm - distance) <= tol:
                ok = True
                break
            r += distance - dm
            if r <= 0:
                break
        if not ok:
            continue
        delta = (origin[0] - pose0[0], origin[1] - pose0[1])
        options.append((k, _shift(ctx, moving, delta), dm))
    best = _best(ctx, options)
    if best is None:
        return None
    moves, dm, names = best
    return moves, int(dm), names


# --------------------------------------------------------------------------- generators


def _base_defect(
    ctx: BoardCtx,
    kind: str,
    variant: int,
    magnitude: str,
    factor: float | None,
    rule: str,
    tier: str,
    refs: Sequence[str],
    involved: Sequence[str],
    intended: int | None,
    limit: int | None,
    unit: str,
    *,
    placement: Placement | None = None,
    static: BoardStatic | None = None,
    intent: Mapping[str, Any] | None = None,
    side_effects: Sequence[str] = (),
    note: str = "",
    ordered: bool = False,
    routing: Routing | None = None,
    nets: Sequence[str] = (),
    hint_has: str = "",
    reference_intent: Mapping[str, Any] | None = None,
) -> Defect:
    return Defect(
        kind,
        variant,
        magnitude,
        factor,
        rule,
        tier,
        tuple(refs),
        tuple(sorted(set(involved))),
        intended,
        limit,
        unit,
        static if static is not None else ctx.static,
        placement if placement is not None else ctx.placement,
        routing if routing is not None else ctx.routing,
        intent if intent is not None else ctx.intent,
        tuple(side_effects),
        note,
        ordered,
        tuple(nets),
        hint_has,
        reference_intent,
    )


def _effects(names: Sequence[str]) -> list[str]:
    return [
        f"placed within the clearance band of {n}"
        if not n.startswith(("outline", "keepout"))
        else f"placed outside/inside {n}"
        for n in names
    ]


Result = Defect | Skip
Generator = Callable[[BoardCtx, int, int], list[Result]]
"""``(ctx, variant, ...)``: every generator returns one result per magnitude of its sweep."""


def _decap_candidates(ctx: BoardCtx) -> list[tuple[int, str, list[int], list[tuple[int, int]]]]:
    """``(cap row, supply net, cap pads on supply, [(ic row, pad index)])`` of clean, movable decaps."""
    rows: list[tuple[int, str, list[int], list[tuple[int, int]]]] = []
    index = ctx.static.index
    for cand in ctx.facts.get("decap_candidates", ()):
        if cand.get("class") != "decap":
            continue
        row = index.get(str(cand["component"]["id"]))
        if row is None or bool(ctx.placement.locked[row]):
            continue
        fp = ctx.static.footprints[row]
        supply = str(cand["nets"][0])
        pads = [i for i, p in enumerate(fp.pads) if p.net == supply]
        pins: list[tuple[int, int]] = []
        for pin in cand.get("pins", ()):
            r = index.get(str(pin["id"]))
            if r is None:
                continue
            for j, p in enumerate(ctx.static.footprints[r].pads):
                if p.number == str(pin["pad"]):
                    pins.append((r, j))
                    break
        if pads and pins and all(ctx.pose(r)[3] == ctx.pose(row)[3] for r, _ in pins):
            rows.append((row, supply, pads, pins))
    return sorted(rows, key=lambda t: ctx.static.footprints[t[0]].key)


def gen_decap_far(ctx: BoardCtx, variant: int) -> list[Result]:
    """Move a decoupling capacitor so its supply pad is 1.1x / 2x / 5x the limit from its IC pin."""
    kind = "decap_far"
    cands = _decap_candidates(ctx)
    base = ctx.base_refs("PROX-DECAP")
    # a grid-array package has its own, larger limit whose 1.1x already lies beyond reach_mm: not injectable
    cands = [c for c in cands if not any(is_grid_array(ctx.static.footprints[r]) for r, _ in c[3])]
    pool = [c for c in cands if ctx.static.footprints[c[0]].ref not in base] or cands
    row = _pick(ctx.rng(kind, 0), [c[0] for c in pool], variant)
    sweep = _sweep_mm(ctx.limits, "PROX-DECAP", ("max_distance_mm",), (3.5,), control=True)
    reach = ctx.limits.mm("PROX-DECAP", "reach_mm")
    base_limit = ctx.limits.mm("PROX-DECAP", "max_distance_mm") or 0
    if reach and base_limit and reach > round(base_limit * 1.1):
        # beyond reach_mm the rule stops treating the part as a decoupling capacitor: stay inside it
        lo, hi = round(base_limit * 1.1), round(reach * 0.97)
        sweep = [s for s in sweep if s[2] is not None and s[2] <= 1.0] + [
            ("1.1x", lo, 1.1),
            ("mid", (lo + hi) // 2, ((lo + hi) // 2) / base_limit),
            ("reach", hi, hi / base_limit),
        ]
    if row is None:
        return [
            Skip(kind, variant, m, "no same-side decoupling capacitor with a power pin") for m, _, _ in sweep
        ]
    _, supply, pads, pins = next(c for c in cands if c[0] == row)
    fp = ctx.static.footprints[row]
    out: list[Result] = []
    limit = ctx.limits.mm("PROX-DECAP", "max_distance_mm") or 0
    for label, d, factor in sweep:
        reach = ctx.limits.mm("PROX-DECAP", "reach_mm")
        if reach and d > reach:
            out.append(Skip(kind, variant, label, "beyond reach_mm: the rule no longer treats it as a decap"))
            continue
        if ctx.base_max("PROX-DECAP", fp.ref) >= nm_to_mm(d):
            out.append(Skip(kind, variant, label, "baseline already violates at or above this distance"))
            continue
        targets = [pt for r, j in pins for pt in _pad_centres(ctx.static.footprints[r], [j], ctx.pose(r))]
        res = _place_at_distance(ctx, [row], row, [{p: targets for p in pads}], d, ctx.rng(kind, variant))
        if res is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = res
        ic_refs = sorted({ctx.static.footprints[r].ref for r, _ in pins})
        out.append(
            _base_defect(
                ctx,
                kind,
                variant,
                label,
                factor,
                "PROX-DECAP",
                "SOFT",
                (fp.ref,),
                (fp.ref,),
                dm,
                limit,
                "mm",
                placement=_apply(ctx.placement, moves),
                side_effects=_effects(names),
                note=f"{fp.ref} on {supply}, served pins of {', '.join(ic_refs)}",
                ordered=True,
            )
        )
    return out


def _crystal_rows(ctx: BoardCtx) -> list[dict[str, Any]]:
    base = ctx.base_refs("PROX-CRIT")
    index = ctx.static.index
    out: list[dict[str, Any]] = []
    for cr in ctx.facts.get("crystals", ()):
        x = index.get(str(cr["component"]["id"]))
        if x is None or bool(ctx.placement.locked[x]):
            continue
        fp = ctx.static.footprints[x]
        clock = [
            (index[str(p["id"])], str(p["pad"])) for p in cr.get("clock_pins", ()) if str(p["id"]) in index
        ]
        loads = [index[str(c["id"])] for c in cr.get("load_caps", ()) if str(c["id"]) in index]
        if not clock:
            continue
        out.append({"row": x, "clock": clock, "loads": loads, "dirty": fp.ref in base})
    return sorted(out, key=lambda d: ctx.static.footprints[d["row"]].key)


def _pad_idx(fp: Footprint, number: str) -> int | None:
    for i, p in enumerate(fp.pads):
        if p.number == number:
            return i
    return None


def _signal_pads(ctx: BoardCtx, row: int) -> list[int]:
    kinds = {n["name"]: n["kind"] for n in ctx.facts.get("nets", ())}
    return [
        i
        for i, p in enumerate(ctx.static.footprints[row].pads)
        if p.net is not None and kinds.get(p.net) != "ground"
    ]


def gen_crystal_far(ctx: BoardCtx, variant: int) -> list[Result]:
    """Move a crystal with its load capacitors to 1.1x / 2x / 5x the limit from its clock pin."""
    kind = "crystal_far"
    cands = _crystal_rows(ctx)
    sweep = _sweep_mm(ctx.limits, "PROX-CRIT", ("max_distance_mm",), (6.0,), control=True)
    pool = [c for c in cands if not c["dirty"]] or cands
    row = _pick(ctx.rng(kind, 0), [c["row"] for c in pool], variant)
    if row is None:
        return [Skip(kind, variant, m, "no movable crystal with a clock pin") for m, _, _ in sweep]
    cand = next(c for c in cands if c["row"] == row)
    fp = ctx.static.footprints[row]
    clock = [(r, _pad_idx(ctx.static.footprints[r], num)) for r, num in cand["clock"]]
    # the rule compares a crystal pad with the clock pin on the same net, one term per clock pin
    groups: list[PadTargets] = []
    for r, j in clock:
        if j is None:
            continue
        net = ctx.static.footprints[r].pads[j].net
        pt = _pad_centres(ctx.static.footprints[r], [j], ctx.pose(r))
        g = {i: pt for i, p in enumerate(fp.pads) if net is not None and p.net == net}
        if g:
            groups.append(g)
    loads = [c for c in cand["loads"] if not bool(ctx.placement.locked[c])]
    limit = ctx.limits.mm("PROX-CRIT", "max_distance_mm") or 0
    out: list[Result] = []
    for label, d, factor in sweep:
        if not groups:
            out.append(
                Skip(kind, variant, label, "no crystal pad shares a net with a clock pin (series resistor)")
            )
            continue
        if ctx.base_max("PROX-CRIT", fp.ref) >= nm_to_mm(d):
            out.append(Skip(kind, variant, label, "baseline already violates at or above this distance"))
            continue
        res = _place_at_distance(ctx, [row, *loads], row, groups, d, ctx.rng(kind, variant))
        if res is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = res
        refs = [fp.ref, *(ctx.static.footprints[c].ref for c in loads)]
        out.append(
            _base_defect(
                ctx,
                kind,
                variant,
                label,
                factor,
                "PROX-CRIT",
                "SOFT",
                (fp.ref,),
                refs,
                dm,
                limit,
                "mm",
                placement=_apply(ctx.placement, moves),
                side_effects=_effects(names),
                note=f"crystal {fp.ref} moved with load caps {', '.join(refs[1:]) or '(none)'}",
                ordered=True,
            )
        )
    return out


def gen_loadcap_far(ctx: BoardCtx, variant: int) -> list[Result]:
    """Move one crystal load capacitor so it is 1.1x / 2x / 5x the limit from its crystal."""
    kind = "loadcap_far"
    base = ctx.base_refs("PROX-CRIT")
    pairs: list[tuple[int, int]] = []
    for cand in _crystal_rows(ctx):
        for c in cand["loads"]:
            if not bool(ctx.placement.locked[c]):
                pairs.append((c, cand["row"]))
    clean = [p for p in pairs if ctx.static.footprints[p[0]].ref not in base]
    pool = clean or pairs
    sweep = _sweep_mm(ctx.limits, "PROX-CRIT", ("load_cap_max_distance_mm",), (2.0,), control=True)
    row = _pick(ctx.rng(kind, 0), [p[0] for p in pool], variant)
    if row is None:
        return [Skip(kind, variant, m, "no movable load capacitor") for m, _, _ in sweep]
    xrow = next(x for c, x in pairs if c == row)
    fp, xfp = ctx.static.footprints[row], ctx.static.footprints[xrow]
    kinds = {n["name"]: n["kind"] for n in ctx.facts.get("nets", ())}
    xnets = sorted({p.net for p in xfp.pads if p.net is not None and kinds.get(p.net) != "ground"})
    chosen = next((n for n in xnets if any(p.net == n for p in fp.pads)), None)  # the rule's choice
    cap_pads = [i for i, p in enumerate(fp.pads) if p.net == chosen]
    targets = _pad_centres(xfp, [i for i, p in enumerate(xfp.pads) if p.net == chosen], ctx.pose(xrow))
    limit = ctx.limits.mm("PROX-CRIT", "load_cap_max_distance_mm") or 0
    out: list[Result] = []
    for label, d, factor in sweep:
        if not cap_pads or not targets:
            out.append(Skip(kind, variant, label, "load capacitor or crystal has no signal pad"))
            continue
        if ctx.base_max("PROX-CRIT", fp.ref) >= nm_to_mm(d):
            out.append(Skip(kind, variant, label, "baseline already violates at or above this distance"))
            continue
        res = _place_at_distance(ctx, [row], row, [{p: targets for p in cap_pads}], d, ctx.rng(kind, variant))
        if res is None:
            out.append(Skip(kind, variant, label, "no direction reaches the distance"))
            continue
        moves, dm, names = res
        out.append(
            _base_defect(
                ctx,
                kind,
                variant,
                label,
                factor,
                "PROX-CRIT",
                "SOFT",
                (fp.ref, xfp.ref),
                (fp.ref,),
                dm,
                limit,
                "mm",
                placement=_apply(ctx.placement, moves),
                side_effects=_effects(names),
                note=f"load cap {fp.ref} of crystal {xfp.ref}",
                ordered=True,
            )
        )
    return out


def _nearest_with_courtyard(ctx: BoardCtx, row: int, rows: Sequence[int]) -> int | None:
    here = ctx.pose(row)
    best: tuple[int, int] | None = None
    for r in rows:
        if r == row or ctx.pose(r)[3] != here[3]:
            continue
        d = _dist2((here[0], here[1]), (ctx.pose(r)[0], ctx.pose(r)[1]))
        if best is None or (d, r) < best:
            best = (d, r)
    return None if best is None else best[1]


def _pen(a: tuple[Polygon, ...], b: tuple[Polygon, ...]) -> int:
    return max((penetration(p, q) for p in a for q in b), default=0)


def gen_overlap(ctx: BoardCtx, variant: int) -> list[Result]:
    """Slide a small part onto its nearest neighbour so the courtyards overlap by a chosen depth."""
    kind = "overlap"
    sweep = _sweep_mm(ctx.limits, "HARD-OVERLAP", ("min_penetration_mm",), ABS_DEPTHS_MM)
    base = ctx.base_refs("HARD-OVERLAP")
    allmovers = _eligible_rows(ctx, ("passive",))
    movers = [r for r in allmovers if ctx.static.footprints[r].ref not in base] or allmovers
    withcy = [i for i, fp in enumerate(ctx.static.footprints) if fp.courtyard_mount]
    row = _pick(ctx.rng(kind, 0), movers, variant)
    if row is None:
        return [Skip(kind, variant, m, "no movable passive with a courtyard") for m, _, _ in sweep]
    other = _nearest_with_courtyard(ctx, row, [r for r in withcy if ctx.static.footprints[r].ref not in base])
    if other is None:
        return [Skip(kind, variant, m, "no neighbour with a courtyard on the same side") for m, _, _ in sweep]
    fp, ofp = ctx.static.footprints[row], ctx.static.footprints[other]
    opose = ctx.pose(other)
    ob = _bbox_of(_polys_at(ofp, opose))
    pose0 = ctx.pose(row)
    mb = _bbox_of(_polys_at(fp, pose0))
    assert ob is not None and mb is not None
    shift0 = (_centre(ob)[0] - _centre(mb)[0], _centre(ob)[1] - _centre(mb)[1])
    ext = (ob[2] - ob[0]) + (ob[3] - ob[1]) + (mb[2] - mb[0]) + (mb[3] - mb[1])
    phase = ctx.rng(kind, variant).randrange(FULL_TURN_MDEG // DIRECTIONS)
    opolys = _polys_at(ofp, opose)
    out: list[Result] = []
    for label, d, factor in sweep:
        options: list[tuple[int, Mapping[int, Pose], Any]] = []
        for k in range(DIRECTIONS):
            u = _unit(k, DIRECTIONS, phase)

            def pose_at(s: int, u: tuple[int, int] = u) -> Pose:
                dx, dy = _along((0, 0), u, s)
                return (pose0[0] + shift0[0] + dx, pose0[1] + shift0[1] + dy, pose0[2], pose0[3])

            def depth(s: int, pose_at: Callable[[int], Pose] = pose_at) -> int:
                return _pen(_polys_at(fp, pose_at(s)), opolys)

            s = solve_monotone(depth, 0, ext, d, _tol(d))
            if s is not None:
                options.append((k, {row: pose_at(s)}, depth(s)))
        best = _best(ctx, options)
        if best is None:
            out.append(Skip(kind, variant, label, "part too small for this depth or no direction reaches it"))
            continue
        moves, dm, names = best
        names = [n for n in names if n != ofp.ref]
        out.append(
            _base_defect(
                ctx,
                kind,
                variant,
                label,
                factor,
                "HARD-OVERLAP",
                "HARD",
                (fp.ref, ofp.ref),
                (fp.ref,),
                dm,
                None,
                "mm",
                placement=_apply(ctx.placement, moves),
                side_effects=_effects(names),
                note=f"{fp.ref} onto {ofp.ref}",
            )
        )
    return out


def _nearest_boundary_point(outline: Outline, p: Point) -> Point:
    best: tuple[int, Point] | None = None
    ring = outline.outer.pts.tolist()
    for i in range(len(ring)):
        a, b = ring[i - 1], ring[i]
        dx, dy = b[0] - a[0], b[1] - a[1]
        dd = dx * dx + dy * dy
        t = 0 if dd == 0 else max(0, min(dd, (p[0] - a[0]) * dx + (p[1] - a[1]) * dy))
        q = (a[0], a[1]) if dd == 0 else (a[0] + div_round(t * dx, dd), a[1] + div_round(t * dy, dd))
        d2 = _dist2(p, q)
        if best is None or d2 < best[0]:
            best = (d2, q)
    assert best is not None
    return best[1]


def _outside(fp: Footprint, pose: Pose, outline: Outline) -> int:
    """How far pad copper lies outside the outline (HARD-OUTLINE looks at pads; a courtyard overhang is
    the soft EDGE-COURTYARD finding)."""
    boxes = (pad_box_on_board(p, *pose) for p in fp.pads if p.kind != PadKind.NPTH)
    return max((outside_distance(b, outline) for b in boxes), default=0)


def gen_outline_out(ctx: BoardCtx, variant: int) -> list[Result]:
    """Push the part nearest the outline outward until its courtyard is a chosen depth outside."""
    kind = "outline_out"
    sweep = _sweep_mm(ctx.limits, "HARD-OUTLINE", ("min_shortfall_mm", "edge_inset_mm"), ABS_DEPTHS_MM)
    base = ctx.base_refs("HARD-OUTLINE")
    outline = ctx.placement.outline
    rows = [
        r
        for r in _eligible_rows(ctx, ("passive", "ic", "diode", "inductor", "transistor"), smd_only=False)
        if ctx.static.footprints[r].ref not in base
        and _outside(ctx.static.footprints[r], ctx.pose(r), outline) == 0
    ]

    # the 12 parts closest to the edge, the variant picks among them
    def edge_gap(r: int) -> int:
        b = _bbox_of(_polys_at(ctx.static.footprints[r], ctx.pose(r)))
        assert b is not None
        c = _centre(b)
        return _dist(c, _nearest_boundary_point(outline, c))

    near = sorted(rows, key=lambda r: (edge_gap(r), r))[:12]
    row = _pick(ctx.rng(kind, 0), near, variant)
    if row is None:
        return [Skip(kind, variant, m, "no part inside the outline with a courtyard") for m, _, _ in sweep]
    fp = ctx.static.footprints[row]
    pose0 = ctx.pose(row)
    b = _bbox_of(_polys_at(fp, pose0))
    assert b is not None
    c = _centre(b)
    q = _nearest_boundary_point(outline, c)
    dist_e = _dist(c, q)
    if dist_e == 0:
        return [Skip(kind, variant, m, "part centre on the outline") for m, _, _ in sweep]
    u = (div_round((q[0] - c[0]) * Q30, dist_e), div_round((q[1] - c[1]) * Q30, dist_e))
    ext = max(b[2] - b[0], b[3] - b[1])
    out: list[Result] = []
    for label, d, factor in sweep:

        def pose_at(s: int) -> Pose:
            dx, dy = _along((0, 0), u, s)
            return (pose0[0] + dx, pose0[1] + dy, pose0[2], pose0[3])

        s = solve_monotone(
            lambda s: _outside(fp, pose_at(s), outline), 0, dist_e + ext + d + 1_000_000, d, _tol(d)
        )
        if s is None:
            out.append(Skip(kind, variant, label, "no shift reaches the depth"))
            continue
        moves = {row: pose_at(s)}
        _, _, names = _score(ctx, moves)
        names = [n for n in names if n != "outline"]
        dm = _outside(fp, pose_at(s), outline)
        whole = " (courtyard wholly outside)" if dm > ext else ""
        out.append(
            _base_defect(
                ctx,
                kind,
                variant,
                label,
                factor,
                "HARD-OUTLINE",
                "HARD",
                (fp.ref,),
                (fp.ref,),
                dm,
                None,
                "mm",
                placement=_apply(ctx.placement, moves),
                side_effects=_effects(names),
                note=f"{fp.ref} pushed outward{whole}",
            )
        )
    return out


def gen_keepout(ctx: BoardCtx, variant: int) -> list[Result]:
    """Add a footprint keepout that cuts a chosen depth into one part's courtyard."""
    kind = "keepout"
    sweep = _sweep_mm(ctx.limits, "HARD-KEEPOUT", ("min_penetration_mm",), ABS_DEPTHS_MM)
    base = ctx.base_refs("HARD-KEEPOUT")
    isolated = [
        r
        for r in _eligible_rows(ctx, None, smd_only=False)
        if ctx.static.footprints[r].ref not in base and not ctx.occ.conflicts({r: ctx.pose(r)}, 0)
    ]
    row = _pick(ctx.rng(kind, 0), isolated, variant)
    if row is None:
        return [Skip(kind, variant, m, "no isolated part with a courtyard") for m, _, _ in sweep]
    fp = ctx.static.footprints[row]
    pose = ctx.pose(row)
    b = _bbox_of(_polys_at(fp, pose))
    assert b is not None
    layer = "F.Cu" if pose[3] == int(Side.TOP) else "B.Cu"
    out: list[Result] = []
    for label, d, factor in sweep:
        if d >= b[2] - b[0]:
            out.append(Skip(kind, variant, label, "depth exceeds the courtyard width"))
            continue
        area = RuleArea(
            f"defect_keepout_{variant}_{label}",
            (layer,),
            _rect((b[0], b[1], b[0] + d, b[3])),
            ("footprints",),
        )
        static = replace(ctx.static, rule_areas=(*ctx.static.rule_areas, area))
        out.append(
            _base_defect(
                ctx,
                kind,
                variant,
                label,
                factor,
                "HARD-KEEPOUT",
                "HARD",
                (fp.ref,),
                (fp.ref,),
                d,
                None,
                "mm",
                static=static,
                note=f"keepout on {layer} cut {_label_mm(d)} into {fp.ref}",
            )
        )
    return out


def _alias(ref: str) -> str:
    return "DEF_" + re.sub(r"[^A-Za-z0-9_+-]", "_", ref)


def _with_anchor(ctx: BoardCtx, fp: Footprint, entry: Mapping[str, Any]) -> dict[str, Any]:
    intent: dict[str, Any] = {k: v for k, v in ctx.intent.items()}
    alias = _alias(fp.ref)
    comps = dict(intent.get("components") or {})
    comps[alias] = {"sym_path": fp.symbol_path} if fp.symbol_path else {"fp_uuid": fp.fp_uuid}
    intent["components"] = comps
    intent["anchors"] = [*(intent.get("anchors") or []), {**entry, "component": alias}]
    return intent


def _anchor_entry(entry_id: str) -> dict[str, Any]:
    return {
        "id": entry_id,
        "provenance": {"by": "human", "evidence": "defect generator"},
        "status": "approved",
    }


def gen_anchor_pos(ctx: BoardCtx, variant: int) -> list[Result]:
    """Anchor a part at its present position, then move it by 1.1x / 2x / 5x the position tolerance."""
    kind = "anchor_pos"
    sweep = _sweep_mm(ctx.limits, "HARD-ANCHOR", ("tolerance_mm",), (0.1, 0.5, 2.0), control=True)
    base = ctx.base_refs("HARD-ANCHOR")
    rows = [r for r in _eligible_rows(ctx, None, smd_only=False) if ctx.static.footprints[r].ref not in base]
    row = _pick(ctx.rng(kind, 0), rows, variant)
    if row is None:
        return [Skip(kind, variant, m, "no movable part") for m, _, _ in sweep]
    fp = ctx.static.footprints[row]
    x, y, rot, side = ctx.pose(row)
    ox, oy = ctx.static.origin
    entry = {**_anchor_entry(f"anc_pos_{variant}"), "at_mm": [nm_to_mm(x + ox), nm_to_mm(y + oy)]}
    intent = _with_anchor(ctx, fp, entry)
    tol = ctx.limits.mm("HARD-ANCHOR", "tolerance_mm") or 0
    phase = ctx.rng(kind, variant).randrange(FULL_TURN_MDEG // DIRECTIONS)
    out: list[Result] = []
    for label, d, factor in sweep:
        options = [
            (k, {row: (*_along((x, y), _unit(k, DIRECTIONS, phase), d), rot, side)}, k)
            for k in range(DIRECTIONS)
        ]
        best = _best(ctx, options)
        assert best is not None
        moves, _, names = best
        px, py = moves[row][0], moves[row][1]
        dm = _dist((px, py), (x, y))
        out.append(
            _base_defect(
                ctx,
                kind,
                variant,
                label,
                factor,
                "HARD-ANCHOR",
                "HARD",
                (fp.ref,),
                (fp.ref,),
                dm,
                tol,
                "mm",
                placement=_apply(ctx.placement, moves),
                intent=intent,
                side_effects=_effects(names),
                note=f"{fp.ref} anchored at its original position",
            )
        )
    return out


def gen_anchor_rot(ctx: BoardCtx, variant: int) -> list[Result]:
    """Anchor a part's rotation, then turn the part by a quarter turn."""
    kind = "anchor_rot"
    base = ctx.base_refs("HARD-ANCHOR")
    rows = [r for r in _eligible_rows(ctx, None, smd_only=False) if ctx.static.footprints[r].ref not in base]
    row = _pick(ctx.rng(kind, 0), rows, variant)
    if row is None:
        return [Skip(kind, variant, "90deg", "no movable part")]
    fp = ctx.static.footprints[row]
    x, y, rot, side = ctx.pose(row)
    ox, oy = ctx.static.origin
    entry = {
        **_anchor_entry(f"anc_rot_{variant}"),
        "at_mm": [nm_to_mm(x + ox), nm_to_mm(y + oy)],
        "rot_deg": rot / 1000,
    }
    intent = _with_anchor(ctx, fp, entry)
    options = [
        (k, {row: (x, y, (rot + a) % FULL_TURN_MDEG, side)}, a)
        for k, a in enumerate((90_000, 270_000, 180_000))
    ]
    best = _best(ctx, options)
    assert best is not None
    moves, a, names = best
    return [
        _base_defect(
            ctx,
            kind,
            variant,
            "90deg",
            None,
            "HARD-ANCHOR",
            "HARD",
            (fp.ref,),
            (fp.ref,),
            int(a),
            0,
            "deg",
            placement=_apply(ctx.placement, moves),
            intent=intent,
            side_effects=_effects(names),
            note=f"{fp.ref} anchored at rotation {rot / 1000:g} deg, turned by {a / 1000:g}",
        )
    ]


def _required_gap(ctx: BoardCtx, hi: int, hj: int) -> int:
    base = ctx.limits.mm("DFA-SPACE", "gap_mm") or 0
    k_ppm = round(float(ctx.limits.get("DFA-SPACE", "k", 0.0)) * 1_000_000)
    min_dh = ctx.limits.mm("DFA-SPACE", "min_dh_mm") or 0
    dh = abs(hi - hj)
    on = ctx.limits.get("DFA-SPACE", "height_term", True) is not False
    shadow = div_round(dh * k_ppm, 1_000_000) if dh >= min_dh and on else 0
    return max(base, shadow)


def gen_tall_short(ctx: BoardCtx, variant: int) -> list[Result]:
    """Put a short part next to a much taller one with 80 % / 50 % / 20 % of the required courtyard gap."""
    kind = "tall_short"
    min_dh = ctx.limits.mm("DFA-SPACE", "min_dh_mm") or 0
    base = ctx.base_refs("DFA-SPACE")
    if ctx.limits.get("DFA-SPACE", "height_term", True) is False and not ctx.limits.mm("DFA-SPACE", "gap_mm"):
        why = "height term off, no base gap: nothing to violate (use --param DFA-SPACE.height_term=true)"
        return [Skip(kind, variant, f"{f:g}gap", why) for f in SHORTFALL_FRACTIONS]
    labels = [f"{f:g}gap" for f in SHORTFALL_FRACTIONS]
    heights = {i: ctx.height_nm(i) for i in range(ctx.placement.n)}
    tall = sorted(
        (i for i, h in heights.items() if h is not None and ctx.static.footprints[i].courtyard_mount),
        key=lambda i: (-(heights[i] or 0), i),
    )[:10]
    risky = {c["component"]["ref"] for c in ctx.facts.get("decap_candidates", ())}
    risky |= {c["ref"] for cr in ctx.facts.get("crystals", ()) for c in cr.get("load_caps", ())}
    shorts = [
        r
        for r in _eligible_rows(ctx, ("passive",))
        if heights[r] is not None and ctx.static.footprints[r].ref not in base | risky
    ]
    rng = ctx.rng(kind, variant)
    pairs: list[tuple[int, int]] = []
    for t in tall:
        near = sorted(
            (
                r
                for r in shorts
                if r != t
                and ctx.pose(r)[3] == ctx.pose(t)[3]
                and (heights[t] or 0) - (heights[r] or 0) >= min_dh + 500_000
            ),
            key=lambda r: (_dist2(ctx.pose(r)[:2], ctx.pose(t)[:2]), r),  # type: ignore[arg-type]
        )[:3]
        pairs.extend((t, r) for r in near)
    pair = None
    if pairs:
        pair = sorted(pairs)[variant % len(pairs)] if variant < len(pairs) else None
    if pair is None:
        return [
            Skip(
                kind, variant, m, "no tall part with a known height next to a passive of known smaller height"
            )
            for m in labels
        ]
    t, r = pair
    tfp, sfp = ctx.static.footprints[t], ctx.static.footprints[r]
    required = _required_gap(ctx, heights[t] or 0, heights[r] or 0)
    tpolys = _polys_at(tfp, ctx.pose(t))
    tb = _bbox_of(tpolys)
    pose0 = ctx.pose(r)
    sb = _bbox_of(_polys_at(sfp, pose0))
    assert tb is not None and sb is not None
    shift0 = (_centre(tb)[0] - _centre(sb)[0], _centre(tb)[1] - _centre(sb)[1])
    ext = (tb[2] - tb[0]) + (tb[3] - tb[1]) + (sb[2] - sb[0]) + (sb[3] - sb[1])
    phase = rng.randrange(FULL_TURN_MDEG // DIRECTIONS)
    hs, ht = nm_to_mm(heights[r] or 0), nm_to_mm(heights[t] or 0)
    out: list[Result] = []
    for label, frac in zip(labels, SHORTFALL_FRACTIONS, strict=True):
        target = round(required * frac)
        if required < 200_000 or target <= 0:
            out.append(Skip(kind, variant, label, "required gap under 0.2 mm"))
            continue
        options: list[tuple[int, Mapping[int, Pose], Any]] = []
        for k in range(DIRECTIONS):
            u = _unit(k, DIRECTIONS, phase)

            def pose_at(s: int, u: tuple[int, int] = u) -> Pose:
                dx, dy = _along((0, 0), u, s)
                return (pose0[0] + shift0[0] + dx, pose0[1] + shift0[1] + dy, pose0[2], pose0[3])

            def gap_at(s: int, pose_at: Callable[[int], Pose] = pose_at) -> int:
                polys = _polys_at(sfp, pose_at(s))
                return min(gap(a, b) for a in polys for b in tpolys)

            # the gap is 0 while the parts overlap: start the search where they just separate
            lo = next((s for s in range(0, ext, max(1, ext // 256)) if gap_at(s) > 0), None)
            if lo is None:
                continue
            s = solve_monotone(gap_at, max(0, lo - max(1, ext // 256)), ext, target, _tol(target))
            if s is not None:
                options.append((k, {r: pose_at(s)}, gap_at(s)))
        best = _best(ctx, options)
        if best is None:
            out.append(Skip(kind, variant, label, "no direction reaches the gap"))
            continue
        moves, gm, names = best
        names = [n for n in names if n != tfp.ref]
        out.append(
            _base_defect(
                ctx,
                kind,
                variant,
                label,
                frac,
                "DFA-SPACE",
                "SOFT",
                (sfp.ref, tfp.ref),
                (sfp.ref,),
                gm,
                required,
                "mm",
                placement=_apply(ctx.placement, moves),
                side_effects=_effects(names),
                note=f"{sfp.ref} ({hs:g} mm) by {tfp.ref} ({ht:g} mm)",
            )
        )
    return out


def gen_flip_bottom(ctx: BoardCtx, variant: int) -> list[Result]:
    """Flip a passive to the bottom side on a board that is single-sided."""
    kind = "flip_bottom"
    share = ctx.bottom_share()
    if share > 0.10 or ctx.intent.get("board", {}).get("single_sided_assembly") is False:
        return [Skip(kind, variant, "flip", f"board is not single-sided (bottom share {share:.0%})")]
    base = ctx.base_refs("SIDE")
    risky = {c["component"]["ref"] for c in ctx.facts.get("decap_candidates", ())}
    risky |= {c["ref"] for cr in ctx.facts.get("crystals", ()) for c in cr.get("load_caps", ())}
    rows = [
        r
        for r in _eligible_rows(ctx, ("passive", "inductor", "diode"))
        if ctx.static.footprints[r].ref not in base | risky and ctx.pose(r)[3] == int(Side.TOP)
    ]
    row = _pick(ctx.rng(kind, 0), rows, variant)
    if row is None:
        return [Skip(kind, variant, "flip", "no movable top-side passive outside decap and crystal roles")]
    fp = ctx.static.footprints[row]
    x, y, rot, _ = ctx.pose(row)
    moves = {row: (x, y, rot, int(Side.BOTTOM))}
    return [
        _base_defect(
            ctx,
            kind,
            variant,
            "flip",
            None,
            "SIDE",
            "SOFT",
            (fp.ref,),
            (fp.ref,),
            1,
            0,
            "count",
            placement=_apply(ctx.placement, moves),
            note=f"{fp.ref} flipped in place",
        )
    ]


GENERATORS: Final[dict[str, Callable[[BoardCtx, int], list[Result]]]] = {
    "decap_far": gen_decap_far,
    "crystal_far": gen_crystal_far,
    "loadcap_far": gen_loadcap_far,
    "overlap": gen_overlap,
    "outline_out": gen_outline_out,
    "keepout": gen_keepout,
    "anchor_pos": gen_anchor_pos,
    "anchor_rot": gen_anchor_rot,
    "tall_short": gen_tall_short,
    "flip_bottom": gen_flip_bottom,
}

RULE_OF_KIND: Final[dict[str, str]] = {
    "decap_far": "PROX-DECAP",
    "crystal_far": "PROX-CRIT",
    "loadcap_far": "PROX-CRIT",
    "overlap": "HARD-OVERLAP",
    "outline_out": "HARD-OUTLINE",
    "keepout": "HARD-KEEPOUT",
    "anchor_pos": "HARD-ANCHOR",
    "anchor_rot": "HARD-ANCHOR",
    "tall_short": "DFA-SPACE",
    "flip_bottom": "SIDE",
}


def generate(ctx: BoardCtx, kinds: Sequence[str] | None = None, variants: int = 2) -> list[Result]:
    """Every generator, ``variants`` distinct targets each, in a fixed order."""
    out: list[Result] = []
    for kind in sorted(GENERATORS) if kinds is None else kinds:
        for v in range(variants):
            out.extend(GENERATORS[kind](ctx, v))
    return out


# --------------------------------------------------------------------------- running and judging


RUN_PARAMS: Final = ("ESD-FIRST.mode=placement", "LOOP-AREA.mode=placement")
"""Parameter overrides of a recall run. A part move does not move copper, so the rules that measure along
copper when the net is routed (``auto``) would not see a moved part; the placement estimate does."""


def default_run_ruleset(ruleset: RuleSet) -> RuleSet:
    return replace(ruleset, rules=tuple(r for r in ruleset.rules if r.id not in EXCLUDED_RULES))


def lint_state(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    facts: Mapping[str, Any],
    ruleset: RuleSet,
) -> Mapping[str, Any]:
    """Lint body of an in-memory board with fixed facts (facts do not depend on poses or rule areas)."""
    rep: Report = lint_model(
        static,
        placement,
        routing,
        fab_doc=NO_FAB,
        intent_doc=intent,
        facts_provider=lambda *_a: facts,
        ruleset=ruleset,
        generated_at=FIXED_TIME,
    )
    return rep["body"]


def matches(defect: Defect, v: Mapping[str, Any]) -> bool:
    if v["rule"] != defect.rule or not set(defect.refs) <= set(v["refs"]):
        return False
    if defect.nets and not set(defect.nets) <= set(v.get("nets", ())):
        return False
    if defect.hint_has and defect.hint_has not in str(v.get("hint", "")):
        return False
    return not defect.ordered or v["refs"][0] == defect.refs[0]


def _key(v: Mapping[str, Any]) -> str:
    return str(v["id"])


def _value(v: Mapping[str, Any]) -> float:
    return float(v["measured"])


LOWER_IS_WORSE: Final = frozenset({"HIZ-SPACE"})
"""Rules whose measured value is a clearance: a smaller value is the worse finding."""


def _worse(rule: str, new: float, old: float) -> bool:
    return new < old if rule in LOWER_IS_WORSE else new > old


@dataclass(frozen=True)
class Outcome:
    detected: bool
    measured: float | None
    limit: float | None
    cross_talk: tuple[Mapping[str, Any], ...]
    """Violations (of any rule) that are new, changed or gone and do not count as the detection; each has
    ``change`` (new, changed, gone), ``rule``, ``refs`` and ``local`` (touches a moved part)."""
    detail: str = ""
    severity: float | None = None
    """Cost (SOFT) or magnitude in mm (HARD) of the matched violation."""


def evaluate(defect: Defect, before: Mapping[str, Any], after: Mapping[str, Any]) -> Outcome:
    """Compare two lint bodies. Detected: a matching violation that is new or whose measured value grew."""
    b = {_key(v): v for v in before["violations"]}
    a = {_key(v): v for v in after["violations"]}
    hit: Mapping[str, Any] | None = None
    for k in sorted(a):
        v = a[k]
        if matches(defect, v) and (k not in b or _worse(defect.rule, _value(v), _value(b[k]))):
            if hit is None or _worse(defect.rule, _value(v), _value(hit)):
                hit = v
    cross: list[Mapping[str, Any]] = []
    for k in sorted(set(a) | set(b)):
        v = a.get(k) or b[k]
        if hit is not None and matches(defect, v):
            continue  # another term of the same defect (a crystal has one term per clock pin)
        if k in a and k in b:
            change = "changed" if _value(a[k]) != _value(b[k]) else ""
        else:
            change = "new" if k in a else "gone"
        if not change:
            continue
        local = bool(set(v["refs"]) & set(defect.involved)) or bool(set(v.get("nets", ())) & set(defect.nets))
        cross.append({"change": change, "rule": v["rule"], "refs": list(v["refs"]), "local": local, "id": k})
    detail = ""
    if hit is None:
        unknown = [
            u for u in after["summary"].get("unknowns", ()) if set(u.get("refs", ())) & set(defect.refs)
        ]
        detail = "; ".join(f"{u['kind']}: {u['detail']}" for u in unknown[:3])
    return Outcome(
        hit is not None,
        None if hit is None else _value(hit),
        None if hit is None or hit.get("limit") is None else float(hit["limit"]),
        tuple(cross),
        detail,
        None if hit is None else float(hit["cost"] if "cost" in hit else hit.get("magnitude_mm", 0.0)),
    )


def reference_state(ctx: BoardCtx, defect: Defect, ruleset: RuleSet) -> Mapping[str, Any]:
    """Lint body the defect is compared with: the unmodified board, with the defect's intent if it has one."""
    if defect.reference_intent is None:
        return ctx.baseline
    cache: dict[int, Mapping[str, Any]] = ctx.__dict__.setdefault("_reference_cache", {})
    key = id(defect.reference_intent)
    if key not in cache:
        cache[key] = lint_state(
            ctx.static, ctx.placement, ctx.routing, defect.reference_intent, ctx.facts, ruleset
        )
    return cache[key]


def run_defect(ctx: BoardCtx, defect: Defect, ruleset: RuleSet) -> Outcome:
    after = lint_state(defect.static, defect.placement, defect.routing, defect.intent, ctx.facts, ruleset)
    return evaluate(defect, reference_state(ctx, defect, ruleset), after)


# --------------------------------------------------------------------------- aggregation


def summarise(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Recall per (kind, rule, magnitude) from run records (dicts with ``kind``, ``rule``, ``magnitude``,
    ``status`` in {detected, missed, skipped})."""
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in records:
        key = (str(r["kind"]), str(r["rule"]), str(r["magnitude"]))
        row = rows.setdefault(
            key,
            {"kind": key[0], "rule": key[1], "magnitude": key[2], "detected": 0, "missed": 0, "skipped": 0},
        )
        row[str(r["status"])] += 1
    out = list(rows.values())
    for row in out:
        n = row["detected"] + row["missed"]
        row["recall"] = None if n == 0 else row["detected"] / n
    return sorted(out, key=lambda r: (r["rule"], r["kind"], r["magnitude"]))


def courtyards_of(static: BoardStatic, placement: Placement, row: int) -> tuple[Polygon, ...]:
    """Mount-side courtyard polygons of a row on the board (for tests and rendering)."""
    top, bottom = courtyards_on_board(static, placement, row)
    return bottom if int(placement.side[row]) == int(Side.BOTTOM) else top


def _register_second_wave() -> None:
    from copperlint.tools import defects_m2  # imported here only: it imports this module

    GENERATORS.update(defects_m2.GENERATORS_M2)
    RULE_OF_KIND.update(defects_m2.RULE_OF_KIND_M2)
    from copperlint.tools import defects_mixed

    GENERATORS.update(defects_mixed.GENERATORS_MIXED)
    RULE_OF_KIND.update(defects_mixed.RULE_OF_KIND_MIXED)
    from copperlint.tools import defects_afe

    GENERATORS.update(defects_afe.GENERATORS_AFE)
    RULE_OF_KIND.update(defects_afe.RULE_OF_KIND_AFE)

    from copperlint.tools import defects_return

    GENERATORS.update(defects_return.GENERATORS_RETURN)
    RULE_OF_KIND.update(defects_return.RULE_OF_KIND_RETURN)
    from copperlint.tools import defects_interfaces

    GENERATORS.update(defects_interfaces.GENERATORS_INTERFACES)
    RULE_OF_KIND.update(defects_interfaces.RULE_OF_KIND_INTERFACES)

    from copperlint.tools import defects_switcher

    GENERATORS.update(defects_switcher.GENERATORS_SWITCHER)
    RULE_OF_KIND.update(defects_switcher.RULE_OF_KIND_SWITCHER)

    from copperlint.tools import defects_ms_next

    GENERATORS.update(defects_ms_next.GENERATORS_MS_NEXT)
    RULE_OF_KIND.update(defects_ms_next.RULE_OF_KIND_MS_NEXT)
    from copperlint.tools import defects_digital

    GENERATORS.update(defects_digital.GENERATORS_DIGITAL)
    RULE_OF_KIND.update(defects_digital.RULE_OF_KIND_DIGITAL)

    from copperlint.tools import defects_psu_next

    GENERATORS.update(defects_psu_next.GENERATORS_PSU_NEXT)
    RULE_OF_KIND.update(defects_psu_next.RULE_OF_KIND_PSU_NEXT)

    from copperlint.tools import defects_psu_analog

    GENERATORS.update(defects_psu_analog.GENERATORS_PSU_ANALOG)
    RULE_OF_KIND.update(defects_psu_analog.RULE_OF_KIND_PSU_ANALOG)

    from copperlint.tools import defects_guard_next

    GENERATORS.update(defects_guard_next.GENERATORS_GUARD_NEXT)
    RULE_OF_KIND.update(defects_guard_next.RULE_OF_KIND_GUARD_NEXT)

    from copperlint.tools import defects_gaps

    GENERATORS.update(defects_gaps.GENERATORS_GAPS)
    RULE_OF_KIND.update(defects_gaps.RULE_OF_KIND_GAPS)


_register_second_wave()
