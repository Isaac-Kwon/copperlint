"""Shared shapes of the intent document: which sections hold entries, where component tokens sit in them,
and the finding record the linter and the approval policy report.

An *entry* is one object with ``provenance`` and ``status``: an item of a list section (``groups``,
``anchors``, ...), the ``board`` or ``decap`` section, or one ``rules.<RULE-ID>`` parameter block.
Its reference text is ``<kind>/<id>`` for list items, ``rules/<RULE-ID>`` for parameter blocks and the
bare section name for ``board`` and ``decap``. Everything here is pure data handling.
"""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

from copperlint.core.model import canonical_json

LIST_KINDS: Final = (
    "groups",
    "anchors",
    "partitions",
    "proximity_rules",
    "hot_loops",
    "net_classes",
    "interfaces",
    "matched_groups",
    "diff_pairs",
    "current_paths",
    "kelvin",
    "thermal_pairs",
    "locks",
    "limits",
    "constraints",
    "data_converters",
    "references",
    "ground_domains",
    "keepouts",
    "filters",
    "symmetric_pairs",
    "guards",
    "sensor_chains",
    "regulators",
    "power_stages",
    "clocks",
    "analog_channels",
    "ac_couplings",
    "supply_chains",
    "ldos",
    "decap_requirements",
    "layout_patterns",
    "routing",
    "fact_overrides",
    "net_signals",
)
SINGLETON_KINDS: Final = ("board", "decap")
RULES_KIND: Final = "rules"
ENTRY_KINDS: Final = (*LIST_KINDS, *SINGLETON_KINDS, RULES_KIND)

HUMAN_ONLY_SECTIONS: Final = ("project", "approval_policy", "attestations")
"""Sections an agent never writes: they carry no proposal state (or are a person's statement)."""

PRIORITIES: Final = "priorities"
"""The priorities section. An agent may propose it (``status: proposed``, not in use until a person approves
it); a section without a status is the owner's and counts as approved."""

REJECTABLE_KINDS: Final = (*LIST_KINDS, RULES_KIND)
"""Kinds a person can reject. The ``board`` and ``decap`` sections and the priorities cannot be: a person
edits or deletes those."""
REJECT_REASONS: Final = ("wrong", "not_here", "later", "edited", "text")
CITATION_CHECK_FIELDS: Final = ("checked_by", "checked_at")
"""Set on a citation when a person has checked it."""

Mode = Literal["tok", "pin", "any"]
"""``tok``: a component token; ``pin``: ``<token>.<pad>``; ``any``: either (a dot means a pin)."""
_Spec = tuple[tuple[str, ...], Mode]

