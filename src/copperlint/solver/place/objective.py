"""The placer's face of the shared evaluator.

``Objective`` is ``solver.evaluate.Evaluator`` set up the way the search stages need it: rules that need
routing data stay out of the loop (the final lint reports them), deferred rules are priced lazily with
logged refresh jumps, solver-only shaping terms are summed, and the run's ``PlaceConfig`` is at hand. All
scoring, state and full-evaluation code lives in the evaluator.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.registry import RuleSet
from copperlint.solver.evaluate import Evaluator, Jump, SolverDriftError
from copperlint.solver.place.config import PlaceConfig

__all__ = ["Jump", "Objective", "SolverDriftError"]


class Objective(Evaluator):
    """Evaluator for one placer run."""

    def __init__(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        fab: Mapping[str, Any],
        ruleset: RuleSet,
        facts: Mapping[str, Any],
        config: PlaceConfig,
    ) -> None:
        self.config = config
        super().__init__(
            static,
            placement,
            routing,
            intent,
            fab,
            ruleset,
            facts,
            loop_only=True,
            lazy=True,
            shaping=True,
            deferred_ids=config.deferred,
        )

    @classmethod
    def create(
        cls,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        fab: Mapping[str, Any],
        ruleset: RuleSet,
        facts: Mapping[str, Any],
        config: PlaceConfig,
    ) -> Objective:
        return cls(static, placement, routing, intent, fab, ruleset, facts, config)

    def search_value(self) -> float:
        return self.soft + self.config.shaping_scale * self.shape_sum
