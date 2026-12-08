"""Rule interface: what a rule must provide, and the value types it exchanges with the engine.

A rule has two faces. ``violations()`` is the reference implementation: it produces everything that is
reported, in integers. ``prepare()`` / ``delta_cost()`` / ``apply()`` are the fast face used inside
search loops: ``delta_cost`` returns the exact change of the rule's contribution to the score key for a
move without touching the state. A property test asserts that full evaluation equals the sum of deltas.
"""

from __future__ import annotations

import math
import numbers
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol, cast, runtime_checkable

from copperlint.core.model import BoardStatic, Placement, Point, Routing
from copperlint.core.units import MilliDeg, Nm

Tier = Literal["HARD", "SOFT"]
Unit = Literal["mm", "mm2", "deg", "count", "ratio", "mV", "none"]
Side = Literal["top", "bottom", "both"]
FabLevel = Literal["hard_min", "preferred", "hard_max", "rule_default"]


class Priority(StrEnum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


ParamValue = float | int | str
"""A rule parameter value: a number in the parameter's unit (mm, ratio, ...) or a string."""


@dataclass(frozen=True, slots=True)
class Param:
    """A rule parameter default with the unit and the source that justifies it.

    Numeric parameters accept any finite number >= ``minimum`` (when set) as an override; string parameters
    accept any string, or one of ``choices`` (when set). Overrides come from the intent or the ruleset.
    """

    default: ParamValue
    unit: str
    source: str
    minimum: float | None = None
    choices: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class FixAction:
    tool: str
    args: Mapping[str, str | float | int]


class FrozenDict(dict[str, Any]):
    """A read-only ``dict`` (so ``json.dumps`` and ``pickle`` work): every mutating method raises."""

    __slots__ = ()

    def _readonly(self, *args: object, **kwargs: object) -> Any:
        raise TypeError("this mapping is read-only")

    __setitem__ = __delitem__ = __ior__ = _readonly
    clear = pop = popitem = setdefault = update = _readonly  # type: ignore[assignment]

    def __hash__(self) -> int:  # type: ignore[override]
        raise TypeError("unhashable type: 'FrozenDict'")


def freeze_extra(value: object) -> object:
    """Deep-freeze a JSON-safe value: mappings (string keys) become read-only, lists become tuples.

    Accepts None, bool, int, finite float, str, and nested lists / tuples / mappings of those.
    """
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, numbers.Integral):  # includes numpy integers
        return int(value)
    if isinstance(value, numbers.Real):
        if not math.isfinite(float(value)):
            raise ValueError("extra values must be finite")
        return float(value)
    if isinstance(value, Mapping):
        out: dict[str, object] = {}
        for k, v in cast("Mapping[object, object]", value).items():
            if not isinstance(k, str):
                raise TypeError("extra keys must be strings")
            out[k] = freeze_extra(v)
        return FrozenDict(out)
    if isinstance(value, (list, tuple)):
        return tuple(freeze_extra(v) for v in cast("Sequence[object]", value))
    raise TypeError(f"extra values must be JSON-safe, got {type(value).__name__}")


_NO_EXTRA: Mapping[str, Any] = FrozenDict()