TOKEN_SPECS: Final[dict[str, tuple[_Spec, ...]]] = {
    "groups": ((("components", "*"), "tok"), (("lead",), "tok")),
    "fact_overrides": ((("on", "part"), "tok"),),
    "anchors": ((("component",), "tok"),),
    "partitions": ((("components", "*"), "tok"), (("boundary_components", "*"), "tok")),
    "proximity_rules": ((("component",), "tok"), (("target", "ref"), "tok")),
    "hot_loops": ((("pins", "*"), "pin"),),
    "net_classes": ((("source",), "pin"), (("loads", "*", "pin"), "pin")),
    "kelvin": ((("sense_pins", "*"), "pin"), (("at_pins", "*"), "pin")),
    "current_paths": ((("from",), "pin"), (("to",), "pin")),
    "thermal_pairs": ((("source",), "tok"), (("sensitive",), "tok")),
    "locks": ((("components", "*"), "tok"),),
    "keepouts": ((("courtyard_of",), "tok"),),
    "limits": ((("on", "part"), "tok"), (("on", "pin"), "pin"), (("on", "pair", "*"), "any")),
    "data_converters": (
        (("part",), "tok"),
        (("analog_pins", "*"), "pin"),
        (("reference_pins", "*"), "pin"),
        (("digital_pins", "*"), "pin"),
        (("clock_pins", "*"), "pin"),
        (("output_pins", "*"), "pin"),
        (("analog_supply_pins", "*"), "pin"),
        (("digital_supply_pins", "*"), "pin"),
        (("ground_pins", "*"), "pin"),
    ),
    "references": (
        (("part",), "tok"),
        (("output_pin",), "pin"),
        (("ground_pin",), "pin"),
        (("load_pins", "*"), "pin"),
        (("return_pin",), "pin"),
        (("caps", "*"), "tok"),
        (("heat_sources", "*"), "tok"),
    ),
    "ground_domains": (
        (("bridge", "parts", "*"), "tok"),
        (("star_point",), "any"),
        (("sense_pins", "*"), "pin"),
        (("return_pins", "*"), "pin"),
    ),
    "filters": (
        (("components", "*"), "tok"),
        (("target",), "pin"),
        (("element",), "tok"),
        (("loads", "*"), "pin"),
    ),
    "symmetric_pairs": ((("parts", "*", "*"), "tok"), (("centre",), "tok")),
    "guards": ((("drivers", "*"), "pin"),),
    "sensor_chains": ((("amp",), "tok"), (("shunt",), "tok"), (("filter", "*"), "tok")),
    "regulators": (
        (("ic",), "tok"),
        (("inductor",), "tok"),
        (("input_caps", "*"), "tok"),
        (("output_caps", "*"), "tok"),
        (("divider", "*"), "tok"),
        (("feedback_pin",), "pin"),
    ),
    "power_stages": (
        (("driver",), "tok"),
        (("gates", "*", "driver_pin"), "pin"),
        (("gates", "*", "gate_pin"), "pin"),
        (("gates", "*", "resistor"), "tok"),
    ),
    "clocks": ((("source",), "pin"), (("sources", "*"), "pin"), (("loads", "*"), "pin")),
    "analog_channels": ((("stages", "*", "parts", "*"), "tok"), (("stages", "*", "pin"), "pin")),
    "ac_couplings": ((("cap",), "tok"), (("bias_parts", "*"), "tok"), (("end_pin",), "pin")),
    "supply_chains": ((("sensitive_loads", "*"), "pin"), (("noisy_loads", "*"), "pin")),
    "ldos": (
        (("ic",), "tok"),
        (("input_pin",), "pin"),
        (("output_pin",), "pin"),
        (("ground_pin",), "pin"),
        (("source",), "pin"),
        (("feedback_pin",), "pin"),
        (("loads", "*"), "pin"),
    ),
    "decap_requirements": ((("ic",), "tok"),),
    "routing": ((("joins", "*", "pad"), "pin"),),
    "layout_patterns": (
        (("channels", "*", "parts", "*"), "tok"),
        (("links", "*", "from"), "pin"),
        (("links", "*", "to"), "pin"),
        (("stages", "*", "*"), "tok"),
        (("source",), "tok"),
        (("source_pins", "*"), "pin"),
        (("parts", "*"), "tok"),
        (("blocks", "*", "parts", "*"), "tok"),
    ),
    "constraints": (
        (("a",), "any"),
        (("b",), "any"),
        (("components", "*"), "tok"),
        (("relative_to",), "tok"),
        (("same_side_as",), "tok"),
        (("from",), "pin"),
        (("to",), "pin"),
    ),
}

WILDCARD: Final = "*"
"""A ``constraints`` component list may say ``["*"]`` (every part): it names no component."""

SET_FIELDS: Final = frozenset(
    {
        "components",
        "boundary_components",
        "nets",
        "sense_pins",
        "at_pins",
        "allowed_rot_deg",
        "analog_pins",
        "reference_pins",
        "digital_pins",
        "clock_pins",
        "output_pins",
        "analog_supply_pins",
        "digital_supply_pins",
        "ground_pins",
        "sensitive_loads",
        "noisy_loads",
        "load_pins",
        "caps",
        "heat_sources",
        "return_pins",
        "analog_ground_nets",
        "digital_ground_nets",
        "forbid",
        "layers",
        "exclude_nets",
        "net_classes",
        "groups",
    }
)
"""List fields whose order carries no meaning (compared sorted)."""


