"""Placement colour map: how the lint key would change if one part's origin moved to each point of a grid.

Pure and read only. The map is built on the placer's ``Evaluator``: every cell is priced from the rules'
``delta_cost`` (predicted), and the best cells are re-checked by a full evaluation (exact). Stored values
are ints only (nm, counts, micro-cost); floats stay inside the evaluator and are turned into ints once
(``cost_u``). Budgets count cells, never time, so the same inputs give the same bytes.

Copper does not move with a part, so the evaluator is built with ``loop_only``: rules that read copper, or
hold copper-dependent findings fixed, are not priced and are listed in ``not_repriced``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing, canonical_json
from copperlint.core.units import round_cost
from copperlint.rules.base import Move
from copperlint.rules.registry import RuleSet
from copperlint.solver.evaluate import Eval, Evaluator

__all__ = [
    "MAP_PITCHES_NM",
    "MAP_SCHEMA",
    "MAP_VERSION",
    "STATE_EXACT",
    "STATE_NONE",
    "STATE_OFF",
    "STATE_PREDICTED",
    "BBox",
    "MapRequest",
    "PlacementMap",
    "colour_index",
    "cost_u",
    "map_evaluator",
    "p95_clip",
    "placement_map",
]

MAP_VERSION = 0
MAP_SCHEMA = "copperlint/placement-map@0"
MAP_PITCHES_NM: tuple[int, ...] = (250_000, 500_000, 1_000_000, 2_000_000)

STATE_NONE = 0
STATE_OFF = 1
STATE_PREDICTED = 2
STATE_EXACT = 3

BBox = tuple[int, int, int, int]
"""``(x0, y0, x1, y1)`` nm, KiCad board frame, inclusive."""

_BOUND = 1 << 31
_MIN_RADIUS_NM = 1_000_000
_MAX_RADIUS_NM = 25_000_000
_MAX_EXACT = 32
_WHY_MAX = 3
_ROTATIONS = (0, 90_000, 180_000, 270_000)


@dataclass(frozen=True, slots=True)
class MapRequest:
    """One map: row, rotation (``None`` = current), grid pitch and radius, and the budgets in cells."""

    row: int
    rot: int | None = None
    pitch_nm: int = 500_000
    radius_nm: int = 8_000_000
    centre_nm: tuple[int, int] | None = None
    """Grid centre in the KiCad frame; default the part's current origin."""
    predict_cells: int | None = None
    exact_cells: int = 8
    max_cells: int = 4_225


@dataclass(frozen=True, slots=True)
class PlacementMap:
    state_hash: str
    ref: str
    row: int
    pose: tuple[int, int, int, int]
    """``(x, y, rot, side)`` board-local, the part's current pose."""
    rot: int
    """Rotation of every cell's move, millidegrees."""
    origin: tuple[int, int]
    pitch_nm: int
    pitch_raised_from: int | None
    i0: int
    j0: int
    nx: int
    ny: int
    state: tuple[int, ...]
    dc: tuple[int, ...]
    dm: tuple[int, ...]
    ds: tuple[int, ...]
    dh: tuple[int, ...]
    colour: tuple[int, ...]
    hard_down: tuple[int, ...]
    here: int | None
    clip: int
    exact: tuple[tuple[int, tuple[tuple[str, int], ...]], ...]
    not_repriced: tuple[str, ...]
    spent_predict: int
    spent_exact: int
    hard_drift: int
    soft_gap_max: int
    map_version: int = MAP_VERSION

    def body(self) -> dict[str, Any]:
        return {
            "schema": MAP_SCHEMA,
            "map_version": self.map_version,
            "state_hash": self.state_hash,
            "ref": self.ref,
            "row": self.row,
            "pose": {"x": self.pose[0], "y": self.pose[1], "rot": self.pose[2], "side": self.pose[3]},
            "rot": self.rot,
            "origin": list(self.origin),
            "pitch_nm": self.pitch_nm,
            "pitch_raised_from": self.pitch_raised_from,
            "i0": self.i0,
            "j0": self.j0,
            "nx": self.nx,
            "ny": self.ny,
            "state": list(self.state),
            "dc": list(self.dc),
            "dm": list(self.dm),
            "ds": list(self.ds),
            "dh": list(self.dh),
            "colour": list(self.colour),
            "hard_down": list(self.hard_down),
            "here": self.here,
            "clip": self.clip,
            "exact": [{"cell": c, "why": [[r, v] for r, v in why]} for c, why in self.exact],
            "not_repriced": list(self.not_repriced),
            "spent_predict": self.spent_predict,
            "spent_exact": self.spent_exact,
            "hard_drift": self.hard_drift,
            "soft_gap_max": self.soft_gap_max,
        }

    def to_bytes(self) -> bytes:
        return canonical_json(self.body(), allow_float=False)

    def cell_centre(self, k: int) -> tuple[int, int]:
        """KiCad-frame centre of cell ``k`` (row-major index)."""
        j, i = divmod(k, self.nx)
        return ((self.i0 + i) * self.pitch_nm, (self.j0 + j) * self.pitch_nm)


