"""The compact step: rigid translations of whole placed bodies toward the parts on the board.

Each body, the farthest from the centre of the parts on the board first, tries steps toward that centre and
then toward the bodies it is tied to: half the way, halved down to one grid step, the first accepted one
winning. A step is accepted when no HARD count or magnitude rises (routed HARD findings the loop
leaves out included, checked after the move and undone when they grow) and the placer's objective (soft and
shaping) falls. Passes go on until one accepts nothing (``COMPACT_PASSES`` at most). No random numbers.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import Move
from copperlint.rules.registry import RuleSet
from copperlint.solver.assemble.body import Frame, centroid
from copperlint.solver.assemble.routed import routed_hard, routed_key
from copperlint.solver.place.config import PlaceConfig
from copperlint.solver.place.constraints import grid_of
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.objective import Objective

__all__ = ["COMPACT_PASSES", "TIED_KEEP", "CompactBody", "CompactResult", "compact_bodies"]

COMPACT_PASSES: Final = 4
"""Passes over all bodies, at most (heuristic)."""
TIED_KEEP: Final = 3
"""Tied bodies a body steps toward, besides the centre of the parts on the board (heuristic)."""
MIN_GAIN: Final = 1e-9


@dataclass(frozen=True, slots=True)
class CompactBody:
    id: str
    rows: tuple[int, ...]
    tied: tuple[str, ...] = ()
    """Ids of the bodies it shares the most pins with, most first."""


@dataclass(frozen=True, slots=True)
class CompactResult:
    poses: Mapping[int, Frame]
    """New poses of the members that moved."""
    moved: int
    """Bodies moved."""
    evaluated: int
    hard: int
    soft: float
    spread_before: float | None
    """PLACE-SPREAD's hull area over its parts' courtyard area; ``None`` when the rule does not run."""
    spread_after: float | None
    out_of_budget: bool
    time_capped: bool


def _spread(obj: Objective) -> float | None:
    for slot in obj.slots:
        if slot.rule.id == "PLACE-SPREAD":
            area = getattr(slot.state, "area", 0)
            base = getattr(slot.state, "baseline", 0)
            return area / base if base > 0 else None
    return None


def _centre(shapes: Shapes, pl: Placement, rows: Sequence[int]) -> tuple[int, int]:
    """Area-weighted centre of the courtyard boxes of ``rows``."""
    area = sx = sy = 0
    for r in rows:
        b = shapes.both(r, int(pl.x[r]), int(pl.y[r]), int(pl.rot[r]), int(pl.side[r]))
        if b is None:
            b = (int(pl.x[r]), int(pl.y[r]), int(pl.x[r]), int(pl.y[r]))
        a = max(1, (b[2] - b[0]) * (b[3] - b[1]))
        area += a
        sx += a * ((b[0] + b[2]) // 2)
        sy += a * ((b[1] + b[3]) // 2)
    return sx // area, sy // area


def _steps(dx: int, dy: int, grid: int) -> list[tuple[int, int]]:
    """Grid-snapped steps along ``(dx, dy)``: half the way, then halved down to one grid step."""
    length = max(abs(dx), abs(dy))
    if length == 0:
        return []
    n = (length // 2 + grid // 2) // grid
    out: list[tuple[int, int]] = []
    while n >= 1:
        sx, sy = ((abs(d) * n * grid + length // 2) // length for d in (dx, dy))
        vx = (sx + grid // 2) // grid * grid
        vy = (sy + grid // 2) // grid * grid
        out.append((vx if dx >= 0 else -vx, vy if dy >= 0 else -vy))
        n //= 2
    return out


def compact_bodies(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    ruleset: RuleSet,
    facts: Mapping[str, Any],
    bodies: Sequence[CompactBody],
    *,
    allowed: Callable[[Placement, Sequence[int]], bool],
    budget: int,
    clock: Callable[[], float] | None = None,
    time_cap_s: float | None = None,
) -> CompactResult:
    """Translate ``bodies`` (every one of them may move). ``allowed``: a last say on a trial placement's
    moved rows (their regions). ``budget``: candidates evaluated at most."""
    obj = Objective.create(
        static, placement, routing, intent, fab, ruleset, facts, PlaceConfig(drift_check="off")
    )
    shapes = Shapes(static)
    grid = grid_of(static, intent)[0]
    by_id = {b.id: b for b in bodies}
    spread_before = _spread(obj)
    routed = routed_key(routed_hard(obj))
    start = None if clock is None or time_cap_s is None else clock()
    evaluated = 0
    out_of_budget = time_capped = False
    moved: set[str] = set()

    def stop() -> bool:
        nonlocal out_of_budget, time_capped
        if evaluated >= budget:
            out_of_budget = True
        elif start is not None and clock is not None and clock() - start >= (time_cap_s or 0.0):
            time_capped = True
        return out_of_budget or time_capped

    def try_body(body: CompactBody) -> bool:
        nonlocal evaluated, routed
        pl = obj.placement
        here = _centre(shapes, pl, body.rows)
        targets = [centroid(static, pl, facts, set())]
        targets += [_centre(shapes, pl, by_id[o].rows) for o in body.tied if o in by_id]
        rows = body.rows
        back = tuple((int(pl.x[r]), int(pl.y[r])) for r in rows)
        rot = tuple(int(pl.rot[r]) for r in rows)
        side = tuple(int(pl.side[r]) for r in rows)
        for tx, ty in targets:
            for vx, vy in _steps(tx - here[0], ty - here[1], grid):
                if stop():
                    return False
                move = Move(rows, tuple(x + vx for x, _ in back), tuple(y + vy for _, y in back), rot, side)
                evaluated += 1
                ev = obj.evaluate(move, forbid_hard_increase=True)
                if ev.rejected or ev.dc > 0 or ev.dm > 0 or ev.dsoft + ev.dshape >= -MIN_GAIN:
                    continue
                x, y = pl.x.copy(), pl.y.copy()
                for r, mx, my in zip(rows, move.x, move.y, strict=True):
                    x[r], y[r] = mx, my
                if not allowed(Placement(x, y, pl.rot, pl.side, pl.locked, pl.outline), rows):
                    continue
                obj.apply(move, ev)
                after = routed_key(routed_hard(obj))
                if (
                    after[0] > routed[0] or after[1] > routed[1]
                ):  # routed HARD count or magnitude rose: take the step back
                    obj.apply(Move(rows, tuple(x for x, _ in back), tuple(y for _, y in back), rot, side))
                    continue
                routed = after
                return True
        return False

    for _ in range(COMPACT_PASSES):
        pl = obj.placement
        mid = centroid(static, pl, facts, set())
        dist: dict[str, int] = {}
        for b in bodies:
            cx, cy = _centre(shapes, pl, b.rows)
            dist[b.id] = (cx - mid[0]) ** 2 + (cy - mid[1]) ** 2
        any_moved = False
        for body in sorted(bodies, key=lambda b: (-dist[b.id], b.id)):
            if stop():
                break
            if try_body(body):
                moved.add(body.id)
                any_moved = True
        if not any_moved or out_of_budget or time_capped:
            break

    end = obj.placement
    poses = {
        r: (int(end.x[r]), int(end.y[r]), int(end.rot[r]))
        for b in bodies
        for r in b.rows
        if int(end.x[r]) != int(placement.x[r]) or int(end.y[r]) != int(placement.y[r])
    }
    return CompactResult(
        dict(sorted(poses.items())),
        len(moved),
        evaluated,
        obj.hard_count,
        obj.soft,
        spread_before,
        _spread(obj),
        out_of_budget,
        time_capped,
    )
