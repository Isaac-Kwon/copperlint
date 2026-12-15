"""Allowances: HARD cases a person marked legitimate because the specification makes them so.

An allowance is an approved ``limits`` entry with ``param: allow`` and an ``allowance`` block. The rules do
not see it: after a rule ran, the engine moves each matched instance out of the violations into the report's
``allowed`` list. Which rules take one, with which basis, at which scope and which imported DRC types go with
them is declared in the rule catalogue.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from copperlint.core.model import BoardStatic
from copperlint.intent.approval import is_human
from copperlint.intent.evidence import stale_parts
from copperlint.rules.base import InstanceKey, Unknown, Violation
from copperlint.rules.params import pair_key, selector_keys, selector_kind
from copperlint.rules.registry import AllowanceSpec, CatalogEntry
from copperlint.rules.report import violation_id

__all__ = [
    "Allow",
    "Allowances",
    "allowance_specs",
    "basis_missing",
    "match_keys",
    "resolve_allowances",
]

_CITED = ("fab_process", "datasheet")
_MIN_NOTE = 12
_AREALESS_DRC = "): Items not allowed (keepout area)"
"""End of the hint of KiCad's keepout item: it names the offending item, never the rule area."""


@dataclass(frozen=True, slots=True)
class Allow:
    """One usable allowance entry for one instance key."""

    entry: str
    rule: str
    key: str
    basis: str
    cited: bool
    consequence: Mapping[str, str] | None = None
    within: str | None = None


def allowance_specs(catalog: Sequence[CatalogEntry]) -> dict[str, AllowanceSpec]:
    """Rule id to what an allowance of it may say; a rule not listed takes none."""
    return {e.id: e.allowance for e in catalog if e.allowance is not None}


def basis_missing(entry: Mapping[str, Any], basis: str) -> str:
    """What the entry still needs for ``basis``; empty when it has it."""
    if not basis:
        return "an allowance with a basis"
    if basis in _CITED and not entry.get("citations"):
        return f"a citation for the {basis} basis"
    if basis not in _CITED and len(str(entry.get("note", "")).strip()) < _MIN_NOTE:
        return f"a note of at least {_MIN_NOTE} characters for the {basis} basis"
    return ""


def _id_keys(ids: Sequence[str]) -> tuple[str, ...]:
    keys = [InstanceKey("part", i) for i in ids]
    if len(keys) == 1:
        return (keys[0].text(),)
    if len(keys) == 2:
        return (pair_key(keys[0], keys[1]).text(),)
    return ()


def match_keys(v: Violation) -> tuple[str, ...]:
    """Key texts an allowance may name this violation by: the rule's own list (``extra["allow_keys"]``),
    else the part, or the pair of two parts."""
    own = v.extra.get("allow_keys")
    if own is not None:
        return tuple(str(k) for k in cast("Sequence[object]", own))
    return _id_keys(v.ids)


def _map(x: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", x) if isinstance(x, Mapping) else {}


def _area_name(intent: Mapping[str, Any], within: str) -> str:
    """``keepouts/<id>`` is the rule area that entry names; any other text is an area name itself."""
    section, _, ident = within.partition("/")
    if section != "keepouts" or not ident:
        return within
    keepouts: Sequence[object] = intent.get("keepouts") or []
    for raw in keepouts:
        e = _map(raw)
        if e.get("id") == ident and e.get("rule_area"):
            return str(e["rule_area"])
    return within


def _names_area(text: str, name: str) -> bool:
    """``text`` names the area ``name`` as a whole quoted or bracketed span, not as a part of a longer one."""
    return any(f"{a}{name}{b}" in text for a, b in (("'", "'"), ('"', '"'), ("[", "]")))


def _row(vid: str, rule: str, refs: Sequence[str], ids: Sequence[str], a: Allow) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": vid,
        "rule": rule,
        "refs": list(refs),
        "ids": list(ids),
        "key": a.key,
        "basis": a.basis,
        "entry": a.entry,
        "cited": a.cited,
    }
    if a.consequence:
        out["consequence"] = dict(a.consequence)
    return out