@dataclass(frozen=True, slots=True)
class Finding:
    """One result of the linter or the approval log check."""

    severity: Literal["error", "warning", "info"]
    code: str
    path: str
    message: str
    entry: str | None = None

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "severity": self.severity,
            "code": self.code,
            "path": self.path,
            "message": self.message,
        }
        if self.entry is not None:
            d["entry"] = self.entry
        return d


_SEVERITY_ORDER: Final = {"error": 0, "warning": 1, "info": 2}


def sort_findings(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: (_SEVERITY_ORDER[f.severity], f.path, f.code, f.message))


@dataclass(frozen=True, slots=True)
class EntryRef:
    ref: str
    kind: str
    path: str
    entry: Mapping[str, Any]


def as_map(x: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", x) if isinstance(x, Mapping) else {}


def as_list(x: object) -> list[Any]:
    return cast("list[Any]", x) if isinstance(x, list) else []


def entry_ref(kind: str, entry: Mapping[str, Any], rule_id: str | None = None) -> str:
    if kind == RULES_KIND:
        return f"{RULES_KIND}/{rule_id}"
    if kind in SINGLETON_KINDS:
        return kind
    return f"{kind}/{entry.get('id')}"


def iter_entries(doc: Mapping[str, Any]) -> Iterator[EntryRef]:
    """Every entry of ``doc`` in document order of the sections (fixed section order, list order)."""
    for kind in LIST_KINDS:
        for i, e in enumerate(as_list(doc.get(kind))):
            m = as_map(e)
            if m:
                yield EntryRef(entry_ref(kind, m), kind, f"{kind}[{i}]", m)
    for kind in SINGLETON_KINDS:
        m = as_map(doc.get(kind))
        if m:
            yield EntryRef(kind, kind, kind, m)
    rules = as_map(doc.get(RULES_KIND))
    for rid in sorted(rules):
        m = as_map(rules[rid])
        if m:
            yield EntryRef(entry_ref(RULES_KIND, m, rid), RULES_KIND, f"{RULES_KIND}.{rid}", m)


def entries_by_ref(doc: Mapping[str, Any]) -> dict[str, EntryRef]:
    out: dict[str, EntryRef] = {}
    for e in iter_entries(doc):
        out.setdefault(e.ref, e)
    return out


def status_of(entry: Mapping[str, Any]) -> str:
    return str(entry.get("status", ""))


def priorities_status(doc: Mapping[str, Any]) -> str:
    """``""`` without priorities, ``"approved"`` when the status says so or is not given, else the status
    itself. Only ``"approved"`` priorities are in use."""
    section = as_map(doc.get(PRIORITIES))
    if not section:
        return ""
    status = section.get("status")
    return "approved" if status is None else str(status)


def is_in_force(entry: Mapping[str, Any]) -> bool:
    """Only an approved entry is in force."""
    return status_of(entry) == "approved"


def without_rejected(doc: Mapping[str, Any]) -> dict[str, Any]:
    """``doc`` as everything but the review sees it: rejected entries are gone, and a section they leave
    empty goes with them, so a rejected entry and a removed one give the same document."""

    def rejected(e: object) -> bool:
        return as_map(e).get("status") == "rejected"

    out = dict(doc)
    for kind in LIST_KINDS:
        items = as_list(out.get(kind))
        kept = [e for e in items if not rejected(e)]
        if len(kept) != len(items):
            if kept:
                out[kind] = kept
            else:
                del out[kind]
    rules = as_map(out.get(RULES_KIND))
    kept_rules = {k: v for k, v in rules.items() if not rejected(v)}
    if len(kept_rules) != len(rules):
        if kept_rules:
            out[RULES_KIND] = kept_rules
        else:
            del out[RULES_KIND]
    return out


def fresh_name(taken: set[str], base: str) -> str:
    i = 2
    while f"{base}_{i}" in taken:
        i += 1
    return f"{base}_{i}"


def provenance_by(entry: Mapping[str, Any]) -> str:
    return str(as_map(entry.get("provenance")).get("by", ""))


# --------------------------------------------------------------------------- token fields


def _leaves(node: Any, path: tuple[str, ...], where: str) -> Iterator[tuple[Any, Any, str]]:
    """``(container, key, location)`` of every leaf the path reaches (``*`` walks list items)."""
    if not path:
        return
    head, rest = path[0], path[1:]
    if head == "*":
        if isinstance(node, list):
            for i, item in enumerate(cast("list[Any]", node)):
                if rest:
                    yield from _leaves(item, rest, f"{where}[{i}]")
                else:
                    yield node, i, f"{where}[{i}]"
        return
    if isinstance(node, dict) and head in node:
        n = cast("dict[str, Any]", node)
        if rest:
            yield from _leaves(n[head], rest, f"{where}.{head}")
        else:
            yield n, head, f"{where}.{head}"


def entry_tokens(kind: str, entry: Mapping[str, Any]) -> list[tuple[str, str, str | None]]:
    """``(location, component token, pin or None)`` for every component token the entry holds."""
    out: list[tuple[str, str, str | None]] = []
    for path, mode in TOKEN_SPECS.get(kind, ()):
        for container, key, loc in _leaves(entry, path, ""):
            value = container[key]
            if not isinstance(value, str) or value == WILDCARD:
                continue
            if mode == "pin" or (mode == "any" and "." in value):
                comp, _, pin = value.partition(".")
                out.append((loc.lstrip("."), comp, pin))
            else:
                out.append((loc.lstrip("."), value, None))
    return out


def rewrite_tokens(kind: str, entry: Mapping[str, Any], fn: Callable[[str], str]) -> dict[str, Any]:
    """A deep copy of ``entry`` with every component token passed through ``fn`` (pins keep their pin)."""
    out = copy.deepcopy(dict(entry))
    for path, mode in TOKEN_SPECS.get(kind, ()):
        for container, key, _ in _leaves(out, path, ""):
            value = container[key]
            if not isinstance(value, str) or value == WILDCARD:
                continue
            if mode == "pin" or (mode == "any" and "." in value):
                comp, dot, pin = value.partition(".")
                container[key] = f"{fn(comp)}{dot}{pin}"
            else:
                container[key] = fn(value)
    return out


# --------------------------------------------------------------------------- hashing


def content_hash(obj: object) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(obj, allow_float=True)).hexdigest()


APPROVAL_FIELDS: Final = ("approved_by", "approved_at")


def without_citation_checks(entry: Mapping[str, Any]) -> dict[str, Any]:
    """A deep copy of ``entry`` without the record of who checked its citations."""
    e = copy.deepcopy(dict(entry))
    for c in as_list(e.get("citations")):
        if isinstance(c, dict):
            for k in CITATION_CHECK_FIELDS:
                cast("dict[str, Any]", c).pop(k, None)
    return e


def approved_form(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The entry as it stands once approved, without the approval stamp: what the approval log hashes.
    Citation checks and a rejection record are not part of it."""
    e = without_citation_checks(entry)
    e.pop("reject", None)
    e["status"] = "approved"
    prov = e.get("provenance")
    if isinstance(prov, dict):
        p = cast("dict[str, Any]", prov)
        for k in APPROVAL_FIELDS:
            p.pop(k, None)
    return e


def approved_entry_hash(entry: Mapping[str, Any]) -> str:
    return content_hash(approved_form(entry))


def equal_docs(a: object, b: object) -> bool:
    return canonical_json(a, allow_float=True) == canonical_json(b, allow_float=True)