@dataclass(frozen=True, slots=True)
class Violation:
    """One finding, in base units (nm, nm2, mdeg; ratio in parts per million).

    ``magnitude`` is set for HARD rules (distance needed to become legal, nm). ``cost`` is set for SOFT
    rules: the unweighted normalised term; the engine applies the weight. ``discriminator`` separates
    several findings on the same ids and must not depend on measured values.

    ``extra`` carries what the rule's ``hint()`` and ``fix_actions()`` need beyond the fields above, so
    those two read only the violation and rules keep no per-run state. It is frozen and JSON-safe, and
    it is not part of the report.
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
    extra: Mapping[str, Any] = field(default=_NO_EXTRA, hash=False)

    def __post_init__(self) -> None:
        frozen = freeze_extra(self.extra)
        assert isinstance(frozen, Mapping)
        object.__setattr__(self, "extra", frozen)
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
    params: Mapping[str, ParamValue] = field(default_factory=lambda: {})
    """Resolved parameter values of this rule (default, intent or ruleset override). A name that is
    missing reads as the rule's declared default."""
    copper: Any = None
    """Shared copper connectivity model of the run (``copperlint.copper.CopperModel``), built lazily per
    net; None when the caller gave none. Routing-stage rules read it instead of building their own."""
    not_applicable_reason: str | None = None
    """Set through ``not_applicable``; the engine then reports the rule as not applicable."""

    def param(self, name: str, declared: Mapping[str, Param]) -> ParamValue:
        """The value this run uses for parameter ``name`` of the rule that declares ``declared``."""
        found = self.params.get(name)
        return declared[name].default if found is None else found

    def not_applicable(self, reason: str) -> None:
        """Declare that the rule cannot say anything about this board; its findings are dropped."""
        if self.not_applicable_reason is None:
            self.not_applicable_reason = reason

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
        self.record_fab(name, entry)
        return float(entry["value"])

    def fab_text(self, name: str, path: str, *, default: str, default_source: str) -> str:
        """Read a text fab setting ``<section>.<key>`` (e.g. ``via_in_pad.policy``), else the rule default;
        record it as an applied fab value (level ``preferred`` from the profile, else ``rule_default``)."""
        section, _, key = path.partition(".")
        raw: Any = self.fab.get(section)
        sect: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}  # pyright: ignore[reportUnknownVariableType]
        found = sect.get(key)
        if isinstance(found, str):
            entry: dict[str, Any] = {
                "value": found,
                "unit": "none",
                "level": "preferred",
                "source": _source_text(sect.get("source") or self.fab.get("source")),
            }
            if "name" in self.fab:
                entry["profile"] = self.fab["name"]
        else:
            entry = {"value": default, "unit": "none", "level": "rule_default", "source": default_source}
        self.record_fab(name, entry)
        return str(entry["value"])

    def record_fab(self, name: str, entry: dict[str, Any]) -> None:
        """List a fab value as applied; reading one name twice must give the same entry."""
        previous = self.fab_applied.get(name)
        if previous is not None and previous != entry:
            raise ValueError(f"fab value {name!r} read twice with different results")
        self.fab_applied[name] = entry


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


@runtime_checkable
class ShapingRule(Protocol):
    """Optional: a below-limit gradient for the solver objective only. It is never reported and never
    changes the lint result. Values are weighted like ``delta_cost``."""

    def shaping(self, state: RuleState, move: Move) -> float:
        """Change of the weighted shaping term for ``move``."""
        ...

    def shaping_total(self, state: RuleState) -> float:
        """Weighted shaping term of the whole state (the solver keeps a running sum from deltas)."""
        ...


def holds_routing(rule: object) -> bool:
    """Optional marker ``holds_routing = True``: the rule's ``delta_cost`` holds copper-dependent findings
    at their start value (copper does not move with a part), so on a routed board a full evaluation of a
    moved placement may differ from the running sum of deltas. Rules without it keep the two equal."""
    return bool(getattr(rule, "holds_routing", False))


@runtime_checkable
class DeferredRule(Protocol):
    """Optional: a rule whose cost is expensive. The caller may call ``apply`` for every move but ask
    for ``total_cost`` only every ``every_n_of(state)`` moves and at the end. ``delta_cost`` stays exact."""

    every_n: int
    """The declared default; the value in force for a run is ``every_n_of(state)``."""

    def every_n_of(self, state: RuleState) -> int: ...

    def total_cost(self, state: RuleState) -> float:
        """Weighted cost of ``state`` by full evaluation."""
        ...


@runtime_checkable
class CountingRule(Protocol):
    """Optional: how many instances the rule evaluated and how many of them fired (false-positive rate)."""

    def instance_counts(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        violations: Sequence[Violation],
    ) -> tuple[int, int]:
        """``(instances_checked, instances_fired)``."""
        ...
