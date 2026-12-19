"""Greedy polish: fix-driven candidates from the lint, then best-improvement local probes per row.

A candidate is accepted when it lowers ``(hard_count, hard_magnitude)`` lexicographically, or leaves them
equal and lowers the lint soft cost by more than ``tau`` (or leaves it within ``tau`` and lowers the shaping
term by more than ``tau``). The lint key therefore never gets worse by more than ``tau`` per accepted move,
and HARD never rises. Deferred rules are priced exactly here.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from copperlint.core.units import deg_to_mdeg, mm_to_nm
from copperlint.rules.base import FixAction, Move, Rule, Violation
from copperlint.solver.evaluate import HardFindings
from copperlint.solver.place.constraints import Constraints
from copperlint.solver.place.evaluator import Eval
from copperlint.solver.place.explain import Recorder
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.groups import Group
from copperlint.solver.place.legalise import Occupancy, legalise_row
from copperlint.solver.place.moves import DIRECTIONS, Mover
from copperlint.solver.place.objective import Objective

PROBE_STEPS = (1, 2, 4, 8)


def tolerance(soft: float) -> float:
    return 1e-9 * max(1.0, abs(soft))


def accepts(ev: Eval, tau: float) -> bool:
    """Polish acceptance (see the module docstring)."""
    if ev.rejected:
        return False
    if ev.hard < (0, 0):
        return True
    if ev.hard == (0, 0):
        return ev.dsoft < -tau or (ev.dsoft <= tau and ev.dshape < -tau)
    return False


def _rank(ev: Eval) -> tuple[int, int, float, float]:
    return (ev.dc, ev.dm, ev.dsoft, ev.dshape)


def _ref_rows(obj: Objective) -> dict[str, int]:
    seen: dict[str, int] = {}
    dup: set[str] = set()
    for i, fp in enumerate(obj.static.footprints):
        if fp.ref in seen:
            dup.add(fp.ref)
        seen[fp.ref] = i
    return {r: i for r, i in seen.items() if r not in dup}


class Polisher:
    def __init__(
        self,
        obj: Objective,
        cons: Constraints,
        shapes: Shapes,
        mover: Mover,
        groups: Sequence[Group],
        rec: Recorder,
        *,
        rows: Collection[int] | None = None,
    ) -> None:
        self.obj, self.cons, self.shapes, self.mover, self.rec = obj, cons, shapes, mover, rec
        self.groups = tuple(groups)
        self.rows = None if rows is None else frozenset(rows)
        self.refs = _ref_rows(obj)
        self.occ = Occupancy(shapes, obj)
        self.found = HardFindings(obj)
        """The HARD findings, kept in step move by move (a full evaluation per fix would dominate)."""

    # ------------------------------------------------------------------ fix actions

    def _candidates(self, a: FixAction) -> list[Move] | str:
        args = a.args
        row = self._row_of(a)
        if row is None:
            return []
        m = self.mover
        if a.tool in ("nudge", "move_inward", "move_out"):
            mv = m.translate(
                row, mm_to_nm(float(args.get("dx_mm", 0))), mm_to_nm(float(args.get("dy_mm", 0)))
            )
            return [mv] if mv else []
        if a.tool == "move_to":
            ox, oy = self.obj.static.origin
            mv = m.pose_move(row, mm_to_nm(float(args["x_mm"])) - ox, mm_to_nm(float(args["y_mm"])) - oy)
            return [mv] if mv else []
        if a.tool == "rotate":
            rot = deg_to_mdeg(float(args["rot_deg"]))
            return [mv for mv in (m.rotate(row, rot), m.rotate_centred(row, rot)) if mv]
        if a.tool == "place_adjacent":
            target = self.refs.get(str(args.get("target_ref")))
            if target is None:
                return []
            pin = args.get("target_pin")
            return m.adjacent_candidates(row, target, str(pin) if pin is not None else None)
        if a.tool == "swap":
            target = self.refs.get(str(args.get("target_ref")))
            if target is None:
                return []
            return [mv for mv in (m.swap(row, target), m.swap(row, target, turn=True)) if mv]
        if a.tool == "legalise":
            return "legalise"
        return []

    def _row_of(self, a: FixAction) -> int | None:
        """The row the action moves, named by ``id`` or by ``ref``."""
        cid, ref = a.args.get("id"), a.args.get("ref")
        if cid is not None:
            return self.obj.static.index.get(str(cid))
        return self.refs.get(str(ref)) if ref is not None else None

    def _try_first(self, cands: Sequence[Move], kind: str) -> bool:
        tau = tolerance(self.obj.soft)
        for mv in cands:
            if not self.rec.spend():
                return False
            ev = self.obj.evaluate(mv, forbid_hard_increase=True, exact=True, reject_above=tau)
            if accepts(ev, tau):
                self.rec.commit(self.obj, kind, mv, ev)
                self.occ.update(mv.rows[0], self.obj.pose(mv.rows[0]))
                for r in mv.rows[1:]:
                    self.occ.update(r, self.obj.pose(r))
                return True
        return False

    def _actionable(self, row: int | None) -> bool:
        return row is not None and self.cons.movable(row) and (self.rows is None or row in self.rows)

    def _fix_violations(self) -> list[tuple[Rule, Violation]]:
        """The full evaluation the fix pass walks (HARD first, then rule order; report order inside a rule).
        A HARD rule none of whose kept findings names a row the pass may move is not evaluated: every fix
        action of a finding names one of the finding's own parts, so its fixes would all be refused (the
        accepted moves are the same; on a scoped run most HARD findings are other parts' and this skips the
        slowest evaluations)."""
        obj = self.obj
        index = obj.static.index
        need = {
            rule_id
            for rule_id, ids, _m in self.found.findings()
            if any(self._actionable(index.get(k)) for k in ids)
        }
        soft = obj.config.polish_soft_fixes
        out: list[tuple[Rule, Violation]] = []
        for s in obj.slots:
            if (s.tier == "HARD" and s.rule.id not in need) or (s.tier != "HARD" and not soft):
                continue
            out.extend((s.rule, v) for v in obj.rule_violations(s.rule.id))
        out.sort(key=lambda rv: 0 if rv[0].tier == "HARD" else 1)  # stable: rule id order inside a tier
        return out

    def fix_pass(self) -> int:
        """One pass over the lint's violations (HARD first, then rule id order); returns accepted count."""
        obj = self.obj
        found = self._fix_violations()
        accepted = 0
        for rule, v in found:
            if self.rec.exhausted:
                break
            for a in rule.fix_actions(v):
                if self.rows is not None:
                    ref = self._row_of(a)
                    if ref is None or ref not in self.rows:
                        continue
                cands = self._candidates(a)
                if cands == "legalise":
                    row = self._row_of(a)
                    # the site search takes only a site that lowers HARD, and moving a row changes only the
                    # HARD findings that name it: a row named by none (a SOFT finding's part) has no such
                    # site, and its search would price every free candidate for nothing
                    if row is not None and self.cons.movable(row) and self.found.involving(row):
                        before = obj.key()
                        res = legalise_row(
                            obj,
                            self.cons,
                            self.shapes,
                            self.occ,
                            self.rec,
                            row,
                            max_candidates=obj.config.legalise_max_candidates,
                            kind="fix:legalise",
                        )
                        if res and obj.key()[:2] < before[:2]:
                            accepted += 1
                            break
                    continue
                assert isinstance(cands, list)
                if self._try_first(cands, f"fix:{a.tool}"):
                    accepted += 1
                    break
        return accepted

    # ------------------------------------------------------------------ probes

    def _row_probes(self, row: int) -> list[tuple[str, Move]]:
        cons, m, g = self.cons, self.mover, self.cons.grid
        out: list[tuple[str, Move]] = []
        if cons.movable(row):
            for k in PROBE_STEPS:
                for dx, dy in DIRECTIONS:
                    mv = m.translate(row, dx * k * g, dy * k * g)
                    if mv:
                        out.append(("translate", mv))
            cur = self.obj.rot[row]
            for rot in cons.rot_sets[row]:
                if rot != cur:
                    for mv in (m.rotate(row, rot), m.rotate_centred(row, rot)):
                        if mv:
                            out.append(("rotate", mv))
            for other in m.partners.get(row, ()):
                if self.rows is not None and other not in self.rows:
                    continue
                for turn in (False, True):
                    mv = m.swap(row, other, turn=turn)
                    if mv:
                        out.append(("swap", mv))
        for grp in self.groups:
            if grp.lead != row:
                continue
            for k in PROBE_STEPS:
                for dx, dy in DIRECTIONS:
                    mv = m.group_move(grp, dx * k * g, dy * k * g)
                    if mv:
                        out.append(("group", mv))
            for drot in (90_000, 180_000, 270_000):
                mv = m.group_move(grp, 0, 0, drot)
                if mv:
                    out.append(("group", mv))
        return out

    def probe_pass(self) -> int:
        accepted = 0
        n = self.obj.n
        for row in range(n):
            if self.rec.exhausted:
                break
            if self.rows is not None and row not in self.rows:
                continue
            probes = self._row_probes(row)
            if not probes:
                continue
            tau = tolerance(self.obj.soft)
            best: tuple[str, Move, Eval] | None = None
            for kind, mv in probes:
                if not self.rec.spend():
                    break
                ev = self.obj.evaluate(mv, forbid_hard_increase=True, exact=True, reject_above=tau)
                if accepts(ev, tau) and (best is None or _rank(ev) < _rank(best[2])):
                    best = (kind, mv, ev)
            if best is not None:
                self.rec.commit(self.obj, best[0], best[1], best[2])
                for r in best[1].rows:
                    self.occ.update(r, self.obj.pose(r))
                accepted += 1
        return accepted

    # ------------------------------------------------------------------ stage

    def run(self) -> str:
        """Passes until one accepts nothing or a budget ends. Returns the stop reason."""
        for _ in range(self.obj.config.polish_max_passes):
            if self.rec.exhausted:
                return self.rec.stop_reason()
            a = self.fix_pass()
            b = self.probe_pass()
            if a + b == 0:
                return "converged"
        return self.rec.stop_reason() if self.rec.exhausted else "budget"
