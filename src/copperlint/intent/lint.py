"""Intent linter: schema validation plus the semantic checks a schema cannot express.

Pure: it reads the document (and, when given, the board model and the rule set) and returns findings in
a fixed order; it never touches the board file and never writes. Findings are ``error`` (the intent cannot
be trusted as it stands), ``warning`` (probably wrong or stale) or ``info``.

Checks, by code:

* ``schema``, ``bad-timestamp``, ``duplicate-id``
* names: ``unknown-name``, ``unresolved-alias``, ``stale-symbol-path``, ``ref-only-identity``,
  ``ambiguous-ref``, ``duplicate-ref``, ``duplicate-alias``, ``unknown-pin``, ``unknown-net``
* conflicts: ``part-in-two-partitions``, ``anchor-conflict``, ``anchor-in-keepout``,
  ``diffpair-class-mismatch``, ``diffpair-kicad-class-mismatch``, ``net-in-two-pairs``,
  ``net-in-two-classes``, ``current-path-net-mismatch``, ``lead-not-member``, ``macro-overlap``
* frame: ``position-outside-board``, ``position-off-outline``, ``region-outside-board``
* parameters: ``unknown-rule``, ``rule-not-implemented``, ``unknown-param``, ``bad-param-value``
* ``layout_patterns`` entries: see ``patterns.model`` (``pattern_width``, ``chain_path``, ...)
* attestations: ``attestation-stale``, ``attestation-by-ai``, ``unknown-manual-item``
* approval state: ``approved-without-approver``, ``priorities-missing``, ``priorities-proposed``
* ``net_signals`` entries: ``signal-basis-missing``, ``signal-basis-orphan``, ``signal-cite-missing``,
  ``signal-victim-guess`` (errors: a proposal with one is refused), ``signal-class-conflict`` (warning: a
  record that contradicts the net's class kind)
* ``routing`` zone params: ``zone-param`` (error: a zone field outside its values), ``zone-no-partition``
  (warning: zones asked for and no approved analog / digital partition to build them from)
* ``routing`` terms: ``routing-term-no-effect`` (warning: a switch for a rule the router builds no term
  of, so it changes nothing)
* ``constraints`` entries: see ``constraint_lint`` (``constraint-field``, ``primitive-duplicates-rule``,
  ``primitive-redundant``; names and pins are checked with the other sections)
* citations and bound parts: see ``citation_lint`` (``citation-missing``, ``citation-unverified``,
  ``citation-doc-missing``, ``entry-unbound``, ``entry-stale``)

Names are resolved with the one resolver every rule uses (symbol path, footprint uuid, reference
designator, in that order).
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatchcase
from typing import Any, Final, cast

import yaml
from jsonschema import Draft202012Validator

from copperlint.core.geometry import point_in
from copperlint.core.model import BoardStatic, Footprint, Placement, document_hash
from copperlint.core.units import mm_to_nm
from copperlint.data_files import data_dir
from copperlint.intent.citation_lint import citation_findings
from copperlint.intent.constraint_lint import Names, constraint_findings
from copperlint.intent.entries import (
    EntryRef,
    Finding,
    as_list,
    as_map,
    entry_tokens,
    iter_entries,
    priorities_status,
    provenance_by,
    sort_findings,
    status_of,
)
from copperlint.intent.evidence import CitationCheck, stale_parts
from copperlint.intent.patterns.model import pattern_findings
from copperlint.intent.zone_params import read_zone_params
from copperlint.rules.allowance import basis_missing
from copperlint.rules.base import Rule
from copperlint.rules.builtin._signal import FIELDS as SIGNAL_FIELDS
from copperlint.rules.builtin._signal import MEDIUM_MAX_PS as SIGNAL_MEDIUM_MAX_PS
from copperlint.rules.builtin._signal import VICTIM_FIELDS as SIGNAL_VICTIM_FIELDS
from copperlint.rules.copper_terms import ROUTER_BUILT, TERM_RULE_IDS
from copperlint.rules.params import (
    ParamError,
    analyse_overrides,
    check_value,
    selector_keys,
    selector_kind,
)
from copperlint.rules.tokens import resolve

SCHEMA_PATH: Final = data_dir("schemas") / "intent.schema.json"
POLICY_SCHEMA_PATH: Final = data_dir("schemas") / "approval-policy.schema.json"
_MACHINE_NAMES: Final = re.compile(r"^(ai|claude|gpt|gemini|llm|bot|policy|auto|skill)([:_ -]|$)", re.I)


# --------------------------------------------------------------------------- yaml in and out


class _PlainLoader(yaml.SafeLoader):
    """Keeps timestamps as strings, as the intent schema expects, and reads booleans as YAML 1.2 does:
    only ``true`` and ``false``, so a key named ``on`` (a ``limits`` selector) stays a string."""


_TRUE_FALSE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_PlainLoader.yaml_implicit_resolvers = {
    k: [
        (tag, _TRUE_FALSE if tag == "tag:yaml.org,2002:bool" else rx)
        for tag, rx in v
        if tag != "tag:yaml.org,2002:timestamp"
    ]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def loads_intent(text: str) -> dict[str, Any]:
    """Parse intent YAML; raises ``ValueError`` when it is not a mapping."""
    try:
        doc: Any = yaml.load(text, Loader=_PlainLoader)  # noqa: S506 - safe loader subclass
    except yaml.YAMLError as exc:
        raise ValueError(f"not valid YAML: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError("an intent file must hold a mapping")
    return cast("dict[str, Any]", doc)


def dumps_intent(doc: Mapping[str, Any]) -> str:
    """Intent YAML text: document order kept, so a merge changes only what it adds."""
    return yaml.safe_dump(dict(doc), sort_keys=False, default_flow_style=False, allow_unicode=True, width=110)


def load_schema() -> dict[str, Any]:
    return cast("dict[str, Any]", json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def schema_findings(doc: Mapping[str, Any], schema: Mapping[str, Any] | None = None) -> list[Finding]:
    validator = Draft202012Validator(dict(schema if schema is not None else load_schema()))
    errors = sorted(
        validator.iter_errors(dict(doc)),  # pyright: ignore[reportUnknownMemberType]
        key=lambda e: ([str(p) for p in e.absolute_path], e.message),
    )
    return [Finding("error", "schema", _path(e.absolute_path), e.message) for e in errors]


def policy_schema_errors(doc: Any) -> list[str]:
    """Problems of an approval policy document against ``approval-policy.schema.json``, as
    ``<path>: <message>`` lines in a fixed order; empty when it validates."""
    schema = cast("dict[str, Any]", json.loads(POLICY_SCHEMA_PATH.read_text(encoding="utf-8")))
    errors = sorted(
        Draft202012Validator(schema).iter_errors(doc),  # pyright: ignore[reportUnknownMemberType]
        key=lambda e: ([str(p) for p in e.absolute_path], e.message),
    )
    return [f"{_path(e.absolute_path)}: {e.message}" for e in errors]


def _path(parts: Collection[object]) -> str:
    out = ""
    for p in parts:
        out += f"[{p}]" if isinstance(p, int) else (f".{p}" if out else str(p))
    return out or "(root)"


# --------------------------------------------------------------------------- context


@dataclass(frozen=True)
class CheckContext:
    """What the board adds to the checks. Every field is optional; a check needing a missing one is skipped.

    ``rules`` are the implemented rules (their parameters are checked); ``catalog_ids`` lists every rule id
    that exists, implemented or planned; ``manual_items`` the ids of the manual catalogue rows;
    ``state_hash`` the board's current state hash (full-board attestations compare against it).
    """

    static: BoardStatic | None = None
    placement: Placement | None = None
    rules: Sequence[Rule] = ()
    catalog_ids: Collection[str] = ()
    manual_items: Collection[str] | None = None
    state_hash: str | None = None
    schema: Mapping[str, Any] | None = field(default=None, compare=False)
    cited_checks: Mapping[str, Sequence[CitationCheck]] | None = field(default=None, compare=False)
    """Citation check results per entry ref (from the document store); without them the citation findings
    that need the documents are skipped."""
    allowable: Mapping[str, Collection[str]] = field(default_factory=lambda: {}, compare=False)
    """Rule id to the bases an allowance of that HARD rule may have; a rule not listed takes none."""
    allow_scopes: Mapping[str, Collection[str]] = field(default_factory=lambda: {}, compare=False)
    """Rule id to the selector kinds its allowance may use."""
    facts: Mapping[str, Any] | None = field(default=None, compare=False)
    """The board's facts document; the checks of ``constraints`` entries that compare them with the named
    rules (decoupling, crystal, protection) compute it from the board when it is not given."""


# --------------------------------------------------------------------------- scoped attestations


def scope_hash(
    static: BoardStatic,
    placement: Placement | None,
    doc: Mapping[str, Any],
    components: Collection[str],
    nets: Collection[str],
) -> str:
    """Hash of everything a scoped attestation covers: the named components (static data and, when a
    placement is given, pose) and the named nets (the net record and which pads belong to it).

    Components are named by alias or reference designator and hashed by their stable identity, so renaming
    an alias changes nothing; a name that no longer resolves hashes as missing, which changes the hash.
    """
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tok in sorted(set(components)):
        row = resolve(static, doc, tok).row
        if row is None:
            items.append({"component": tok, "missing": True})
            continue
        fp = static.footprints[row]
        if fp.key in seen:
            continue
        seen.add(fp.key)
        item: dict[str, Any] = {"component": fp.key, "footprint": fp}
        if placement is not None:
            item["pose"] = [
                int(placement.x[row]),
                int(placement.y[row]),
                int(placement.rot[row]),
                int(placement.side[row]),
                bool(placement.locked[row]),
            ]
        items.append(item)
    items.sort(key=lambda d: str(d["component"]))
    for name in sorted(set(nets)):
        idx = static.net_index.get(name)
        if idx is None:
            items.append({"net": name, "missing": True})
            continue
        members = sorted((fp.key, p.number) for fp in static.footprints for p in fp.pads if p.net == name)
        items.append({"net": name, "record": static.nets[idx], "pads": [list(m) for m in members]})
    return document_hash({"kind": "copperlint/attestation-scope@0", "items": items})


def make_scope(
    static: BoardStatic,
    placement: Placement | None,
    doc: Mapping[str, Any],
    components: Sequence[str],
    nets: Sequence[str],
) -> dict[str, Any]:
    """The ``scope`` object to store with a new attestation."""
    comps = sorted(set(components))
    ns = sorted(set(nets))
    return {"components": comps, "nets": ns, "hash": scope_hash(static, placement, doc, comps, ns)}


def attestation_state(
    att: Mapping[str, Any],
    doc: Mapping[str, Any],
    ctx: CheckContext,
) -> tuple[str, str]:
    """``(state, why)``: ``current``, ``stale`` or ``unknown`` (not decidable with this context).

    A scoped attestation is current while its scope hash still matches; one without a scope is a
    full-board attestation and is current only while the board's state hash equals the recorded one.
    """
    scope = as_map(att.get("scope"))
    if scope:
        if ctx.static is None:
            return "unknown", "no board given"
        now = scope_hash(
            ctx.static,
            ctx.placement,
            doc,
            [str(c) for c in as_list(scope.get("components"))],
            [str(n) for n in as_list(scope.get("nets"))],
        )
        if now == scope.get("hash"):
            return "current", "named components and nets unchanged"
        return "stale", "a named component or net changed since the attestation"
    if ctx.state_hash is None:
        return "unknown", "no state hash given"
    if att.get("state_hash") == ctx.state_hash:
        return "current", "board state unchanged"
    return "stale", "the board state changed since the attestation (no scope recorded)"


# --------------------------------------------------------------------------- the checker


class _Checker:
    def __init__(self, doc: Mapping[str, Any], ctx: CheckContext) -> None:
        self.doc = doc
        self.ctx = ctx
        self.static = ctx.static
        self.out: list[Finding] = []
        self.all_entries = list(iter_entries(doc))
        # a rejected entry is not checked: it has no effect
        self.rejected = {e.ref for e in self.all_entries if status_of(e.entry) == "rejected"}
        self.entries = [e for e in self.all_entries if status_of(e.entry) != "rejected"]
        self.aliases = as_map(doc.get("components"))
        self._res: dict[str, Any] = {}
        self._facts: Mapping[str, Any] | None = None

    # ---- helpers
    def add(self, sev: str, code: str, path: str, msg: str, entry: str | None = None) -> None:
        self.out.append(Finding(cast("Any", sev), code, path, msg, entry))

    def soft(self, e: EntryRef) -> str:
        """``error`` for an approved entry, ``warning`` for a proposed one."""
        return "error" if status_of(e.entry) == "approved" else "warning"

    def res(self, token: str) -> Any:
        if token not in self._res and self.static is not None:
            self._res[token] = resolve(self.static, self.doc, token)
        return self._res.get(token)

    def row(self, token: str) -> int | None:
        r = self.res(token)
        return None if r is None else r.row

    def footprint(self, token: str) -> Footprint | None:
        row = self.row(token)
        return None if row is None or self.static is None else self.static.footprints[row]

    def identity(self, token: str) -> str:
        fp = self.footprint(token)
        if fp is not None:
            return fp.key
        a = as_map(self.aliases.get(token))
        for k in ("sym_path", "fp_uuid", "ref"):
            if isinstance(a.get(k), str):
                return f"{k}:{a[k]}"
        return f"ref:{token}"

    def nets_matching(self, name: str) -> list[str]:
        if self.static is None:
            return []
        names = [n.name for n in self.static.nets]
        if any(c in name for c in "*?["):
            return [n for n in names if fnmatchcase(n, name)]
        return [name] if name in self.static.net_index else []

    def pin_nets(self, token: str, pin: str) -> list[str | None] | None:
        """Nets of the pads named by ``pin`` (number or function); ``None`` when no such pad."""
        fp = self.footprint(token)
        if fp is None:
            return None
        pads = [p for p in fp.pads if p.number == pin or p.pinfunction == pin]
        return [p.net for p in pads] if pads else None

    def board_facts(self) -> Mapping[str, Any]:
        if self._facts is None:
            if self.ctx.facts is not None:
                self._facts = self.ctx.facts
            elif self.static is not None:
                from copperlint.intent.facts import extract_facts

                self._facts = extract_facts(self.static, None, self.doc, {})
            else:
                self._facts = {}
        return self._facts

    # ---- run
    def run(self) -> list[Finding]:
        self.timestamps()
        self.duplicate_ids()
        self.alias_table()
        self.names()
        self.nets()
        self.conflicts()
        self.frame()
        self.params()
        self.limits()
        self.attestations()
        self.approval_state()
        self.out += citation_findings(self.entries, static=self.static, cited_checks=self.ctx.cited_checks)
        self.out += constraint_findings(
            self.entries,
            self.doc,
            Names(self.static, self.identity, self.row, self.board_facts, self.soft),
        )
        patterns = pattern_findings(self.doc, self.static, self.identity, self.row)
        self.out += [f for f in patterns if f.entry not in self.rejected]
        return sort_findings(self.out)

    # ---- timestamps and ids
    def timestamps(self) -> None:
        def check(v: object, path: str) -> None:
            if v is None:
                return
            try:
                datetime.fromisoformat(str(v))
            except ValueError:
                self.add("error", "bad-timestamp", path, f"{v!r} is not an ISO 8601 date-time")

        for e in self.entries:
            check(as_map(e.entry.get("provenance")).get("at"), f"{e.path}.provenance.at")
            check(as_map(e.entry.get("provenance")).get("approved_at"), f"{e.path}.provenance.approved_at")
        check(
            as_map(as_map(self.doc.get("priorities")).get("provenance")).get("at"), "priorities.provenance.at"
        )
        for i, a in enumerate(as_list(self.doc.get("attestations"))):
            check(as_map(a).get("at"), f"attestations[{i}].at")

    def duplicate_ids(self) -> None:
        seen: dict[str, str] = {}
        for e in self.all_entries:
            if e.ref in seen:
                self.add("error", "duplicate-id", e.path, f"{e.ref} is already used at {seen[e.ref]}", e.ref)
            else:
                seen[e.ref] = e.path

    # ---- names
    def alias_table(self) -> None:
        by_ref: dict[str, list[str]] = {}
        by_sym: dict[str, list[str]] = {}
        by_uuid: dict[str, list[str]] = {}
        for name in sorted(self.aliases):
            a = as_map(self.aliases[name])
            if isinstance(a.get("ref"), str):
                by_ref.setdefault(a["ref"], []).append(name)
            if isinstance(a.get("sym_path"), str):
                by_sym.setdefault(a["sym_path"], []).append(name)
            if isinstance(a.get("fp_uuid"), str):
                by_uuid.setdefault(a["fp_uuid"], []).append(name)
        for ref, names in sorted(by_ref.items()):
            ref_only = [n for n in names if not self._strong(n)]
            if ref_only and len({self._alias_key(n) for n in names}) > 1:
                self.add(
                    "error",
                    "duplicate-ref",
                    f"components.{ref_only[0]}",
                    f"alias {ref_only[0]} is known by reference {ref} only, shared with {', '.join(names)}",
                )
        for what, table in (("symbol path", by_sym), ("footprint uuid", by_uuid)):
            for key, names in sorted(table.items()):
                if len(names) > 1:
                    self.add(
                        "warning",
                        "duplicate-alias",
                        f"components.{names[0]}",
                        f"aliases {', '.join(names)} share {what} {key}",
                    )
        if self.static is None:
            return
        used_by_approved: set[str] = set()
        for e in self.entries:
            if status_of(e.entry) == "approved":
                used_by_approved.update(t for _, t, _ in entry_tokens(e.kind, e.entry))
        for name in sorted(self.aliases):
            r = self.res(name)
            path = f"components.{name}"
            if r.row is None:
                sev = "error" if name in used_by_approved else "warning"
                self.add(sev, "unresolved-alias", path, f"alias {name} names no part on the board: {r.note}")
            elif r.via == "ref":
                self.add(
                    "warning",
                    "ref-only-identity",
                    path,
                    f"alias {name} resolves by reference designator only; add a symbol path or uuid",
                )
            elif r.note:
                self.add("warning", "stale-symbol-path", path, f"alias {name}: {r.note}")

    def _strong(self, name: str) -> bool:
        a = as_map(self.aliases.get(name))
        return isinstance(a.get("sym_path"), str) or isinstance(a.get("fp_uuid"), str)

    def _alias_key(self, name: str) -> str:
        a = as_map(self.aliases.get(name))
        return str(a.get("sym_path") or a.get("fp_uuid") or a.get("ref") or name)

    def names(self) -> None:
        if self.static is None:
            return
        for e in self.entries:
            for loc, tok, pin in entry_tokens(e.kind, e.entry):
                path = f"{e.path}.{loc}"
                if tok in self.aliases:
                    continue  # alias problems are reported once, on the alias
                r = self.res(tok)
                if r.row is None:
                    ambiguous = r.note is not None and "shared by" in r.note
                    code = "ambiguous-ref" if ambiguous else "unknown-name"
                    self.add(self.soft(e), code, path, f"{tok}: {r.note}", e.ref)
                    continue
                if pin is not None:
                    self._pin(e, path, tok, pin)
            for loc, tok, pin in entry_tokens(e.kind, e.entry):
                if tok in self.aliases and pin is not None and self.row(tok) is not None:
                    self._pin(e, f"{e.path}.{loc}", tok, pin)

    def _pin(self, e: EntryRef, path: str, tok: str, pin: str) -> None:
        if self.pin_nets(tok, pin) is None:
            fp = self.footprint(tok)
            self.add(
                self.soft(e), "unknown-pin", path, f"{tok} ({fp.ref if fp else '?'}) has no pin {pin}", e.ref
            )

    def nets(self) -> None:
        if self.static is None:
            return
        for e in self.entries:
            names: list[tuple[str, str]] = []
            if e.kind == "net_classes":
                names = [(f"nets[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get("nets")))]
            elif e.kind == "matched_groups":
                names = [(f"nets[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get("nets")))]
            elif e.kind == "diff_pairs":
                names = [("p", str(e.entry.get("p"))), ("n", str(e.entry.get("n")))]
            elif e.kind == "ground_domains":
                for di, d in enumerate(as_list(e.entry.get("domains"))):
                    names += [
                        (f"domains[{di}].nets[{ni}]", str(n))
                        for ni, n in enumerate(as_list(as_map(d).get("nets")))
                    ]
            elif e.kind == "data_converters":
                for key in ("analog_ground_nets", "digital_ground_nets"):
                    names += [(f"{key}[{ni}]", str(n)) for ni, n in enumerate(as_list(e.entry.get(key)))]
            elif e.kind == "symmetric_pairs":
                names = [(f"nets[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get("nets")))]
            elif e.kind == "guards":
                names = [(f"guarded[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get("guarded")))]
                names += [
                    (f"ignore_nets[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get("ignore_nets")))
                ]
                if e.entry.get("guard") is not None:
                    names.append(("guard", str(e.entry.get("guard"))))
            elif e.kind == "filters" and e.entry.get("kind") == "psu_filter":
                names = [
                    ("raw_net", str(e.entry.get("raw_net"))),
                    ("clean_net", str(e.entry.get("clean_net"))),
                ]
            elif e.kind == "sensor_chains":
                names = [("p", str(e.entry.get("p"))), ("n", str(e.entry.get("n")))]
            elif e.kind == "ac_couplings":
                names = [("bias_net", str(e.entry.get("bias_net")))]
            elif e.kind == "supply_chains":
                names = [(f"rails[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get("rails")))]
            elif e.kind == "ldos":
                names = [
                    (f"ground_nets[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get("ground_nets")))
                ]
            elif e.kind == "decap_requirements":
                names = [("rail", str(e.entry.get("rail")))]
            elif e.kind == "routing":
                scope = as_map(e.entry.get("scope"))
                for key in ("nets", "exclude_nets"):
                    names += [(f"scope.{key}[{i}]", str(n)) for i, n in enumerate(as_list(scope.get(key)))]
                names += [
                    (f"nets[{i}].net", str(as_map(n).get("net")))
                    for i, n in enumerate(as_list(e.entry.get("nets")))
                ]
            elif e.kind == "net_signals":
                names = [(f"nets[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get("nets")))]
            elif e.kind == "regulators":
                for key in ("switch_nets", "sensitive_nets", "ignore_nets"):
                    names += [(f"{key}[{i}]", str(n)) for i, n in enumerate(as_list(e.entry.get(key)))]
                for key in ("feedback_net", "output_net", "input_net"):
                    if e.entry.get(key) is not None:
                        names.append((key, str(e.entry.get(key))))
            for loc, n in names:
                if self.nets_matching(n):
                    continue
                if e.kind in ("matched_groups", "symmetric_pairs", "sensor_chains") and "+" in n:
                    parts = n.split("+")
                    if all(self.nets_matching(p) for p in parts):
                        continue
                self.add(
                    self.soft(e), "unknown-net", f"{e.path}.{loc}", f"no net named {n} on the board", e.ref
                )

    # ---- conflicts
    def conflicts(self) -> None:
        self.partitions()
        self.anchors()
        self.groups()
        self.diff_pairs()
        self.net_classes()
        self.net_signals()
        self.routing_zones()
        self.routing_terms()
        self.current_paths()
        self.ground_domains()
        self.keepouts()

    def partitions(self) -> None:
        owner: dict[str, list[tuple[str, str, str]]] = {}
        for e in self.entries:
            if e.kind != "partitions":
                continue
            for i, tok in enumerate(as_list(e.entry.get("components"))):
                owner.setdefault(self.identity(str(tok)), []).append(
                    (e.ref, f"{e.path}.components[{i}]", str(tok))
                )
        for _ident, where in sorted(owner.items()):
            refs = sorted({r for r, _, _ in where})
            if len(refs) > 1:
                fp = self.footprint(where[0][2])
                self.add(
                    "error",
                    "part-in-two-partitions",
                    where[1][1],
                    f"{fp.ref if fp else where[0][2]} is in partitions {', '.join(refs)}",
                    refs[0],
                )

    def anchors(self) -> None:
        by_part: dict[str, list[EntryRef]] = {}
        for e in self.entries:
            if e.kind == "anchors":
                by_part.setdefault(self.identity(str(e.entry.get("component"))), []).append(e)
        for ident, es in sorted(by_part.items()):
            if len(es) > 1:
                # one entry with the edge and another with the position say what one entry with both says
                split = any("edge" in x.entry and "at_mm" not in x.entry for x in es) and any(
                    "at_mm" in x.entry and "edge" not in x.entry for x in es
                )
                self.add(
                    "error",
                    "anchor-conflict",
                    es[1].path,
                    f"{', '.join(x.ref for x in es)} anchor the same part ({ident})"
                    + ("; merge into one entry" if split else ""),
                    es[1].ref,
                )
        if self.static is None:
            return
        for e in self.entries:
            if e.kind != "anchors" or "at_mm" not in e.entry:
                continue
            pt = self._local(e.entry["at_mm"])
            if pt is None:
                continue
            side = "bottom" if e.entry.get("side") == "bottom" else "top"
            prefix = "B." if side == "bottom" else "F."
            fp = self.footprint(str(e.entry.get("component")))
            for area in self.static.rule_areas:
                if "footprints" not in area.forbids:
                    continue
                if area.layers and not any(
                    layer.startswith(prefix) or layer.startswith("*") for layer in area.layers
                ):
                    continue
                if fp is not None and area.name == fp.ref:
                    continue  # a keepout named after the part is the part's own (mounting holes)
                if point_in(pt, area.polygon) >= 0:
                    self.add(
                        "error",
                        "anchor-in-keepout",
                        f"{e.path}.at_mm",
                        f"anchor position lies inside keepout {area.name or '(unnamed)'}",
                        e.ref,
                    )

    def groups(self) -> None:
        macro_of: dict[str, list[str]] = {}
        for e in self.entries:
            if e.kind != "groups":
                continue
            members = {self.identity(str(t)) for t in as_list(e.entry.get("components"))}
            lead = e.entry.get("lead")
            if isinstance(lead, str) and self.identity(lead) not in members:
                self.add(
                    "error",
                    "lead-not-member",
                    f"{e.path}.lead",
                    f"lead {lead} is not a member of the group",
                    e.ref,
                )
            if e.entry.get("macro") is True:
                for m in members:
                    macro_of.setdefault(m, []).append(e.ref)
        for m, refs in sorted(macro_of.items()):
            if len(refs) > 1:
                self.add(
                    "error",
                    "macro-overlap",
                    "groups",
                    f"part {m} is in several rigid macros: {', '.join(refs)}",
                )

    def _classes_of(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for e in self.entries:
            if e.kind != "net_classes":
                continue
            for n in as_list(e.entry.get("nets")):
                for real in self.nets_matching(str(n)) or [str(n)]:
                    out.setdefault(real, []).append(e.ref)
        return {k: sorted(set(v)) for k, v in out.items()}

    def diff_pairs(self) -> None:
        classes = self._classes_of()
        used: dict[str, str] = {}
        for e in self.entries:
            if e.kind != "diff_pairs":
                continue
            p, n = str(e.entry.get("p")), str(e.entry.get("n"))
            if p == n:
                self.add("error", "diffpair-class-mismatch", e.path, "p and n are the same net", e.ref)
                continue
            for net in (p, n):
                if net in used:
                    self.add(
                        "error", "net-in-two-pairs", e.path, f"{net} is in {used[net]} and {e.ref}", e.ref
                    )
                used.setdefault(net, e.ref)
            if sorted(classes.get(p, [])) != sorted(classes.get(n, [])):
                self.add(
                    "error",
                    "diffpair-class-mismatch",
                    e.path,
                    f"{p} is in {classes.get(p) or 'no class'} but {n} in {classes.get(n) or 'no class'}",
                    e.ref,
                )
            if self.static is not None:
                ip, in_ = self.static.net_index.get(p), self.static.net_index.get(n)
                if ip is not None and in_ is not None:
                    cp, cn = self.static.nets[ip].net_class, self.static.nets[in_].net_class
                    if cp != cn:
                        self.add(
                            "warning",
                            "diffpair-kicad-class-mismatch",
                            e.path,
                            f"board net classes differ: {p} is {cp}, {n} is {cn}",
                            e.ref,
                        )

    def net_classes(self) -> None:
        kinds: dict[str, set[str]] = {}
        for e in self.entries:
            if e.kind != "net_classes" or "kind" not in e.entry:
                continue
            for n in as_list(e.entry.get("nets")):
                for real in self.nets_matching(str(n)) or [str(n)]:
                    kinds.setdefault(real, set()).add(f"{e.entry['kind']} ({e.ref})")
        for net, ks in sorted(kinds.items()):
            if len({k.split(" ")[0] for k in ks}) > 1:
                self.add(
                    "warning",
                    "net-in-two-classes",
                    "net_classes",
                    f"{net} has several kinds: {', '.join(sorted(ks))}",
                )

    def net_signals(self) -> None:
        """Records of ``net_signals``: every number has its basis, a datasheet or intent basis has its
        citation, a victim's band and tolerance rest on a datasheet, and a record does not contradict the
        class kind of its nets (a warning)."""
        kinds: dict[str, set[str]] = {}
        for c in self.entries:
            if c.kind == "net_classes" and isinstance(c.entry.get("kind"), str):
                for n in as_list(c.entry.get("nets")):
                    for real in self.nets_matching(str(n)) or [str(n)]:
                        kinds.setdefault(real, set()).add(str(c.entry["kind"]))
        for e in self.entries:
            if e.kind != "net_signals":
                continue
            basis, cite = as_map(e.entry.get("basis")), as_map(e.entry.get("cite"))
            for f in SIGNAL_FIELDS:
                given, b = f in e.entry, basis.get(f)
                if given and b is None:
                    self.add("error", "signal-basis-missing", f"{e.path}.basis", f"{f} has no basis", e.ref)
                if not given and (b is not None or f in cite):
                    self.add(
                        "error",
                        "signal-basis-orphan",
                        f"{e.path}.basis",
                        f"{f} has a basis but no value",
                        e.ref,
                    )
                if given and b in ("datasheet", "intent") and not str(cite.get(f, "")).strip():
                    self.add(
                        "error",
                        "signal-cite-missing",
                        f"{e.path}.cite",
                        f"{f} has basis {b} and needs a citation (datasheet page or intent entry id)",
                        e.ref,
                    )
                if given and f in SIGNAL_VICTIM_FIELDS and b is not None and b != "datasheet":
                    self.add(
                        "error",
                        "signal-victim-guess",
                        f"{e.path}.basis.{f}",
                        f"{f} of a victim comes from a datasheet only; leave it out when none gives it",
                        e.ref,
                    )
            role, edge = e.entry.get("role"), e.entry.get("edge_rise_ps")
            for pattern in as_list(e.entry.get("nets")):
                for net in self.nets_matching(str(pattern)) or [str(pattern)]:
                    ks = kinds.get(net, set())
                    fast_kind = sorted(ks & {"clock", "high_speed"})
                    quiet_kind = sorted(ks & {"analog", "sensitive"})
                    if role == "victim" and fast_kind:
                        self.add(
                            "warning",
                            "signal-class-conflict",
                            e.path,
                            f"{net} is a victim here but its net class says {fast_kind[0]}",
                            e.ref,
                        )
                    elif (
                        role == "aggressor"
                        and quiet_kind
                        and isinstance(edge, int)
                        and not isinstance(edge, bool)
                        and edge <= SIGNAL_MEDIUM_MAX_PS
                    ):
                        self.add(
                            "warning",
                            "signal-class-conflict",
                            e.path,
                            f"{net} is an aggressor with an edge of {edge} ps here but its net class "
                            f"says {quiet_kind[0]}",
                            e.ref,
                        )

    def routing_zones(self) -> None:
        """The zone fields of ``routing`` params hold values the router accepts, and a routing entry that
        turns zones on has analog / digital partitions to build them from."""
        has_partition = any(
            e.kind == "partitions"
            and e.entry.get("kind") in ("analog", "digital")
            and e.entry.get("status") == "approved"
            for e in self.entries
        )
        for e in self.entries:
            if e.kind != "routing":
                continue
            params = as_map(e.entry.get("params"))
            zp, errors = read_zone_params(params)
            for msg in errors:
                self.add("error", "zone-param", f"{e.path}.params", msg, e.ref)
            if zp.mode != "off" and not has_partition:
                self.add(
                    "warning",
                    "zone-no-partition",
                    f"{e.path}.params.zone_mode",
                    f"zone_mode is {zp.mode} but no approved analog or digital partition exists",
                    e.ref,
                )

    def routing_terms(self) -> None:
        """A ``terms`` switch of a routing entry names a rule the router builds a term of: the zone and
        reference-plane rows of the term table. A switch for any other rule changes nothing, which is said
        here rather than left silent."""
        for e in self.entries:
            if e.kind != "routing":
                continue
            for rid in sorted(str(k) for k in as_map(e.entry.get("terms"))):
                if rid in ROUTER_BUILT:
                    continue
                why = (
                    "the router builds no term of it yet"
                    if rid in TERM_RULE_IDS
                    else "the rule has no router term"
                )
                self.add(
                    "warning",
                    "routing-term-no-effect",
                    f"{e.path}.terms.{rid}",
                    f"terms.{rid} changes nothing: {why} (terms exist for {', '.join(sorted(ROUTER_BUILT))})",
                    e.ref,
                )

    def ground_domains(self) -> None:
        """A net belongs to one domain; a bridge part touches two of the entry's domains."""
        for e in self.entries:
            if e.kind != "ground_domains":
                continue
            owner: dict[str, str] = {}
            for di, d in enumerate(as_list(e.entry.get("domains"))):
                dm = as_map(d)
                for n in as_list(dm.get("nets")):
                    prev = owner.setdefault(str(n), str(dm.get("name")))
                    if prev != str(dm.get("name")):
                        self.add(
                            "error",
                            "net-in-two-domains",
                            f"{e.path}.domains[{di}]",
                            f"{n} is in domains {prev} and {dm.get('name')}",
                            e.ref,
                        )
            if self.static is None:
                continue
            bridge = as_map(e.entry.get("bridge"))
            for pi, tok in enumerate(as_list(bridge.get("parts"))):
                fp = self.footprint(str(tok))
                if fp is None:
                    continue  # unknown names are reported by the name checks
                touched = {owner[p.net] for p in fp.pads if p.net in owner}
                if len(touched) < 2:
                    self.add(
                        "warning",
                        "bridge-part-not-between-domains",
                        f"{e.path}.bridge.parts[{pi}]",
                        f"{fp.ref} has pads on {len(touched)} of the entry's domains, a tie needs two",
                        e.ref,
                    )

    def keepouts(self) -> None:
        copper: set[str] = set(self.static.stackup.copper_layers) if self.static is not None else set()
        areas = {a.name: a for a in self.static.rule_areas} if self.static is not None else {}
        for e in self.entries:
            if e.kind != "keepouts":
                continue
            d = e.entry
            forbid = [str(x) for x in as_list(d.get("forbid"))]
            if "courtyard_of" in d and {"pad", "footprint"} & set(forbid):
                self.add(
                    "error",
                    "keepout-forbid-self",
                    f"{e.path}.forbid",
                    "a part's courtyard holds its own pads and body: forbid track, via or zone only",
                    e.ref,
                )
            name = d.get("rule_area")
            if isinstance(name, str) and self.static is not None and name not in areas:
                self.add(
                    self.soft(e),
                    "unknown-rule-area",
                    f"{e.path}.rule_area",
                    f"the board has no rule area named {name!r}: the compiled rule would never fire",
                    e.ref,
                )
            elif isinstance(name, str) and name in areas:
                native = {"track": "tracks", "via": "vias", "zone": "copperpour", "pad": "pads"}
                same = [f for f in forbid if native.get(f, f + "s") in areas[name].forbids]
                if same and len(same) == len(forbid):
                    self.add(
                        "info",
                        "keepout-redundant",
                        e.path,
                        f"rule area {name!r} already forbids {', '.join(forbid)} natively in KiCad",
                        e.ref,
                    )
            if copper:
                for i, layer in enumerate(as_list(d.get("layers"))):
                    if str(layer).endswith(".Cu") and str(layer) not in copper:
                        self.add(
                            self.soft(e),
                            "unknown-layer",
                            f"{e.path}.layers[{i}]",
                            f"the board has no copper layer {layer}",
                            e.ref,
                        )

    def current_paths(self) -> None:
        if self.static is None:
            return
        for e in self.entries:
            if e.kind != "current_paths":
                continue
            ends: list[set[str]] = []
            for key in ("from", "to"):
                comp, _, pin = str(e.entry.get(key)).partition(".")
                nets = self.pin_nets(comp, pin)
                if nets is None:
                    break  # unknown name or pin: reported by the name checks
                real = {n for n in nets if n is not None}
                if not real:
                    self.add(
                        "warning",
                        "current-path-net-mismatch",
                        f"{e.path}.{key}",
                        f"{e.entry.get(key)} is on no net",
                        e.ref,
                    )
                    break
                ends.append(real)
            if len(ends) == 2 and not (ends[0] & ends[1]):
                self.add(
                    "error",
                    "current-path-net-mismatch",
                    e.path,
                    "endpoints are on different nets: "
                    f"{', '.join(sorted(ends[0]))} and {', '.join(sorted(ends[1]))}",
                    e.ref,
                )

    # ---- coordinate frame
    def _local(self, at: object) -> tuple[int, int] | None:
        if self.static is None or not isinstance(at, list):
            return None
        xy = cast("list[Any]", at)
        if len(xy) != 2:
            return None
        try:
            ox, oy = self.static.origin
            return mm_to_nm(xy[0]) - ox, mm_to_nm(xy[1]) - oy
        except (TypeError, ValueError, ArithmeticError):
            return None

    def frame(self) -> None:
        if self.static is None or self.ctx.placement is None:
            return
        outer = self.ctx.placement.outline.outer
        pts = outer.pts
        if len(pts) < 3:
            return
        x0, y0 = int(pts[:, 0].min()), int(pts[:, 1].min())
        x1, y1 = int(pts[:, 0].max()), int(pts[:, 1].max())
        ox, oy = self.static.origin

        def in_box(p: tuple[int, int], margin: int = 0) -> bool:
            return x0 - margin <= p[0] <= x1 + margin and y0 - margin <= p[1] <= y1 + margin

        for e in self.entries:
            if e.kind == "anchors" and "at_mm" in e.entry:
                pt = self._local(e.entry["at_mm"])
                if pt is None:
                    continue
                margin = mm_to_nm(float(e.entry.get("overhang_mm", 0) or 0))
                if not in_box(pt, margin):
                    hint = ""
                    raw = e.entry["at_mm"]
                    if (ox, oy) != (0, 0) and in_box((mm_to_nm(raw[0]), mm_to_nm(raw[1]))):
                        hint = "; it fits as board-local, but intent positions are KiCad board coordinates"
                    self.add(
                        "error",
                        "position-outside-board",
                        f"{e.path}.at_mm",
                        f"anchor {raw} is outside the board{hint}",
                        e.ref,
                    )
                elif point_in(pt, outer) < 0:
                    self.add(
                        "warning",
                        "position-off-outline",
                        f"{e.path}.at_mm",
                        f"anchor {e.entry['at_mm']} is inside the bounding box but off the outline",
                        e.ref,
                    )
            for key in ("region_mm", "polygon_mm"):
                if e.kind == "partitions" and key == "region_mm" and key in e.entry:
                    self._region(e, key, e.entry[key], in_box, (x0, y0, x1, y1))
        for i, z in enumerate(as_list(as_map(self.doc.get("board")).get("height_zones"))):
            zm = as_map(z)
            if "polygon_mm" in zm:
                fake = EntryRef(
                    f"board/{zm.get('id')}",
                    "board",
                    f"board.height_zones[{i}]",
                    as_map(self.doc.get("board")),
                )
                self._region(
                    fake,
                    "polygon_mm",
                    zm["polygon_mm"],
                    in_box,
                    (x0, y0, x1, y1),
                    path=f"board.height_zones[{i}].polygon_mm",
                )

    def _region(
        self,
        e: EntryRef,
        key: str,
        poly: object,
        in_box: Any,
        box: tuple[int, int, int, int],
        path: str | None = None,
    ) -> None:
        pts = [self._local(p) for p in as_list(poly)]
        good = [p for p in pts if p is not None]
        if not good:
            return
        if not any(in_box(p) for p in good):
            xs, ys = [p[0] for p in good], [p[1] for p in good]
            disjoint = max(xs) < box[0] or min(xs) > box[2] or max(ys) < box[1] or min(ys) > box[3]
            if disjoint:
                self.add(
                    "error",
                    "region-outside-board",
                    path or f"{e.path}.{key}",
                    "region lies entirely outside the board",
                    e.ref,
                )

    # ---- parameter overrides
    def params(self) -> None:
        implemented = {r.id: r for r in self.ctx.rules}
        known = set(implemented) | set(self.ctx.catalog_ids)
        have_rules = bool(known)

        def rule_known(rid: str, path: str, entry: str | None) -> bool:
            if have_rules and rid not in known:
                self.add("error", "unknown-rule", path, f"no rule {rid}", entry)
                return False
            return True

        def check_params(rid: str, params: Mapping[str, Any], path: str, entry: str | None) -> None:
            rule = implemented.get(rid)
            if rule is None:
                if have_rules and rid in known:
                    self.add(
                        "warning",
                        "rule-not-implemented",
                        path,
                        f"{rid} exists but is not implemented; its parameters are not checked",
                        entry,
                    )
                return
            for name in sorted(params):
                p = rule.params.get(name)
                if p is None:
                    self.add(
                        "error",
                        "unknown-param",
                        f"{path}.{name}",
                        f"{rid} has no parameter {name!r}; it has {', '.join(sorted(rule.params)) or 'none'}",
                        entry,
                    )
                    continue
                try:
                    check_value(rid, name, p, params[name])
                except ParamError as exc:
                    self.add("error", "bad-param-value", f"{path}.{name}", str(exc), entry)

        for rid in sorted(as_map(self.doc.get("rules"))):
            entry = f"rules/{rid}"
            if entry not in self.rejected and rule_known(rid, f"rules.{rid}", entry):
                check_params(
                    rid, as_map(as_map(self.doc["rules"])[rid].get("params")), f"rules.{rid}.params", entry
                )
        for e in self.entries:
            if e.kind == "proximity_rules":
                rid = str(e.entry.get("rule"))
                if rule_known(rid, f"{e.path}.rule", e.ref):
                    check_params(rid, as_map(e.entry.get("params")), f"{e.path}.params", e.ref)
        for rid in sorted(as_map(as_map(self.doc.get("priorities")).get("rules"))):
            rule_known(rid, f"priorities.rules.{rid}", None)

    # ---- per-instance limits
    def limits(self) -> None:
        """``limits`` entries: rule, parameter, value type and selector kind need no board; resolving the
        selector, stale bindings and conflicts need one."""
        implemented = {r.id: r for r in self.ctx.rules}
        known = set(implemented) | set(self.ctx.catalog_ids)
        for e in self.entries:
            if e.kind != "limits":
                continue
            rid, name = str(e.entry.get("rule")), str(e.entry.get("param"))
            if known and rid not in known:
                self.add("error", "unknown-rule", f"{e.path}.rule", f"no rule {rid}", e.ref)
                continue
            if name == "allow":
                self.allowance(e, rid)
                continue
            rule = implemented.get(rid)
            if rule is None:
                continue
            if name == "required" and not as_list(e.entry.get("citations")):
                detail = f"{e.ref} needs a citation for a required HARD case"
                self.add("error", "allowance-basis-missing", e.path, detail, e.ref)
            set_aside = (name, e.entry.get("value")) in (("exempt", True), ("policy", "allowed"))
            if rule.tier == "HARD" and set_aside:
                self.add(
                    "warning",
                    "hard-case-without-basis",
                    e.path,
                    f"{rid}: a HARD case is set aside without a basis; make it an allowance",
                    e.ref,
                )
            p = rule.params.get(name)
            if p is None:
                self.add(
                    "error",
                    "unknown-param",
                    f"{e.path}.param",
                    f"{rid} has no parameter {name!r}; it has {', '.join(sorted(rule.params)) or 'none'}",
                    e.ref,
                )
                continue
            kind = selector_kind(e.entry.get("on"))
            if not p.keys:
                self.add(
                    "error",
                    "override-bad-key",
                    f"{e.path}.param",
                    f"{rid}.{name} takes no per-instance value yet",
                    e.ref,
                )
            elif kind is not None and kind not in p.keys:
                self.add(
                    "error",
                    "override-bad-key",
                    f"{e.path}.on",
                    f"{rid}.{name} takes no {kind} selector (it takes: {', '.join(sorted(p.keys))})",
                    e.ref,
                )
            try:
                check_value(rid, name, p, e.entry.get("value"))
            except ParamError as exc:
                self.add("error", "bad-param-value", f"{e.path}.value", str(exc), e.ref)
        if self.static is None:
            return
        analysis = analyse_overrides(self.static, self.doc, self.ctx.rules, statuses=("approved", "proposed"))
        paths = {e.ref: e for e in self.entries if e.kind == "limits"}
        for prob in analysis.problems:
            ent = paths.get(prob.entry)
            if prob.code == "override-unresolved" and ent is not None:
                self.add(self.soft(ent), prob.code, ent.path + ".on", prob.detail, prob.entry)
            elif prob.code == "entry-stale" and ent is not None:
                self.add("warning", prob.code, ent.path + ".bound", prob.detail, prob.entry)
            elif prob.code == "override-conflict":
                self.add("warning", prob.code, prob.path or "limits", prob.detail, prob.entry)

    def allowance(self, e: EntryRef, rid: str) -> None:
        """A ``param: allow`` limit: the rule must be allowable and the basis supported."""
        bases = self.ctx.allowable.get(rid)
        al = as_map(e.entry.get("allowance"))
        basis = str(al.get("basis", ""))
        if not bases:
            self.add("error", "allowance-not-allowable", f"{e.path}.rule", f"{rid} takes no allowance", e.ref)
            return
        if basis and basis not in bases:
            self.add(
                "error",
                "allowance-not-allowable",
                f"{e.path}.allowance.basis",
                f"{rid} takes no {basis} basis (it takes: {', '.join(sorted(bases))})",
                e.ref,
            )
            return
        if missing := basis_missing(e.entry, basis):
            self.add("error", "allowance-basis-missing", e.path, f"{e.ref} needs {missing}", e.ref)
        scopes = self.ctx.allow_scopes.get(rid)
        kind = selector_kind(e.entry.get("on"))
        if scopes and kind is not None and kind not in scopes:
            detail = f"{rid} is allowed per {' or '.join(sorted(scopes))} only"
            self.add("error", "override-bad-key", f"{e.path}.on", detail, e.ref)
        if self.static is None:
            return
        sel = selector_keys(self.static, self.doc, e.entry.get("on"))
        if sel.error is not None:
            self.add(self.soft(e), "override-unresolved", f"{e.path}.on", sel.error, e.ref)
        if stale := stale_parts(e.entry, self.static):
            detail = f"bound part changed: {', '.join(stale)}"
            self.add("warning", "entry-stale", f"{e.path}.bound", detail, e.ref)

    # ---- attestations
    def attestations(self) -> None:
        for i, a in enumerate(as_list(self.doc.get("attestations"))):
            am = as_map(a)
            path = f"attestations[{i}]"
            by = str(am.get("by", ""))
            if _MACHINE_NAMES.match(by):
                self.add(
                    "error",
                    "attestation-by-ai",
                    f"{path}.by",
                    f"{by!r} looks like a tool or AI; only a person attests",
                )
            if self.ctx.manual_items is not None and am.get("item") not in self.ctx.manual_items:
                self.add(
                    "error",
                    "unknown-manual-item",
                    f"{path}.item",
                    f"{am.get('item')} is not a manual catalogue row",
                )
            state, why = attestation_state(am, self.doc, self.ctx)
            if state == "stale":
                self.add("warning", "attestation-stale", path, f"{am.get('item')}: {why}")

    # ---- approval state
    def approval_state(self) -> None:
        for e in self.entries:
            prov = as_map(e.entry.get("provenance"))
            if status_of(e.entry) == "approved" and provenance_by(e.entry) in (
                "ai",
                "auto",
                "skill",
                "policy",
            ):
                if not prov.get("approved_by"):
                    self.add(
                        "warning",
                        "approved-without-approver",
                        f"{e.path}.status",
                        f"{e.ref} is approved but records no approver",
                        e.ref,
                    )
        pstatus = priorities_status(self.doc)
        pprov = as_map(as_map(self.doc.get("priorities")).get("provenance"))
        if pstatus == "approved" and str(pprov.get("by", "")) in ("ai", "auto", "skill", "policy"):
            if not pprov.get("approved_by"):
                self.add(
                    "warning",
                    "approved-without-approver",
                    "priorities.status",
                    "priorities are approved but record no approver",
                    "priorities",
                )
        if pstatus == "proposed":
            self.add(
                "info",
                "priorities-proposed",
                "priorities",
                "priorities are proposed and not used until a person approves them; rule defaults apply",
                "priorities",
            )
        elif pstatus == "":
            self.add(
                "info", "priorities-missing", "priorities", "no priorities set; rule default priorities apply"
            )


