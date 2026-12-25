"""Rule interface: what a rule must provide, and the value types it exchanges with the engine.

A rule has two faces. ``violations()`` is the reference implementation: it produces everything that is
reported, in integers. ``prepare()`` / ``delta_cost()`` / ``apply()`` are the fast face used inside
search loops: ``delta_cost`` returns the exact change of the rule's contribution to the score key for a
move without touching the state. A property test asserts that full evaluation equals the sum of deltas.
"""

from __future__ import annotations

import math
import numbers
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol, cast, runtime_checkable

from copperlint.core.model import BoardStatic, Placement, Point, Routing
from copperlint.core.units import MilliDeg, Nm

Tier = Literal["HARD", "SOFT"]
Unit = Literal["mm", "mm2", "deg", "count", "ratio", "mV", "ps", "none"]
Side = Literal["top", "bottom", "both"]
FabLevel = Literal["hard_min", "preferred", "hard_max", "rule_default"]


class Priority(StrEnum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


ParamValue = float | int | str
"""A rule parameter value: a number in the parameter's unit (mm, ratio, ...) or a string (flags are bools,
which are ints)."""

KeyKind = Literal["pair", "pin", "part", "net", "group"]
"""What an instance key names: two parts / pins, one pin, one part, one net, or one intent entry."""
Layer = Literal["instance", "board", "ruleset", "fab", "default"]
"""Where a limit came from, highest precedence first."""
Origin = Literal["default", "ruleset", "board"]
"""Where a board-level parameter value came from."""
Stricter = Literal["lower", "higher"]


@dataclass(frozen=True, slots=True)
class Param:
    """A rule parameter default with the unit and the source that justifies it.

    Numeric parameters accept any finite number >= ``minimum`` and <= ``maximum`` (each when set) as an
    override; string parameters accept any string, or one of ``choices`` (when set). Overrides come from the
    intent or the ruleset.
    """

    default: ParamValue
    unit: str
    source: str
    minimum: float | None = None
    choices: tuple[str, ...] | None = None
    keys: frozenset[KeyKind] = frozenset()
    """Instance key kinds this parameter accepts a per-instance value for; empty = board level only."""
    stricter: Stricter | None = None
    """Which direction is stricter: ``lower`` for upper bounds (``max_distance_mm``), ``higher`` for
    lower bounds; ``None`` when there is no order (several instance values: the first key wins)."""
    board: bool = True
    """False = instance only (e.g. ``exempt``): a board-level or ruleset value is an error."""
    maximum: float | None = None
    """Largest value a numeric override may take (inclusive); ``None`` = no upper bound."""


@dataclass(frozen=True, order=True, slots=True)
class InstanceKey:
    """Identity of one thing a limit can be set on. ``value`` is built from component ids, never refs."""

    kind: KeyKind
    value: str

    def text(self) -> str:
        return f"{self.kind}:{self.value}"


@dataclass(frozen=True, slots=True)
class Limit:
    """The value a rule compared against and where it came from."""

    param: str
    value: ParamValue
    layer: Layer
    entry: str | None = None
    """Instance: ``<section>/<id>``; board: ``rules/<RULE-ID>``; otherwise ``None``."""
    key: InstanceKey | None = None
    """The key that matched (instance layer only)."""
    keys: tuple[InstanceKey, ...] = ()
    """Every key the rule offered, in its order."""
    cited: bool = False
    """The winning instance entry carries at least one citation."""


@dataclass(frozen=True, slots=True)
class Override:
    """One approved per-instance value: ``rule.param`` on ``key``, from intent entry ``entry``."""

    rule: str
    param: str
    key: InstanceKey
    value: ParamValue
    entry: str
    source: str
    cited: bool
    stale: bool = False
    citations: tuple[tuple[str | None, int | None], ...] = ()
    """``(doc, page)`` of the first citations of the entry (no quotes)."""

    def row_id(self) -> tuple[str, str, str, str]:
        return (self.entry, self.rule, self.param, self.key.text())


@dataclass(frozen=True, slots=True)
class ResolvedParam:
    """A board-level parameter value with its source text and layer."""

    value: ParamValue
    source: str
    origin: Origin
    entry: str | None = None
    """``rules/<RULE-ID>`` for a value set by the intent."""


@dataclass(frozen=True, slots=True)
class OverrideIndex:
    """Approved per-instance values of a run, looked up by ``(rule, param, key)``.

    ``rows`` are one per ``(entry, rule, param, key)`` for the report; ``issues`` are entries that could not
    be used (listed as unknowns, never applied).
    """

    table: Mapping[tuple[str, str, InstanceKey], tuple[Override, ...]]
    rows: tuple[Override, ...] = ()
    issues: tuple[Unknown, ...] = ()
    inactive: tuple[Override, ...] = ()
    """Rows whose rule is not implemented (informational, never looked up)."""


@dataclass(frozen=True, slots=True)
class FixAction:
    tool: str
    args: Mapping[str, Any]
    """JSON values only, as `schemas/report.schema.json` allows them."""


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
    limit_ref: Limit | None = field(default=None, hash=False)
    """The limit the rule compared against, with its source; reported as ``limit_source``."""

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
class SimItem:
    """A coupled run a band rule passes but does not judge: it lies within the allowance and is either close
    to it or on a net whose approved record marks it sensitive. Information only: no cost, no count in the
    summary, nothing a solver or agent optimises. Lengths in nm; ``at`` in the board's local frame.
    ``layers`` are layer names in stack order; ``widths`` are the victim's and the aggressor's track width
    at the closest piece; ``reasons`` are sorted; ``records`` are the ``net_signals`` ids behind
    ``sensitive_victim``. ``discriminator`` separates items of one rule and holds no measured value."""

    rule: str
    discriminator: str
    victim: str
    aggressor: str
    layers: tuple[str, ...]
    coupled: int
    allow: int
    gap: int
    widths: tuple[int, int]
    at: Point
    reasons: tuple[str, ...]
    records: tuple[str, ...] = ()
    link: str | None = None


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
    overrides: OverrideIndex | None = None
    """Approved per-instance values of the run; ``None`` reads as none."""
    board_params: Mapping[str, ResolvedParam] = field(default_factory=lambda: {})
    """Board-level resolution of every declared parameter, with its layer."""
    run_params: Mapping[str, Mapping[str, ParamValue]] = field(default_factory=lambda: {})
    """Board-level parameter values of every rule of the run, by rule id, for a rule that judges with
    another rule's definitions (a region, a window margin); empty when the caller gave none."""
    used: set[tuple[str, str, str, str]] = field(default_factory=lambda: set())
    """``(entry, rule, param, key text)`` of every override a lookup returned; shared with the engine."""
    matched: set[tuple[str, str, str, str]] = field(default_factory=lambda: set())
    """Every override some lookup matched, whether or not it won."""

    def param(self, name: str, declared: Mapping[str, Param]) -> ParamValue:
        """The value this run uses for parameter ``name`` of the rule that declares ``declared``.

        The board-level value (no instance keys); equals ``limit_for(name, declared).value``.
        """
        found = self.params.get(name)
        return declared[name].default if found is None else found

    def limit_for(
        self,
        name: str,
        declared: Mapping[str, Param],
        keys: Sequence[InstanceKey] = (),
        *,
        fallback: Limit | None = None,
    ) -> Limit:
        """The limit of parameter ``name`` for the instance named by ``keys`` (most specific first).

        Precedence: an approved per-instance value (instance), the intent's board-level value (board),
        the ruleset / command line (ruleset), ``fallback`` (the rule's fab value, when it passes one),
        the declared default. Several instance values: the strictest wins when the parameter declares a
        direction, else the first key; ties go to the earlier key, then the smaller entry ref.
        """
        param = declared[name]
        keys = tuple(keys)
        for k in keys:
            if k.kind not in param.keys:
                raise ValueError(f"{self.rule_id}.{name} takes no instance key of kind {k.kind!r}")
        index = self.overrides
        if index is not None and keys:
            found: list[tuple[int, Override]] = []
            for order, k in enumerate(keys):
                for ov in index.table.get((self.rule_id, name, k), ()):
                    if not ov.stale:
                        found.append((order, ov))
            if found:
                for _, ov in found:
                    self.matched.add(ov.row_id())

                def rank(item: tuple[int, Override]) -> tuple[float, int, str]:
                    order, ov = item
                    v = ov.value
                    if param.stricter is None or isinstance(v, str):
                        return (0.0, order, ov.entry)
                    num = float(v)
                    return (num if param.stricter == "lower" else -num, order, ov.entry)

                _, win = min(found, key=rank)
                self.used.add(win.row_id())
                return Limit(name, win.value, "instance", win.entry, win.key, keys, win.cited)
        resolved = self.board_params.get(name)
        if resolved is not None and resolved.origin != "default":
            entry = resolved.entry if resolved.origin == "board" else None
            return Limit(name, resolved.value, resolved.origin, entry, None, keys)
        if resolved is None:
            current = self.params.get(name)
            if current is not None and current != param.default:
                return Limit(name, current, "ruleset", None, None, keys)
        if fallback is not None:
            return Limit(name, fallback.value, fallback.layer, fallback.entry, None, keys)
        value = param.default if resolved is None else resolved.value
        return Limit(name, value, "default", None, None, keys)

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


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """G1 router term: a cost field over copper cells, paid by some nets, sourced from other copper.

    ``rule`` is the catalogue id of the lint rule whose reported measure the term lowers (checked against the
    I-9 table). All numbers are ints: nm, parts per 65536 (Q16). The field keeps the distance the lint judges
    (``band_nm``) apart from the length the lint allows inside it (``allow_nm``):

    - ``band_nm``: centreline distance below which (strict) the lint counts a pair, for one payer width and
      one source width; the field's distance measure. From the rule module's own ``band_nm`` function;
    - ``margin_nm``: how far beyond the band the pull starts;
    - ``allow_nm``: the length allowance inside the band (the rule's limit parameter, resolved per keys);
    - ``den_nm``: the denominator of the rule's own cost (the F3 denominator);
    - ``w_payer_nm`` / ``w_source_nm``: the widths the band was computed with, so a check can recompute it;
    - ``axis_only``: a move counts only along the axis of the nearest source move (parallel runs only).
    """

    rule: str
    w_q16: int
    kind: Literal["at_most", "at_least"]
    layers: tuple[str, ...]
    source: Literal["cells", "nets"]
    source_nets: tuple[str, ...]
    nets: tuple[str, ...]
    band_nm: int
    margin_nm: int
    allow_nm: int
    den_nm: int
    scale_q16: int
    w_payer_nm: int
    w_source_nm: int
    axis_only: bool = False


@dataclass(frozen=True, slots=True)
class PathSpec:
    """G2 router term: a per-net step-cost multiplier driven by the net's overshoot of ``limit``.

    ``limit`` is in the rule's own measure: vias (count), length (nm), bends (corners over the rule angle).
    """

    rule: str
    w_q16: int
    what: Literal["length", "vias", "bends"]
    nets: tuple[str, ...]
    limit: int
    eta_q16: int


@dataclass(frozen=True, slots=True)
class NetSpec:
    """G3 router term: a length or skew group check on the routed paths of its nets (blame only for now)."""

    rule: str
    w_q16: int
    tier: Literal["hard", "soft"]
    what: Literal["skew", "length"]
    groups: tuple[tuple[str, ...], ...]
    limit: int
    margin: int


CopperTerm = FieldSpec | PathSpec | NetSpec


@dataclass(frozen=True, slots=True)
class CopperMove:
    """A routing change for one net, in the rule's own measures, so a term can price it alone.

    ``before`` and ``after`` map a measure name (``length_nm``, ``vias``, ``bends``) to its value for ``net``.
    """

    net: str
    before: Mapping[str, int]
    after: Mapping[str, int]


@runtime_checkable
class CopperShapingRule(Protocol):
    """Optional: a rule that tells the router which of its reported quantities to steer by.

    The terms steer only the rule's own reported measure (I-9) and never reach the report. A rule that does
    not implement this adds nothing to the router. ``copper_terms`` builds a term when the rule has nets in
    scope in the intent (at least one paying net and one source net resolve), never from the report status of
    the input board (an unrouted board reports every routed-only rule as not applicable).
    """

    def copper_terms(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> Sequence[CopperTerm]: ...

    def copper_shaping(self, term: CopperTerm, move: CopperMove) -> int:
        """Change of the term's Q16 shaping value for ``move`` (the Python reference for the kernel term)."""
        ...


@runtime_checkable
class BoundedRule(Protocol):
    """Optional: a SOFT rule that can bound the change of its weighted cost without pricing the move."""

    def soft_lower_bound(self, state: RuleState, move: Move) -> float | None:
        """A float not above ``delta_cost(state, move).soft`` (bit for bit), or None when there is no
        bound. It never evaluates the move."""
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


@dataclass(frozen=True, slots=True)
class RowFinding:
    """What a search loop needs of one violation: the rows whose poses decide it, and the violation's
    ``ids`` and ``magnitude``."""

    rows: tuple[int, ...]
    ids: tuple[str, ...]
    magnitude: Nm | None


@runtime_checkable
class RequiringRule(Protocol):
    """Optional: a HARD rule whose intent can say a case is required. ``required_instances`` lists the
    would-be violations that the requirement lets pass, each with the entry ref and whether it is cited."""

    def required_instances(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[tuple[Violation, str, bool]]: ...


@runtime_checkable
class LocalRule(Protocol):
    """Optional: every violation of the rule is decided by the poses of a few rows and by pose-independent
    data, so a move changes only the violations whose deciding rows it moves.

    ``row_findings(state, placement, rows)``, with ``state`` in step with ``placement`` (prepared from it or
    brought to it by ``apply``), lists the violations ``violations()`` reports for ``placement`` that have a
    row of ``rows`` among their deciding rows, each once, in report order. A property test holds it to the
    full evaluation."""

    def row_findings(
        self, state: RuleState, placement: Placement, rows: Collection[int]
    ) -> list[RowFinding]: ...


@runtime_checkable
class SimulationRule(Protocol):
    """Optional: the coupled runs the rule passes that a circuit simulation should judge."""

    def needs_simulation(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
    ) -> list[SimItem]:
        """The items, in any order; the engine sorts them."""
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