# --------------------------------------------------------------------------- pure int helpers


def cost_u(x: float) -> int:
    """Cost in micro-cost: one rounding (as the report), then an exact int."""
    return round(round_cost(x) * 1_000_000)


def p95_clip(values: Sequence[int]) -> int:
    """Nearest-rank 95th percentile of ``values`` (ints, any order); 0 when empty. One sort."""
    n = len(values)
    if n == 0:
        return 0
    a = sorted(values)
    return a[(95 * n + 99) // 100 - 1]


def colour_index(ds: int, clip: int) -> int:
    """Colour step 0..8 (4 = no change, below 4 better, above 4 worse), base-4 bands up to ``clip``."""
    if ds == 0 or clip <= 0:
        return 4
    a = min(abs(ds), clip)
    if 64 * a <= clip:
        k = 1
    elif 16 * a <= clip:
        k = 2
    elif 4 * a <= clip:
        k = 3
    else:
        k = 4
    return 4 - k if ds < 0 else 4 + k


def map_evaluator(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any] | None = None,
) -> Evaluator:
    """The evaluator a map needs: copper-dependent rules left out, no deferral, shaping on."""
    return Evaluator(
        static, placement, routing, intent, fab, ruleset, facts, loop_only=True, lazy=False, shaping=True
    )


# --------------------------------------------------------------------------- grid


