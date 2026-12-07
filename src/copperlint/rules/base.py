"""Rule interface: what a rule must provide, and the value types it exchanges with the engine.

A rule has two faces. ``violations()`` is the reference implementation: it produces everything that is
reported, in integers. ``prepare()`` / ``delta_cost()`` / ``apply()`` are the fast face used inside
search loops: ``delta_cost`` returns the exact change of the rule's contribution to the score key for a
move without touching the state. A property test asserts that full evaluation equals the sum of deltas.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol

from copperlint.core.model import BoardStatic, Placement, Point, Routing
from copperlint.core.units import MilliDeg, Nm

Tier = Literal["HARD", "SOFT"]
Unit = Literal["mm", "mm2", "deg", "count", "ratio", "none"]
Side = Literal["top", "bottom", "both"]
FabLevel = Literal["hard_min", "preferred", "hard_max", "rule_default"]


class Priority(StrEnum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


@dataclass(frozen=True, slots=True)
class Param:
    """A rule parameter default with the unit and the source that justifies it."""

    default: float | int | str
    unit: str
    source: str


@dataclass(frozen=True, slots=True)
class FixAction:
    tool: str
    args: Mapping[str, str | float | int]


@dataclass(frozen=True, slots=True)
class Violation:
    """One finding, in base units (nm, nm2, mdeg; ratio in parts per million).

    ``magnitude`` is set for HARD rules (distance needed to become legal, nm). ``cost`` is set for SOFT
    rules: the unweighted normalised term; the engine applies the weight. ``discriminator`` separates
    several findings on the same ids and must not depend on measured values.
    """

    rule: str
    ids: tuple[str, ...]
    refs: tuple[str, ...]
    discriminator: str
    measured: int
    limit: int | None
    unit: Unit
    at: Point
    magnitude: Nm | None = None
    cost: float | None = None
    side: Side | None = None
    nets: tuple[str, ...] = ()
    pins: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len(self.ids) != len(self.refs):
            raise ValueError("ids and refs must have the same length")
        if (self.magnitude is None) == (self.cost is None):
            raise ValueError("a violation carries exactly one of magnitude (HARD) and cost (SOFT)")
        if self.magnitude is not None and self.magnitude < 0:
            raise ValueError("magnitude must be >= 0")
        if self.cost is not None and not (math.isfinite(self.cost) and self.cost >= 0):
            raise ValueError("cost must be finite and >= 0")


@dataclass(frozen=True, slots=True)
class Move:
    """New pose for one or more rows (a swap is two rows). Tuples are parallel to ``rows``."""

    rows: tuple[int, ...]
    x: tuple[Nm, ...]
    y: tuple[Nm, ...]
    rot: tuple[MilliDeg, ...]
    side: tuple[int, ...]

    def __post_init__(self) -> None:
        n = len(self.rows)
        if not (len(self.x) == len(self.y) == len(self.rot) == len(self.side) == n):
            raise ValueError("move arrays must be parallel to rows")
        if len(set(self.rows)) != n:
            raise ValueError("a row may appear once in a move")


@dataclass(frozen=True, slots=True)
class Delta:
    """Change of a rule's contribution to the score key; ``soft`` is already weighted."""

    hard_count: int = 0
    hard_magnitude: Nm = 0
    soft: float = 0.0

    def __add__(self, other: Delta) -> Delta:
        return Delta(
            self.hard_count + other.hard_count,
            self.hard_magnitude + other.hard_magnitude,
            self.soft + other.soft,
        )


class RuleState:
    """Base class of the per-rule arrays built by ``prepare``. Immutable by convention."""


@dataclass(frozen=True, slots=True)
class Unknown:
    kind: str
    detail: str
    refs: tuple[str, ...] = ()
    ids: tuple[str, ...] = ()


@dataclass(slots=True)
class RuleContext:
    """Per-rule view of the run: fab values, the rule's weight, and collectors for what it used.

    ``fab_applied`` and ``unknowns`` are shared with the engine, which reports them.
    """

    rule_id: str
    weight: float
    fab: Mapping[str, Any]
    fab_applied: dict[str, dict[str, Any]] = field(default_factory=lambda: {})
    unknowns: list[Unknown] = field(default_factory=lambda: [])
    facts: Mapping[str, Any] = field(default_factory=lambda: {})
    """Derived board facts (net kinds, part roles, decap groups). Deterministic from the inputs."""

    def unknown(self, kind: str, detail: str, refs: tuple[str, ...] = (), ids: tuple[str, ...] = ()) -> None:
        """Record an input that could not be classified, instead of guessing."""
        self.unknowns.append(Unknown(kind, detail, refs, ids))

    def fab_value(
        self,
        name: str,
        *,
        unit: str,
        default: float,
        default_source: str,
        prefer: tuple[Literal["hard_min", "preferred", "hard_max"], ...] = ("preferred", "hard_min"),
    ) -> float:
        """Read a fab value (first available level in ``prefer``), else the rule default; record it."""
        entry: dict[str, Any] = {}
        raw = self.fab.get("values", {}).get(name)
        if isinstance(raw, Mapping):
            found: Mapping[str, Any] = raw  # pyright: ignore[reportUnknownVariableType]
            for level in prefer:
                if level in found:
                    source = _source_text(found.get("source") or self.fab.get("source"))
                    entry = {
                        "value": found[level],
                        "unit": found.get("unit", unit),
                        "level": level,
                        "source": source,
                    }
                    if "name" in self.fab:
                        entry["profile"] = self.fab["name"]
                    break
        if not entry:
            entry = {"value": default, "unit": unit, "level": "rule_default", "source": default_source}
        previous = self.fab_applied.get(name)
        if previous is not None and previous != entry:
            raise ValueError(f"fab value {name!r} read twice with different results")
        self.fab_applied[name] = entry
        return float(entry["value"])


def _source_text(src: object) -> str:
    if not isinstance(src, Mapping):
        return "fab profile"
    title = str(src.get("title", "fab profile"))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    when = src.get("retrieved")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return f"{title}, retrieved {when}" if when else title


class Rule(Protocol):
    """What the engine needs from a rule. ``needs`` unmet means status ``not_applicable``."""

    id: str
    tier: Tier
    version: int
    default_priority: Priority | None
    params: Mapping[str, Param]
    needs: frozenset[str]

    def violations(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[Violation]: ...

    def prepare(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> RuleState: ...

    def delta_cost(self, state: RuleState, move: Move) -> Delta: ...

    def apply(self, state: RuleState, move: Move) -> RuleState: ...

    def hint(self, v: Violation) -> str: ...

    def fix_actions(self, v: Violation) -> list[FixAction]: ...