def check(doc: Mapping[str, Any], ctx: CheckContext | None = None) -> list[Finding]:
    """All findings for ``doc``, errors first, in a fixed order. Schema errors stop the semantic checks."""
    ctx = ctx or CheckContext()
    schema = schema_findings(doc, ctx.schema)
    if schema:
        missing = [
            Finding("error", "reject-missing", e.path, f"{e.ref} is rejected without a reject record", e.ref)
            for e in iter_entries(doc)
            if status_of(e.entry) == "rejected" and not as_map(e.entry.get("reject"))
        ]
        return sort_findings(schema + missing)
    return _Checker(doc, ctx).run()


def has_errors(findings: Sequence[Finding]) -> bool:
    return any(f.severity == "error" for f in findings)


def counts(findings: Sequence[Finding]) -> dict[str, int]:
    out = {"error": 0, "warning": 0, "info": 0}
    for f in findings:
        out[f.severity] += 1
    return out


def entry_findings(findings: Sequence[Finding]) -> dict[str, list[Finding]]:
    out: dict[str, list[Finding]] = {}
    for f in findings:
        if f.entry is not None:
            out.setdefault(f.entry, []).append(f)
    return out


__all__ = [
    "CheckContext",
    "attestation_state",
    "check",
    "counts",
    "dumps_intent",
    "entry_findings",
    "has_errors",
    "load_schema",
    "loads_intent",
    "make_scope",
    "policy_schema_errors",
    "schema_findings",
    "scope_hash",
]