@dataclass(frozen=True, slots=True)
class Allowances:
    """The usable allowances of an intent, sorted by (rule, key, entry), and the entries left out."""

    specs: Mapping[str, AllowanceSpec]
    rows: tuple[Allow, ...] = ()
    issues: tuple[Unknown, ...] = ()

    def find(self, rule: str, keys: Sequence[str], areas: Sequence[str] = ()) -> Allow | None:
        for a in self.rows:
            if a.rule == rule and a.key in keys and (a.within is None or a.within in areas):
                return a
        return None

    def split(self, vs: Sequence[Violation]) -> tuple[list[Violation], list[dict[str, Any]]]:
        """``vs`` of one HARD rule as (still violations, rows of the report's ``allowed`` list)."""
        kept: list[Violation] = []
        passed: list[dict[str, Any]] = []
        for v in vs:
            areas = cast("Sequence[str]", v.extra.get("allow_areas", ()))
            a = self.find(v.rule, match_keys(v), areas)
            if a is None:
                kept.append(v)
                continue
            vid = violation_id(v.rule, v.ids, v.discriminator)
            passed.append(_row(vid, v.rule, v.refs, v.ids, a))
        return kept, passed

    def split_drc(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Imported DRC rows as (kept, rows of ``allowed``). A HARD ``DRC-<type>`` row is allowed by an
        entry of a rule whose catalogue row lists the type. An entry narrowed by ``within`` needs the area's
        whole name, quoted or bracketed, in the DRC text, else the item stays; KiCad's own area-less keepout
        item (it never names the area) is matched by the entry's part alone."""
        kept: list[dict[str, Any]] = []
        passed: list[dict[str, Any]] = []
        for raw in rows:
            row = dict(raw)
            rule = str(row.get("rule", ""))
            found: Allow | None = None
            if row.get("tier") == "HARD" and rule.startswith("DRC-"):
                keys = _id_keys([str(i) for i in row.get("ids", [])])
                hint = str(row.get("hint", ""))
                arealess = hint.endswith(_AREALESS_DRC)
                areas = [
                    a.within
                    for a in self.rows
                    if a.within is not None and (arealess or _names_area(hint, a.within))
                ]
                for native, spec in sorted(self.specs.items()):
                    if rule[4:] in spec.drc:
                        found = self.find(native, keys, areas)
                        if found is not None:
                            break
            if found is None:
                kept.append(row)
            else:
                passed.append(_row(str(row["id"]), rule, row.get("refs", []), row.get("ids", []), found))
        return kept, passed


def resolve_allowances(
    static: BoardStatic, intent: Mapping[str, Any], specs: Mapping[str, AllowanceSpec]
) -> Allowances:
    """The allowances a person approved that can be used. One approved under a policy or tool name, on a
    rule, basis or scope the catalogue does not allow, without its citation or note, or on a changed part
    is left out and listed."""
    rows: list[Allow] = []
    issues: list[Unknown] = []
    limits: Sequence[object] = intent.get("limits") or []
    for raw in limits:
        e = _map(raw)
        if e.get("param") != "allow" or e.get("status") != "approved" or e.get("value") is not True:
            continue
        ref = f"limits/{e.get('id')}"
        rule = str(e.get("rule", ""))
        al = _map(e.get("allowance"))
        basis = str(al.get("basis", ""))
        spec = specs.get(rule)
        sel = selector_keys(static, intent, e.get("on"))
        why = ""
        if not is_human(str(_map(e.get("provenance")).get("approved_by", ""))):
            why = "an allowance needs a person's approval"
        elif spec is None:
            why = f"{rule} takes no allowance"
        elif basis and basis not in spec.bases:
            why = f"{rule} takes no {basis} basis"
        elif missing := basis_missing(e, basis):
            why = f"needs {missing}"
        elif rule == "HARD-KEEPOUT" and not al.get("within"):
            why = f"{rule} is allowed only within a named keepout area"
        elif sel.error is not None:
            why = sel.error
        elif selector_kind(e.get("on")) not in spec.scopes:
            why = f"{rule} is allowed per {' or '.join(spec.scopes)} only"
        if why:
            issues.append(Unknown("override_invalid", f"{ref}: {why}"))
            continue
        if stale := tuple(stale_parts(e, static)):
            detail = f"{ref}: bound part changed ({', '.join(stale)}); allowance not applied"
            issues.append(Unknown("override_stale", detail, ids=stale))
            continue
        within = al.get("within")
        consequence = {str(n): str(v) for n, v in _map(al.get("consequence")).items()}
        for k in sel.keys:
            rows.append(
                Allow(
                    ref,
                    rule,
                    k.text(),
                    basis,
                    bool(e.get("citations")),
                    consequence or None,
                    None if within is None else _area_name(intent, str(within)),
                )
            )
    rows.sort(key=lambda a: (a.rule, a.key, a.entry))
    return Allowances(specs, tuple(rows), tuple(issues))
