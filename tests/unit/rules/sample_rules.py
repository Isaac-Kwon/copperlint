"""Two small rules and board builders for engine tests. Arithmetic on Placement only; no geometry kernel."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Net,
    Outline,
    Placement,
    Polygon,
    Routing,
    StackUp,
)
from copperlint.rules.base import (
    Delta,
    FixAction,
    Move,
    Param,
    Priority,
    RuleContext,
    RuleState,
    Tier,
    Violation,
)


def square(half: int) -> Polygon:
    return Polygon(np.array([[-half, -half], [half, -half], [half, half], [-half, half]]))


def make_board(
    n: int, *, plane_nets: bool = False, outline_half: int = 50_000_000
) -> tuple[BoardStatic, Placement, Routing]:
    fps = tuple(
        Footprint(
            ref=f"R{i}",
            fp_uuid=f"9b0f3e11-0000-4000-8000-{i:012d}",
            lib_id="Resistor_SMD:R_0603",
            symbol_path=f"/5d1e7c2a-0000-4000-8000-{i:012d}",
            pads=(),
            courtyard_mount=(square(1_000_000),),
        )
        for i in range(n)
    )
    fps = tuple(sorted(fps, key=lambda f: f.key))
    nets = (Net("+3V3", plane_net=plane_nets), Net("GND", plane_net=plane_nets), Net("SIG"))
    static = BoardStatic(fps, nets, StackUp((), 1_600_000))
    xs = np.array([(i * 2_300_000) % 20_000_000 - 10_000_000 for i in range(n)])
    ys = np.array([(i * 3_100_000) % 16_000_000 - 8_000_000 for i in range(n)])
    placement = Placement(
        x=xs,
        y=ys,
        rot=np.zeros(n, dtype=np.int64),
        side=np.zeros(n, dtype=np.int8),
        locked=np.zeros(n, dtype=np.bool_),
        outline=Outline(square(outline_half)),
    )
    return static, placement, Routing()


@dataclass(frozen=True)
class PosState(RuleState):
    keys: tuple[str, ...]
    refs: tuple[str, ...]
    xs: tuple[int, ...]
    ys: tuple[int, ...]
    weight: float
    norm: int


def _positions(static: BoardStatic, placement: Placement, weight: float) -> PosState:
    area = 0
    for fp in static.footprints:
        for poly in fp.courtyard_mount:
            p = poly.pts.astype(object)
            q = np.roll(p, -1, axis=0)
            area += abs(int(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, q, strict=True)))) // 2
    return PosState(
        tuple(f.key for f in static.footprints),
        tuple(f.ref for f in static.footprints),
        tuple(int(v) for v in placement.x),
        tuple(int(v) for v in placement.y),
        weight,
        max(1, math.isqrt(area)),
    )


def _moved(state: PosState, move: Move) -> PosState:
    xs, ys = list(state.xs), list(state.ys)
    for r, x, y in zip(move.rows, move.x, move.y, strict=True):
        xs[r], ys[r] = x, y
    return PosState(state.keys, state.refs, tuple(xs), tuple(ys), state.weight, state.norm)


class MinDistance:
    """HARD: two parts whose Chebyshev centre distance is under the limit; magnitude = shortfall."""

    id = "TEST-MINDIST"
    tier: Tier = "HARD"
    version = 1
    default_priority: Priority | None = None
    params: Mapping[str, Param] = {"limit_mm": Param(4.0, "mm", "test default")}
    needs: frozenset[str] = frozenset()
    LIMIT = 4_000_000

    @staticmethod
    def _short(ax: int, ay: int, bx: int, by: int) -> int:
        return max(0, MinDistance.LIMIT - max(abs(ax - bx), abs(ay - by)))

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        s = _positions(static, placement, ctx.weight)
        out: list[Violation] = []
        for i in range(len(s.keys)):
            for j in range(i + 1, len(s.keys)):
                m = self._short(s.xs[i], s.ys[i], s.xs[j], s.ys[j])
                if m > 0:
                    out.append(
                        Violation(
                            self.id,
                            (s.keys[i], s.keys[j]),
                            (s.refs[i], s.refs[j]),
                            "",
                            self.LIMIT - m,
                            self.LIMIT,
                            "mm",
                            ((s.xs[i] + s.xs[j]) // 2, (s.ys[i] + s.ys[j]) // 2),
                            magnitude=m,
                            side="top",
                        )
                    )
        return out

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _positions(static, placement, ctx.weight)

    def _contribution(self, s: PosState, rows: set[int]) -> tuple[int, int]:
        count = mag = 0
        for i in range(len(s.keys)):
            for j in range(i + 1, len(s.keys)):
                if i in rows or j in rows:
                    m = self._short(s.xs[i], s.ys[i], s.xs[j], s.ys[j])
                    count += m > 0
                    mag += m
        return count, mag

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, PosState)
        rows = set(move.rows)
        c0, m0 = self._contribution(state, rows)
        c1, m1 = self._contribution(_moved(state, move), rows)
        return Delta(c1 - c0, m1 - m0, 0.0)

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, PosState)
        return _moved(state, move)

    def hint(self, v: Violation) -> str:
        return f"Move {v.refs[0]} or {v.refs[1]} apart."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("nudge", {"ref": v.refs[0], "dx_mm": 0.0, "dy_mm": 0.0})]


class Spread:
    """SOFT: Manhattan distance from the board origin beyond a limit, normalised by the limit."""

    id = "TEST-SPREAD"
    tier: Tier = "SOFT"
    version = 1
    default_priority: Priority | None = Priority.P2
    params: Mapping[str, Param] = {"limit_mm": Param(10.0, "mm", "test default")}
    needs: frozenset[str] = frozenset()
    LIMIT = 10_000_000

    @staticmethod
    def _cost(x: int, y: int) -> float:
        return max(0, abs(x) + abs(y) - Spread.LIMIT) / Spread.LIMIT

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]:
        s = _positions(static, placement, ctx.weight)
        out: list[Violation] = []
        for i, key in enumerate(s.keys):
            c = self._cost(s.xs[i], s.ys[i])
            if c > 0:
                out.append(
                    Violation(
                        self.id,
                        (key,),
                        (s.refs[i],),
                        "",
                        abs(s.xs[i]) + abs(s.ys[i]),
                        self.LIMIT,
                        "mm",
                        (s.xs[i], s.ys[i]),
                        cost=c,
                    )
                )
        return out

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState:
        return _positions(static, placement, ctx.weight)

    def delta_cost(self, state: RuleState, move: Move) -> Delta:
        assert isinstance(state, PosState)
        terms = [
            state.weight * (self._cost(x, y) - self._cost(state.xs[r], state.ys[r]))
            for r, x, y in zip(move.rows, move.x, move.y, strict=True)
        ]
        return Delta(0, 0, math.fsum(terms))

    def apply(self, state: RuleState, move: Move) -> RuleState:
        assert isinstance(state, PosState)
        return _moved(state, move)

    def hint(self, v: Violation) -> str:
        return f"Move {v.refs[0]} closer to the board centre."

    def fix_actions(self, v: Violation) -> list[FixAction]:
        return [FixAction("move_inward", {"ref": v.refs[0]})]
