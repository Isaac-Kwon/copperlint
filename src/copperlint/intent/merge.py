"""Merge a proposal (label-miner draft, agent result) into a project intent, and diff two intents.

The merge only ever adds proposed entries or replaces entries that are still proposed. Approved entries,
the ``project``, ``approval_policy`` and ``attestations`` sections and existing component
aliases are never touched; ``priorities`` may be added or replaced only while they are proposed.
Entries are matched by resolved identity: two entries that name the same
parts the same way are one entry, however their aliases are spelled; a proposal alias that names a part
the project already has an alias for is mapped onto the project's alias. Merging the same proposal twice
gives the same document as merging it once.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, cast

from copperlint.core.model import BoardStatic
from copperlint.intent.approval import BUILTIN_NONE, Policy, agent_may_propose, apply_agent_change
from copperlint.intent.entries import (
    ENTRY_KINDS,
    HUMAN_ONLY_SECTIONS,
    PRIORITIES,
    RULES_KIND,
    SET_FIELDS,
    EntryRef,
    as_map,
    entries_by_ref,
    equal_docs,
    fresh_name,
    iter_entries,
    priorities_status,
    rewrite_tokens,
    status_of,
    without_citation_checks,
)
from copperlint.rules.tokens import resolve

_NON_CONTENT: Final = ("id", "provenance", "status", "note", "reject")
_CONSTRAINT_IDENTITY: Final = (
    "kind",
    "a",
    "b",
    "components",
    "net",
    "from",
    "to",
    "mode",
    "frame",
    "relative_to",
    "same_side_as",
    "measure",
    "basis",
    "polygon_mm",
)


@dataclass
class MergeResult:
    doc: dict[str, Any]
    added: list[str] = field(default_factory=lambda: [])
    updated: list[str] = field(default_factory=lambda: [])
    duplicates: list[str] = field(default_factory=lambda: [])
    refused: list[tuple[str, str]] = field(default_factory=lambda: [])
    aliases_added: list[str] = field(default_factory=lambda: [])
    aliases_mapped: list[tuple[str, str]] = field(default_factory=lambda: [])
    ignored_sections: list[str] = field(default_factory=lambda: [])

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.aliases_added)


class _Identity:
    """Identity of component tokens in one document, by board resolution when a board is given."""

    def __init__(self, doc: Mapping[str, Any], static: BoardStatic | None) -> None:
        self.doc = doc
        self.static = static
        self._memo: dict[str, str] = {}

    def of(self, token: str) -> str:
        if token in self._memo:
            return self._memo[token]
        out = self._compute(token)
        self._memo[token] = out
        return out

    def _compute(self, token: str) -> str:
        if self.static is not None:
            row = resolve(self.static, self.doc, token).row
            if row is not None:
                return self.static.footprints[row].key
        if token.startswith(("/", "fp:")):
            return token  # a resolved component id names itself
        a = as_map(as_map(self.doc.get("components")).get(token))
        for k in ("sym_path", "fp_uuid", "ref"):
            if isinstance(a.get(k), str):
                return a[k] if k == "sym_path" else (f"fp:{a[k]}" if k == "fp_uuid" else f"{k}:{a[k]}")
        return f"ref:{token}"

    def of_def(self, definition: Mapping[str, Any]) -> str:
        """Identity of an alias definition that is not (yet) in ``self.doc``."""
        return _Identity({"components": {"_": dict(definition)}}, self.static).of("_")


def content_key(kind: str, entry: Mapping[str, Any], ident: _Identity) -> str:
    """Canonical text of what an entry says: no id, provenance, status or note; tokens by identity;
    unordered lists sorted."""
    body = {k: v for k, v in without_citation_checks(entry).items() if k not in _NON_CONTENT}
    if kind == "fact_overrides":
        # one value per part or net and field
        body = {k: body[k] for k in ("on", "field") if k in body}
    if kind == "limits":
        # one value per rule, parameter and instance: a second proposal for it is the same entry
        body = {k: body[k] for k in ("rule", "param", "on") if k in body}
    if kind == "constraints":
        # what is constrained, not how much: the same kind on the same parts, net or pins is one entry
        body = {k: body[k] for k in _CONSTRAINT_IDENTITY if k in body}
    mapped = rewrite_tokens(kind, body, ident.of)
    if kind == "constraints" and "a" in mapped and "b" in mapped:
        mapped["a"], mapped["b"] = sorted((str(mapped["a"]), str(mapped["b"])))
    if kind == "limits" and isinstance(as_map(mapped.get("on")).get("pair"), list):
        mapped["on"] = {"pair": sorted(str(v) for v in mapped["on"]["pair"])}
    for k in sorted(SET_FIELDS):
        if isinstance(mapped.get(k), list):
            mapped[k] = sorted(mapped[k], key=lambda v: json.dumps(v, sort_keys=True))
    if kind == "net_classes" and isinstance(mapped.get("loads"), list):
        mapped["loads"] = sorted(mapped["loads"], key=lambda v: json.dumps(v, sort_keys=True))
    if kind == "diff_pairs" and mapped.get("p") is not None:
        mapped["pair"] = sorted([str(mapped.pop("p")), str(mapped.pop("n"))])
    return json.dumps(mapped, sort_keys=True, separators=(",", ":"))


def _key(kind: str, ref: str, text: str) -> tuple[str, str, str]:
    return kind, (ref if kind == RULES_KIND else ""), text


def _rejection_text(entry: Mapping[str, Any]) -> str:
    r = as_map(entry.get("reject"))
    text = f": {r['text']}" if r.get("text") else ""
    return f"rejected by {r.get('by')} on {str(r.get('at'))[:10]}: {r.get('reason')}{text}"


def merge_proposal(
    base: Mapping[str, Any],
    proposal: Mapping[str, Any],
    *,
    static: BoardStatic | None = None,
    policy: Policy = BUILTIN_NONE,
) -> MergeResult:
    """Merge ``proposal`` into ``base`` as an agent would: proposals only. Never raises for a refusable
    entry; it lists it in ``refused`` and leaves the rest. The result is checked once more with
    ``apply_agent_change``, which cannot be told to let an approved entry change."""
    out: dict[str, Any] = copy.deepcopy(dict(base))
    res = MergeResult(out)
    if "schema" not in out:
        out["schema"] = proposal.get("schema", "copperlint/intent@0")
    if "project" not in out and "project" in proposal:
        out["project"] = copy.deepcopy(proposal["project"])
    for section in HUMAN_ONLY_SECTIONS:
        if (
            section != "project"
            and section in proposal
            and not equal_docs(proposal[section], base.get(section))
        ):
            res.ignored_sections.append(section)
    if PRIORITIES in proposal and not equal_docs(proposal[PRIORITIES], base.get(PRIORITIES)):
        if priorities_status(base) not in ("", "proposed") or priorities_status(proposal) != "proposed":
            res.ignored_sections.append(PRIORITIES)
        elif not agent_may_propose(PRIORITIES, policy):
            res.refused.append((PRIORITIES, "agents may not propose priorities under this policy"))
        else:
            prov = as_map(as_map(proposal[PRIORITIES]).get("provenance"))
            section = copy.deepcopy(dict(as_map(proposal[PRIORITIES])))
            if any(k in prov for k in ("approved_by", "approved_at")):
                section["provenance"] = {
                    k: v
                    for k, v in as_map(section.get("provenance")).items()
                    if not k.startswith("approved_")
                }
            out[PRIORITIES] = section
            (res.updated if PRIORITIES in base else res.added).append(PRIORITIES)

    # ---- aliases
    table = cast("dict[str, Any]", out.setdefault("components", {}))
    ident_base = _Identity(out, static)
    existing = {ident_base.of(n): n for n in sorted(table)}
    rename: dict[str, str] = {}
    for name, definition in as_map(proposal.get("components")).items():
        d = as_map(definition)
        ident = ident_base.of_def(d)
        if ident in existing:
            if existing[ident] != name:
                rename[name] = existing[ident]
                res.aliases_mapped.append((name, existing[ident]))
            continue
        new_name = name
        if name in table:
            new_name = fresh_name(set(table), name)
            rename[name] = new_name
            res.aliases_mapped.append((name, new_name))
        table[new_name] = copy.deepcopy(dict(d))
        res.aliases_added.append(new_name)
        existing[ident] = new_name
        ident_base = _Identity(out, static)
    if not table:
        out.pop("components")

    def remap(tok: str) -> str:
        return rename.get(tok, tok)

    # ---- entries
    ident = _Identity(out, static)
    current = entries_by_ref(out)
    keys: dict[tuple[str, str, str], str] = {}
    rejected: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    for ref, e in current.items():
        k = _key(e.kind, ref, content_key(e.kind, e.entry, ident))
        keys[k] = ref
        if status_of(e.entry) == "rejected":
            rejected[k] = e.entry
    for pe in iter_entries(proposal):
        incoming = rewrite_tokens(pe.kind, pe.entry, remap)
        ref = pe.ref
        if not agent_may_propose(pe.kind, policy):
            res.refused.append((ref, f"agents may not propose {pe.kind} entries"))
            continue
        if status_of(incoming) != "proposed":
            res.refused.append(
                (ref, f"incoming entry is {status_of(incoming) or 'without status'}, not proposed")
            )
            continue
        prov = as_map(incoming.get("provenance"))
        if "approved_by" in prov or "approved_at" in prov:
            res.refused.append((ref, "incoming entry carries an approval stamp"))
            continue
        if "reject" in incoming or incoming != without_citation_checks(incoming):
            res.refused.append((ref, "incoming entry carries a person's rejection or citation check"))
            continue
        key = content_key(pe.kind, incoming, ident)
        was = rejected.get(_key(pe.kind, ref, key))
        if was is not None:
            res.refused.append((ref, _rejection_text(was)))
            continue
        same = keys.get(_key(pe.kind, ref, key))
        if same is not None:
            res.duplicates.append(ref if same == ref else f"{ref} (same as {same})")
            continue
        have = current.get(ref)
        if have is not None:
            if status_of(have.entry) == "rejected":
                res.refused.append((ref, f"this id was {_rejection_text(have.entry)}; propose a new id"))
                continue
            if status_of(have.entry) == "approved":
                res.refused.append((ref, "an approved entry has this id; propose it under a new id"))
                continue
            _replace(out, have, incoming)
            keys = {k: v for k, v in keys.items() if v != ref}
            keys[_key(pe.kind, ref, key)] = ref
            res.updated.append(ref)
        else:
            _add(out, pe, incoming)
            keys[_key(pe.kind, ref, key)] = ref
            res.added.append(ref)
        current = entries_by_ref(out)
    res.doc = apply_agent_change(base, out, policy)
    return res


def _add(doc: dict[str, Any], pe: EntryRef, entry: dict[str, Any]) -> None:
    if pe.kind == RULES_KIND:
        cast("dict[str, Any]", doc.setdefault(RULES_KIND, {}))[pe.ref.split("/", 1)[1]] = entry
    elif pe.kind in ("board", "decap"):
        doc[pe.kind] = entry
    else:
        doc.setdefault(pe.kind, []).append(entry)


def _replace(doc: dict[str, Any], have: EntryRef, entry: dict[str, Any]) -> None:
    if have.kind == RULES_KIND:
        doc[RULES_KIND][have.ref.split("/", 1)[1]] = entry
    elif have.kind in ("board", "decap"):
        doc[have.kind] = entry
    else:
        items = doc[have.kind]
        for i, e in enumerate(items):
            if isinstance(e, dict) and f"{have.kind}/{cast('dict[str, Any]', e).get('id')}" == have.ref:
                items[i] = entry
                return


# --------------------------------------------------------------------------- diff


@dataclass(frozen=True, slots=True)
class Change:
    op: str  # "added", "removed", "changed"
    ref: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"op": self.op, "ref": self.ref, "detail": self.detail}


def _short(v: object) -> str:
    text = json.dumps(v, sort_keys=True, ensure_ascii=False)
    return text if len(text) <= 120 else text[:117] + "..."


def _status_text(e: Mapping[str, Any]) -> str:
    return status_of(e) or "no status"


def diff_docs(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[Change]:
    """Entry-level differences, in a fixed order: entries (section order), aliases, other sections."""
    out: list[Change] = []
    a, b = entries_by_ref(old), entries_by_ref(new)
    order = [*a, *(r for r in b if r not in a)]
    kind_rank = {k: i for i, k in enumerate(ENTRY_KINDS)}

    def rank(r: str) -> tuple[int, str]:
        e = a.get(r) or b[r]
        return kind_rank[e.kind], r

    for ref in sorted(order, key=rank):
        ea, eb = a.get(ref), b.get(ref)
        if ea is None and eb is not None:
            out.append(
                Change(
                    "added",
                    ref,
                    f"({_status_text(eb.entry)}, by {as_map(eb.entry.get('provenance')).get('by')})",
                )
            )
        elif eb is None and ea is not None:
            out.append(Change("removed", ref, f"({_status_text(ea.entry)})"))
        elif ea is not None and eb is not None and not equal_docs(ea.entry, eb.entry):
            parts: list[str] = []
            for k in sorted(set(ea.entry) | set(eb.entry)):
                if not equal_docs(ea.entry.get(k), eb.entry.get(k)):
                    parts.append(f"{k}: {_short(ea.entry.get(k))} -> {_short(eb.entry.get(k))}")
            out.append(Change("changed", ref, "; ".join(parts)))
    ca, cb = as_map(old.get("components")), as_map(new.get("components"))
    for name in sorted(set(ca) | set(cb)):
        if name not in ca:
            out.append(Change("added", f"components/{name}", _short(cb[name])))
        elif name not in cb:
            out.append(Change("removed", f"components/{name}", _short(ca[name])))
        elif not equal_docs(ca[name], cb[name]):
            out.append(Change("changed", f"components/{name}", f"{_short(ca[name])} -> {_short(cb[name])}"))
    for section in ("schema", "project", "approval_policy", "priorities", "attestations"):
        if not equal_docs(old.get(section), new.get(section)):
            out.append(
                Change("changed", section, f"{_short(old.get(section))} -> {_short(new.get(section))}")
            )
    other = sorted(
        k for k in set(old) | set(new) if k.startswith("x-") and not equal_docs(old.get(k), new.get(k))
    )
    out.extend(Change("changed", k, f"{_short(old.get(k))} -> {_short(new.get(k))}") for k in other)
    return out


def render_diff(changes: Sequence[Change]) -> str:
    if not changes:
        return "no differences\n"
    sign = {"added": "+", "removed": "-", "changed": "~"}
    lines = [f"{sign[c.op]} {c.ref}  {c.detail}" for c in changes]
    n = {op: sum(1 for c in changes if c.op == op) for op in sign}
    lines.append(f"{n['added']} added, {n['removed']} removed, {n['changed']} changed")
    return "\n".join(lines) + "\n"


def entry_list(doc: Mapping[str, Any]) -> list[str]:
    return [e.ref for e in iter_entries(doc)]
