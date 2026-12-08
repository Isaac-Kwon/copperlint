"""Optional annealing stage (off by default). Search value = lint soft + scaled shaping; HARD never rises.

Temperature steps use repeated multiplication, the acceptance uses the decimal ``-ln`` table, and every
random draw comes from the run's generator, so the accepted-move sequence is a function of the seed.
"""

from __future__ import annotations

from collections.abc import Sequence

from copperlint.rules.base import Move
from copperlint.solver.place.accept import INV_LN2, accept
from copperlint.solver.place.constraints import Constraints
from copperlint.solver.place.explain import Recorder
from copperlint.solver.place.geom import outline_box
from copperlint.solver.place.groups import Group
from copperlint.solver.place.moves import Mover
from copperlint.solver.place.objective import Objective
from copperlint.solver.rng import Rng

MIX = (("translate", 500), ("rotate", 150), ("swap", 150), ("group", 150))
SAMPLES = 200


class _Annealer:
    def __init__(
        self,
        obj: Objective,
        cons: Constraints,
        mover: Mover,
        groups: Sequence[Group],
        rec: Recorder,
        rng: Rng,
    ) -> None:
        self.obj, self.cons, self.mover, self.rec, self.rng = obj, cons, mover, rec, rng
        self.rows = [r for r in range(obj.n) if cons.movable(r)]
        self.groups = [g for g in groups if sum(1 for r in g.members if not cons.frozen(r)) >= 2]
        self.swappable = [r for r in self.rows if mover.partners.get(r)]
        kinds: list[tuple[str, int]] = []
        for kind, w in MIX:
            if kind == "group" and not self.groups:
                continue
            if kind == "swap" and not self.swappable:
                continue
            if kind in ("translate", "rotate") and not self.rows:
                continue
            kinds.append((kind, w))
        self.kinds = kinds
        ob = outline_box(obj.base.outline)
        self.r0 = max(2 * cons.grid, cons.snap_x(max(ob[2] - ob[0], ob[3] - ob[1]) // 4))
        self.radius = self.r0

    def draw(self) -> Move | None:
        """One random legal candidate (``None`` when the drawn move is a no-op or illegal)."""
        rng, cons, m = self.rng, self.cons, self.mover
        kind = self.kinds[rng.choice_index([w for _, w in self.kinds])][0]
        g = cons.grid
        q = max(1, self.radius // g)
        if kind == "translate":
            row = self.rows[rng.below(len(self.rows))]
            dx, dy = (rng.below(2 * q + 1) - q) * g, (rng.below(2 * q + 1) - q) * g
            return m.translate(row, dx, dy)
        if kind == "rotate":
            row = self.rows[rng.below(len(self.rows))]
            rots = cons.rot_sets[row]
            rot = rots[rng.below(len(rots))]
            return m.rotate_centred(row, rot) if rng.below(2) else m.rotate(row, rot)
        if kind == "swap":
            a = self.swappable[rng.below(len(self.swappable))]
            ps = m.partners[a]
            return m.swap(a, ps[rng.below(len(ps))], turn=bool(rng.below(2)))
        grp = self.groups[rng.below(len(self.groups))]
        dx, dy = (rng.below(2 * q + 1) - q) * g, (rng.below(2 * q + 1) - q) * g
        drot = (0, 90_000, 180_000, 270_000)[rng.below(4)] if rng.below(4) == 0 else 0
        return m.group_move(grp, dx, dy, drot)

    def start_temperature(self) -> float:
        deltas: list[float] = []
        for _ in range(SAMPLES):
            mv = self.draw()
            if mv is None or not self.rec.spend():
                continue
            ev = self.obj.evaluate(mv, forbid_hard_increase=True, exact=False)
            d = ev.dsoft + self.obj.config.shaping_scale * ev.dshape
            if not ev.rejected and d > 0.0:
                deltas.append(d)
        if not deltas:
            return 1e-6
        deltas.sort()
        return deltas[len(deltas) // 2] * INV_LN2


def anneal(
    obj: Objective,
    cons: Constraints,
    mover: Mover,
    groups: Sequence[Group],
    rec: Recorder,
    rng: Rng,
) -> str:
    """Run the schedule. Returns the stop reason. The caller compares incumbents (levels end here too)."""
    cfg = obj.config
    a = _Annealer(obj, cons, mover, groups, rec, rng)
    if not a.kinds:
        return "converged"
    per_level = max(1, cfg.anneal_moves_per_row * len(a.rows) // cfg.anneal_levels)
    temp = a.start_temperature()
    best_key = obj.key()
    best_shape = obj.shape()
    best_poses = obj.snapshot()
    for level in range(cfg.anneal_levels):
        a.radius = a.r0 - (a.r0 - 2 * cons.grid) * level // max(1, cfg.anneal_levels - 1)
        for _ in range(per_level):
            mv = a.draw()
            if mv is None:
                continue
            if not rec.spend():
                _settle(obj, best_key, best_shape, best_poses)
                return rec.stop_reason()
            ev = obj.evaluate(mv, forbid_hard_increase=True, exact=False)
            if ev.rejected:
                continue
            d = ev.dsoft + cfg.shaping_scale * ev.dshape
            u = rng.next() >> 48
            if ev.hard < (0, 0) or (ev.hard == (0, 0) and accept(d, temp, u)):
                rec.commit(obj, "anneal", mv, ev)
        obj.refresh_deferred()
        key, shape = obj.key(), obj.shape()
        if _better(key, shape, best_key, best_shape):
            best_key, best_shape, best_poses = key, shape, obj.snapshot()
        temp = temp * cfg.alpha
    _settle(obj, best_key, best_shape, best_poses)
    return "converged"


def _better(key: tuple[int, int, float], shape: float, ref: tuple[int, int, float], ref_shape: float) -> bool:
    if key[:2] != ref[:2]:
        return key[:2] < ref[:2]
    tau = 1e-9 * max(1.0, abs(ref[2]))
    if abs(key[2] - ref[2]) > tau:
        return key[2] < ref[2]
    return shape < ref_shape - tau


def _settle(
    obj: Objective,
    best_key: tuple[int, int, float],
    best_shape: float,
    poses: tuple[tuple[int, int, int, int], ...],
) -> None:
    """Return to the best state seen at a level end if the current one is worse."""
    obj.refresh_deferred()
    if _better(best_key, best_shape, obj.key(), obj.shape()):
        obj.set_poses(poses)
