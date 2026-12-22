"""Rule registry, rule catalogue and the rule set a lint run uses."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

import yaml

from copperlint.rules.base import CopperShapingRule, ParamValue, Rule
from copperlint.rules.copper_terms import TERM_RULE_IDS
from copperlint.rules.params import ParamOverrides, overrides_tag, parse_param_overrides, validate_overrides
from copperlint.rules.weights import PRIORITY_WEIGHTS, UnitScale

RULE_ID_RE: Final = re.compile(r"^[A-Z][A-Z0-9]*(-[A-Za-z0-9_]+)*$")
MANUAL_ID_RE: Final = re.compile(r"^MANUAL-[A-Z0-9]+(-[A-Z0-9]+)*$")
CATALOG_PATH: Final = Path(__file__).with_name("catalog.yaml")
TIERS: Final = ("HARD", "SOFT", "MANUAL")
STAGES: Final = ("placement", "routing", "both")
STATUSES: Final = ("planned", "implemented")


class RegistryError(ValueError):
    pass


class Registry:
    """Rules keyed by id. Ids are unique; iteration order is by id."""

    def __init__(self) -> None:
        self._rules: dict[str, Rule] = {}

    def register(self, rule: Rule) -> Rule:
        if not RULE_ID_RE.match(rule.id) or rule.id.startswith("MANUAL-"):
            raise RegistryError(f"bad rule id {rule.id!r}")
        if rule.id in self._rules:
            raise RegistryError(f"rule id {rule.id!r} already registered")
        if rule.tier not in ("HARD", "SOFT"):
            raise RegistryError(f"{rule.id}: tier must be HARD or SOFT")
        if rule.tier == "SOFT" and rule.default_priority is None:
            raise RegistryError(f"{rule.id}: SOFT rule needs a default priority")
        if rule.tier == "HARD" and rule.default_priority is not None:
            raise RegistryError(f"{rule.id}: HARD rule has no priority")
        if isinstance(rule, CopperShapingRule) and rule.id not in TERM_RULE_IDS:
            raise RegistryError(f"{rule.id}: declares copper terms but has no row in the I-9 table")
        self._rules[rule.id] = rule
        return rule

    def get(self, rule_id: str) -> Rule:
        return self._rules[rule_id]

    def __contains__(self, rule_id: object) -> bool:
        return rule_id in self._rules

    def __len__(self) -> int:
        return len(self._rules)

    def rules(self) -> tuple[Rule, ...]:
        return tuple(self._rules[k] for k in sorted(self._rules))

    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._rules))

    def copper_rules(self) -> tuple[CopperShapingRule, ...]:
        """Rules that declare router terms, by id. Empty until a rule implements ``copper_terms``."""
        return tuple(r for r in self.rules() if isinstance(r, CopperShapingRule))


REGISTRY: Final = Registry()
"""The default registry. Rule modules register themselves here."""


@dataclass(frozen=True, slots=True)
class AllowanceSpec:
    """A HARD rule that a person may allow by specification: the bases, the selector kinds an entry may use
    and the KiCad DRC types that report the same case."""

    bases: tuple[str, ...]
    scopes: tuple[str, ...]
    drc: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    id: str
    tier: str
    stage: str
    milestone: str
    status: str
    title: str = ""
    how_to_check: str = ""
    allowance: AllowanceSpec | None = None


def _allowance(raw: object, rule: str) -> AllowanceSpec:
    if not isinstance(raw, Mapping):
        raise RegistryError(f"{rule}: allowance must be a mapping")
    m: Mapping[str, Any] = raw  # pyright: ignore[reportUnknownVariableType]
    if set(m) - {"bases", "scopes", "drc"} or not m.get("bases") or not m.get("scopes"):
        raise RegistryError(f"{rule}: allowance has bases, scopes and optionally drc")
    return AllowanceSpec(
        tuple(str(x) for x in m["bases"]),
        tuple(str(x) for x in m["scopes"]),
        tuple(str(x) for x in m.get("drc", ())),
    )


def parse_catalog(doc: Mapping[str, Any]) -> tuple[CatalogEntry, ...]:
    """Validate a catalogue document and return its entries sorted by id."""
    raw = doc.get("rules")
    if not isinstance(raw, list):
        raise RegistryError("catalogue needs a 'rules' list")
    entries: list[CatalogEntry] = []
    for row in raw:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(row, Mapping):
            raise RegistryError("catalogue rows must be mappings")
        data: dict[str, Any] = {str(k): v for k, v in row.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        spec = data.pop("allowance", None)
        fields: dict[str, Any] = {k: str(v) for k, v in data.items()}
        if spec is not None:
            fields["allowance"] = _allowance(spec, str(data.get("id")))
        e = CatalogEntry(**fields)
        if e.allowance is not None and e.tier != "HARD":
            raise RegistryError(f"{e.id}: only a HARD rule takes an allowance")
        pattern = MANUAL_ID_RE if e.tier == "MANUAL" else RULE_ID_RE
        if not pattern.match(e.id) or e.id.startswith("MANUAL-") != (e.tier == "MANUAL"):
            raise RegistryError(f"bad catalogue id {e.id!r} for tier {e.tier!r}")
        if e.tier not in TIERS or e.stage not in STAGES or e.status not in STATUSES:
            raise RegistryError(f"{e.id}: bad tier, stage or status")
        if e.tier == "MANUAL" and not e.title:
            raise RegistryError(f"{e.id}: MANUAL items need a title")
        entries.append(e)
    ids = [e.id for e in entries]
    if len(set(ids)) != len(ids):
        raise RegistryError("duplicate catalogue ids")
    return tuple(sorted(entries, key=lambda e: e.id))


def load_catalog(path: Path = CATALOG_PATH) -> tuple[CatalogEntry, ...]:
    doc: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, Mapping):
        raise RegistryError("catalogue must be a mapping")
    return parse_catalog(doc)  # pyright: ignore[reportUnknownArgumentType]


def coverage(catalog: Sequence[CatalogEntry]) -> dict[str, int | float]:
    """Catalogue coverage: rows checked by an implemented rule vs rows listed as MANUAL."""
    rows = len(catalog)
    checked = sum(1 for e in catalog if e.tier != "MANUAL" and e.status == "implemented")
    manual = sum(1 for e in catalog if e.tier == "MANUAL")
    ratio = round(checked / rows, 6) if rows else 0.0
    return {"catalog_rows": rows, "checked": checked, "manual": manual, "ratio": ratio}


UNLABELLED_VERSION: Final = "0.0.0"
"""The ``RuleSet.version`` of a rule set built for something other than a lint report (the router's zone
builder reads its rules): the version only labels reports and the state hash, so this one never reaches
either."""


@dataclass(frozen=True)
class RuleSet:
    """Everything that defines how a run scores: rules, catalogue, priority weights and unit scales.

    ``version`` is part of the state hash: change it whenever rules, weights or scales change.
    ``param_overrides`` (rule id to parameter name to value) beat the intent's parameter entries and the
    rules' defaults; they are part of ``state_version``, so they change the state hash.
    """

    version: str
    rules: tuple[Rule, ...]
    catalog: tuple[CatalogEntry, ...]
    profile: str = "default"
    priority_weights: Mapping[str, float] = field(default_factory=lambda: PRIORITY_WEIGHTS)
    unit_scale: Mapping[str, UnitScale] = field(default_factory=lambda: MappingProxyType({}))
    param_overrides: ParamOverrides = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        ids = [r.id for r in self.rules]
        if ids != sorted(set(ids)):
            raise RegistryError("rules must be sorted by id and unique")
        if not re.match(r"^\d+\.\d+\.\d+$", self.version):
            raise RegistryError("ruleset version must look like 1.2.3")
        validate_overrides(self.param_overrides, self.rules)

    def __reduce__(self) -> tuple[Any, tuple[Any, ...]]:
        """Pickle support (a worker process gets the rule set of a run): the read-only mappings travel as
        plain dicts and come back read-only."""
        return (
            _ruleset_from_plain,
            (
                self.version,
                self.rules,
                self.catalog,
                self.profile,
                dict(self.priority_weights),
                dict(self.unit_scale),
                {r: dict(v) for r, v in self.param_overrides.items()},
            ),
        )

    @property
    def state_version(self) -> str:
        """The version text that goes into the state hash: ``version``, plus a digest of the overrides."""
        tag = overrides_tag(self.param_overrides)
        if not tag:
            return self.version
        return f"{self.version}+params.{hashlib.sha256(tag.encode('utf-8')).hexdigest()[:12]}"

    def with_param_overrides(self, items: Sequence[str] | Mapping[str, Mapping[str, ParamValue]]) -> RuleSet:
        """A copy with parameter overrides added: ``RULE-ID.name=value`` strings or a table."""
        table: dict[str, dict[str, ParamValue]] = {r: dict(v) for r, v in self.param_overrides.items()}
        parsed = (
            parse_param_overrides(items, self.rules)
            if not isinstance(items, Mapping)
            else {r: dict(v) for r, v in items.items()}
        )
        for rule_id, values in parsed.items():
            table.setdefault(rule_id, {}).update(values)
        return replace(self, param_overrides=table)

    @classmethod
    def from_registry(
        cls,
        registry: Registry,
        catalog: tuple[CatalogEntry, ...],
        version: str,
        unit_scale: Mapping[str, UnitScale] | None = None,
    ) -> RuleSet:
        return cls(version, registry.rules(), catalog, unit_scale=unit_scale or MappingProxyType({}))


def _ruleset_from_plain(
    version: str,
    rules: tuple[Rule, ...],
    catalog: tuple[CatalogEntry, ...],
    profile: str,
    priority_weights: dict[str, float],
    unit_scale: dict[str, UnitScale],
    param_overrides: dict[str, dict[str, ParamValue]],
) -> RuleSet:
    """``RuleSet.__reduce__``'s rebuild: the same rule set, its mappings read-only again."""
    return RuleSet(
        version,
        rules,
        catalog,
        profile,
        MappingProxyType(priority_weights),
        MappingProxyType(unit_scale),
        MappingProxyType({r: MappingProxyType(v) for r, v in param_overrides.items()}),
    )
