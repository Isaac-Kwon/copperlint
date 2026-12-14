"""Priorities and weights. Weight = priority class weight x per-rule unit scale; HARD rules have none."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from copperlint.rules.base import Priority, Rule

PRIORITY_WEIGHTS: Final[Mapping[str, float]] = MappingProxyType({"P1": 9.0, "P2": 3.0, "P3": 1.0})
"""Owner-set classes; not fitted to data."""

OFF: Final = "off"


@dataclass(frozen=True, slots=True)
class UnitScale:
    """Per-rule balance factor, set once on non-hold-out boards; the source is recorded with it."""

    value: float
    source: str

    def __post_init__(self) -> None:
        if not self.value > 0:
            raise ValueError("unit scale must be positive")


def resolve_priority(rule: Rule, intent: Mapping[str, Any]) -> Priority | None | str:
    """Intent override, else the rule's default. Returns ``"off"`` when disabled, ``None`` for HARD."""
    chosen: object = None
    priorities = intent.get("priorities")
    if isinstance(priorities, Mapping) and priorities.get("status") in (None, "approved"):  # pyright: ignore[reportUnknownMemberType]
        rules = priorities.get("rules")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(rules, Mapping):
            chosen = rules.get(rule.id)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if chosen == OFF:
        return OFF
    if rule.tier == "HARD":
        return None
    if chosen is not None:
        if not isinstance(chosen, str) or chosen not in PRIORITY_WEIGHTS:
            raise ValueError(f"{rule.id}: bad priority {chosen!r}")
        return Priority(chosen)
    if rule.default_priority is None:
        raise ValueError(f"{rule.id}: SOFT rule without a default priority")
    return rule.default_priority


def rule_weight(
    priority: Priority,
    scale: UnitScale | None,
    class_weights: Mapping[str, float] = PRIORITY_WEIGHTS,
) -> float:
    return class_weights[priority.value] * (scale.value if scale is not None else 1.0)
