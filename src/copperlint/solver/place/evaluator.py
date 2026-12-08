"""What the search needs from an evaluator of moves.

``Evaluator`` is the narrow interface the stages use; ``objective.Objective`` implements it over the rules'
``prepare`` / ``delta_cost`` / ``apply``. Anything else that offers the same methods (for example the
daemon's evaluator) can drive the same stages.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from copperlint.rules.base import Move, Violation

Pose = tuple[int, int, int, int]
"""``(x, y, rot, side)``: board-local nm, millidegrees, 0 top / 1 bottom."""

Key = tuple[int, int, float]
"""Lint key ``(hard_count, hard_magnitude_nm, soft_cost)``."""


@dataclass(frozen=True, slots=True)
class Eval:
    """Change of the score for one candidate move.

    ``by_rule`` lists ``(rule_id, hard_count, hard_magnitude, soft)`` for rules with a non-zero change.
    ``rejected`` is set when the stage forbade a HARD increase and the HARD rules showed one: the SOFT
    rules were then not evaluated and ``dsoft`` / ``dshape`` are 0.
    """

    dc: int
    dm: int
    dsoft: float
    dshape: float
    by_rule: tuple[tuple[str, int, int, float], ...] = ()
    rejected: bool = False
    exact: bool = True
    """False when deferred rules were left out of ``dsoft`` (their cost is refreshed later)."""

    @property
    def hard(self) -> tuple[int, int]:
        return (self.dc, self.dm)


class Evaluator(Protocol):
    """Poses, running score and move evaluation. All lengths nm, angles millidegrees."""

    @property
    def n(self) -> int: ...

    def pose(self, row: int) -> Pose: ...

    def key(self) -> Key:
        """Running lint key (HARD count, HARD magnitude, soft) of the current state."""
        ...

    def shape(self) -> float:
        """Running sum of the solver-only shaping terms (only differences matter)."""
        ...

    def evaluate(self, move: Move, *, forbid_hard_increase: bool = False, exact: bool = True) -> Eval: ...

    def apply(self, move: Move, ev: Eval | None = None) -> None:
        """Make ``move`` part of the current state."""
        ...

    def full_key(self) -> Key:
        """Exact key of the current state from every rule's full evaluation."""
        ...

    def hard_violations(self) -> Sequence[Violation]:
        """Violations of the HARD loop rules in the current state, in rule id then report order."""
        ...

    def hard_delta(self, move: Move) -> tuple[int, int]:
        """Change of ``(hard_count, hard_magnitude)`` only; SOFT rules are not asked."""
        ...

    def refresh_deferred(self) -> Sequence[object]:
        """Re-price deferred (expensive) rules exactly; returns the jumps applied to the soft cost."""
        ...

    def check_drift(self, stage: str) -> Key:
        """Refresh, then raise when the running key differs from the full evaluation."""
        ...

    def snapshot(self) -> tuple[Pose, ...]: ...

    def set_poses(self, poses: Sequence[Pose]) -> None:
        """Replace every pose and rebuild the rule states (restoring an incumbent)."""
        ...