def _grid(centre: tuple[int, int], pitch: int, r: int, box: BBox | None) -> tuple[int, int, int, int]:
    """``(i0, j0, nx, ny)``: the columns and rows around ``centre``, trimmed to the outline box."""
    ci = (2 * centre[0] + pitch) // (2 * pitch)
    cj = (2 * centre[1] + pitch) // (2 * pitch)
    i_lo, i_hi, j_lo, j_hi = ci - r, ci + r, cj - r, cj + r
    if box is not None:
        i_lo, i_hi = max(i_lo, -(-box[0] // pitch)), min(i_hi, box[2] // pitch)
        j_lo, j_hi = max(j_lo, -(-box[1] // pitch)), min(j_hi, box[3] // pitch)
    if i_hi < i_lo or j_hi < j_lo:
        return (i_lo, j_lo, 0, 0)
    return (i_lo, j_lo, i_hi - i_lo + 1, j_hi - j_lo + 1)


def _fit(
    centre: tuple[int, int], pitch: int, radius: int, cap: int, box: BBox | None
) -> tuple[int, tuple[int, int, int, int]]:
    """Raise the pitch to the next step while over the cell cap; at the last pitch cut the radius."""
    pitches = [p for p in MAP_PITCHES_NM if p >= pitch]
    for p in pitches:
        g = _grid(centre, p, radius // p, box)
        if g[2] * g[3] <= cap:
            return p, g
    p = pitches[-1]
    r = radius // p
    while True:
        g = _grid(centre, p, r, box)
        if g[2] * g[3] <= cap or r == 0:
            return p, g
        r -= 1


# --------------------------------------------------------------------------- the map


def placement_map(
    ev: Evaluator,
    req: MapRequest,
    *,
    state_hash: str,
    outline_box: BBox | None,
    locked: bool,
) -> PlacementMap:
    """Build the map for ``req.row``. ``ev`` is not changed. ``locked`` (and a row locked in the placement)
    is refused. ``outline_box`` is the board outline's bounding box in the KiCad frame, or ``None``."""
    if locked:
        raise ValueError("locked")
    if not (ev.loop_only and not ev.lazy and ev.track_shape):
        raise ValueError("evaluator must be built with loop_only=True, lazy=False, shaping=True")
    if not 0 <= req.row < ev.n:  # before any read of the row: a negative row would index another part
        raise ValueError(f"row {req.row} out of range")
    if bool(ev.base.locked[req.row]):
        raise ValueError("locked")
    if req.pitch_nm not in MAP_PITCHES_NM:
        raise ValueError(f"pitch must be one of {MAP_PITCHES_NM}")
    if not _MIN_RADIUS_NM <= req.radius_nm <= _MAX_RADIUS_NM:
        raise ValueError("radius must be 1..25 mm")
    if not 0 <= req.exact_cells <= _MAX_EXACT:
        raise ValueError(f"exact_cells must be 0..{_MAX_EXACT}")
    if req.max_cells < 1:
        raise ValueError("max_cells must be positive")
    row = req.row
    px, py, prot, pside = ev.pose(row)
    rot = prot if req.rot is None else req.rot
    if rot != prot and rot not in _ROTATIONS:
        raise ValueError(f"rotation must be the current one or one of {_ROTATIONS}")
    origin = ev.static.origin
    ox, oy = int(origin[0]), int(origin[1])
    here_pos = (ox + px, oy + py)
    centre = req.centre_nm if req.centre_nm is not None else here_pos
    pitch, (i0, j0, nx, ny) = _fit(centre, req.pitch_nm, req.radius_nm, req.max_cells, outline_box)
    ncell = nx * ny
    ci = (2 * centre[0] + pitch) // (2 * pitch)
    cj = (2 * centre[1] + pitch) // (2 * pitch)

    state = [STATE_NONE] * ncell
    dc = [0] * ncell
    dm = [0] * ncell
    ds = [0] * ncell
    dh = [0] * ncell
    moves: dict[int, Move] = {}
    order: list[tuple[int, int, int, int]] = []
    here: int | None = None
    for j in range(ny):
        for i in range(nx):
            k = j * nx + i
            cx, cy = (i0 + i) * pitch, (j0 + j) * pitch
            lx, ly = cx - ox, cy - oy
            if abs(lx) >= _BOUND or abs(ly) >= _BOUND:
                state[k] = STATE_OFF
                continue
            moves[k] = Move(rows=(row,), x=(lx,), y=(ly,), rot=(rot,), side=(pside,))
            order.append(((i0 + i - ci) ** 2 + (j0 + j - cj) ** 2, j, i, k))
            if rot == prot and (cx, cy) == here_pos:
                here = k
    order.sort()

    budget = len(order) if req.predict_cells is None else max(0, min(req.predict_cells, len(order)))
    spent_predict = 0
    for _d2, _j, _i, k in order[:budget]:
        e = ev.evaluate(moves[k], forbid_hard_increase=True, exact=True, shaping=True)
        state[k] = STATE_PREDICTED
        dc[k], dm[k] = e.dc, e.dm
        if not e.rejected:
            ds[k], dh[k] = cost_u(e.dsoft), cost_u(e.dshape)
        spent_predict += 1
    d2_of = {k: d2 for d2, _j, _i, k in order}
    pred_hard = {k: (dc[k], dm[k]) for k, s in enumerate(state) if s == STATE_PREDICTED}

    # exact pass
    cands = [
        (dc[k], dm[k], ds[k], dh[k], d2_of[k], k // nx, k % nx, k)
        for k, s in enumerate(state)
        if s == STATE_PREDICTED and (dc[k], dm[k]) <= (0, 0)
    ]
    cands.sort()
    picks = [c[-1] for c in cands[: req.exact_cells]]
    exact: list[tuple[int, tuple[tuple[str, int], ...]]] = []
    hard_drift = 0
    soft_gap_max = 0
    if picks:
        base = ev.full_score()
        base_u = cost_u(base.soft)
        for k in picks:
            e: Eval = ev.evaluate(moves[k], forbid_hard_increase=True, exact=True, shaping=True)
            fork = ev.fork()
            fork.apply(moves[k])
            s = fork.full_score()
            xc, xm = s.hard_count - base.hard_count, s.hard_magnitude - base.hard_magnitude
            xs = cost_u(s.soft) - base_u
            if (xc, xm) != pred_hard[k]:
                hard_drift += 1
            soft_gap_max = max(soft_gap_max, abs(xs - ds[k]))
            dc[k], dm[k], ds[k] = xc, xm, xs
            state[k] = STATE_EXACT
            parts = [(rid, cost_u(v)) for rid, _c, _m, v in e.by_rule if v]
            parts = [p for p in parts if p[1]]
            parts.sort(key=lambda p: (-abs(p[1]), p[0]))
            exact.append((k, tuple(parts[:_WHY_MAX])))

    # clip and colour
    colour = [4] * ncell
    hard_down: list[int] = []
    computed = [k for k, s in enumerate(state) if s in (STATE_PREDICTED, STATE_EXACT)]
    clip = p95_clip([abs(ds[k]) for k in computed if (dc[k], dm[k]) == (0, 0) and ds[k] != 0])
    for k in computed:
        h = (dc[k], dm[k])
        if h > (0, 0):
            colour[k] = -1
        elif h < (0, 0):
            colour[k] = 0
            hard_down.append(k)
        else:
            colour[k] = colour_index(ds[k], clip)

    return PlacementMap(
        state_hash=state_hash,
        ref=ev.static.footprints[row].ref,
        row=row,
        pose=(px, py, prot, pside),
        rot=rot,
        origin=(ox, oy),
        pitch_nm=pitch,
        pitch_raised_from=req.pitch_nm if pitch != req.pitch_nm else None,
        i0=i0,
        j0=j0,
        nx=nx,
        ny=ny,
        state=tuple(state),
        dc=tuple(dc),
        dm=tuple(dm),
        ds=tuple(ds),
        dh=tuple(dh),
        colour=tuple(colour),
        hard_down=tuple(hard_down),
        here=here,
        clip=clip,
        exact=tuple(exact),
        not_repriced=tuple(sorted(ev.frozen_cost)),
        spent_predict=spent_predict,
        spent_exact=len(picks),
        hard_drift=hard_drift,
        soft_gap_max=soft_gap_max,
    )
