"""The planner side of the MCP server: what a board needs, and proposals for board-specific intent.

A coding agent acting as the planner reads this (``planner_context``) and writes through ``propose``:

* ``parts``: part groups with their stored datasheets (or none), and the fetch policy (fetching is off);
* ``suggestions``: entries the proposers (label miner with the mixed-signal and front-end proposers) would add
  to this board's intent, minus what the intent already has;
* ``unknowns``: what the rules say they could not judge, and rules that did not run, with the reason;
* ``kinds``: the rule parameters that take per-instance values and the constraint primitives;
* ``document``: page text or matching lines of a stored document;
* ``verify``: citations of intent entries against the stored documents.

Everything written is ``status: proposed``. ``propose`` adds entries or replaces and withdraws the ones that
are still proposed, through ``merge_proposal`` and ``apply_agent_change`` (the guard every agent write uses),
so an approved entry cannot be changed and nothing can be marked approved. The only file written is the
intent file (atomically); never the board, the approval log or the document store.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import PlannerInputs
from copperlint.intent.approval import ApprovalError, apply_agent_change
from copperlint.intent.constraint_lint import CONSTRAINT_FIELDS
from copperlint.intent.entries import (
    LIST_KINDS,
    Finding,
    as_list,
    as_map,
    content_hash,
    entries_by_ref,
    entry_ref,
    entry_tokens,
    iter_entries,
    status_of,
    without_citation_checks,
)
from copperlint.intent.evidence import (
    CitationCheck,
    bind_parts,
    canonical,
    citations_of,
    is_constraint,
)
from copperlint.intent.lint import CheckContext, check, dumps_intent, loads_intent
from copperlint.intent.merge import merge_proposal
from copperlint.io.doc_fetch import FetchRefused, check_fetch
from copperlint.io.documents import DocStore, check_entry_citations

ID_PREFIX: Final = "P_"
CITED_SECTIONS: Final = frozenset({"limits", "constraints"})
PROTECTED_SUFFIXES: Final = (".kicad_pcb", ".kicad_pro", ".kicad_sch", ".kicad_dru", ".kicad_prl")
DOC_CHUNK: Final = 3500
"""Characters of one document page part in a ``document`` result (a longer page is split)."""
MAX_FIND: Final = 20
SNIPPET: Final = 300
EVIDENCE_SHOWN: Final = 200
MAX_READ_BYTES: Final = 20 * 1024 * 1024
NOW: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731  (tests replace it)


# --------------------------------------------------------------------------- shared helpers


def doc_store(data_dir: Path) -> DocStore:
    return DocStore(data_dir / "documents")


def intent_hash_of(doc: Mapping[str, Any]) -> str:
    return content_hash(doc)


def current_intent_hash(inputs: PlannerInputs) -> str:
    """The hash ``expected_intent_hash`` is compared with: the intent file as it is now (the document a new
    file would start from when there is none)."""
    try:
        return intent_hash_of(_base_doc(inputs)[1])
    except ServiceError:
        return intent_hash_of(inputs.intent_doc)


def _stamp() -> str:
    return NOW().strftime("%Y-%m-%dT%H:%M:%SZ")


def _clip(text: object, n: int) -> str:
    one = " ".join(str(text).split())
    return one if len(one) <= n else one[: n - 3] + "..."


def check_context(inputs: PlannerInputs) -> CheckContext:
    import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)
    from copperlint.rules.allowance import allowance_specs
    from copperlint.rules.registry import REGISTRY, load_catalog

    catalog = load_catalog()
    return CheckContext(
        static=inputs.static,
        rules=REGISTRY.rules(),
        catalog_ids=frozenset(e.id for e in catalog),
        manual_items=frozenset(e.id for e in catalog if e.tier == "MANUAL"),
        allowable={k: s.bases for k, s in allowance_specs(catalog).items()},
        allow_scopes={k: s.scopes for k, s in allowance_specs(catalog).items()},
        state_hash=inputs.state_hash or None,
        facts=inputs.facts,
    )


def _read_file(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_READ_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


# --------------------------------------------------------------------------- parts and fetch policy


def fetch_policy(config_value: str, inputs: PlannerInputs) -> dict[str, Any]:
    """``{"allowed": False, "reason": ...}``: fetching is off in this build; the reason names the first gate
    that is closed."""
    try:
        check_fetch(config_value, inputs.intent_doc, inputs.static, "")
    except FetchRefused as exc:
        return {"allowed": False, "code": exc.code, "reason": exc.message}
    return {"allowed": False, "code": "not_available", "reason": "fetching is not available"}


def refuse_fetch(config_value: str, inputs: PlannerInputs) -> ServiceError:
    pol = fetch_policy(config_value, inputs)
    return ServiceError("documents_not_allowed", str(pol["reason"]), details={"code": pol["code"]})


PART_REFS: Final = 12
PART_REFS_FULL: Final = 300


def part_rows(
    inputs: PlannerInputs, store: DocStore, *, all_parts: bool, refs: Sequence[str], full_refs: bool = False
) -> list[dict[str, Any]]:
    """Part groups; ``refs`` lists ``PART_REFS`` per group (all of them with ``full_refs``) and ``n_refs``
    counts them."""
    from copperlint.tools.documents_cli import missing_rows

    rows = missing_rows(inputs.static, store.records(), all_parts=all_parts)
    wanted = set(refs)
    out: list[dict[str, Any]] = []
    for r in rows:
        if wanted and not wanted & set(r["refs"]):
            continue
        out.append(
            {
                "part": r["part"],
                "mpn": r["mpn"],
                "datasheet": r["datasheet"],
                "refs": r["refs"][: PART_REFS_FULL if full_refs else PART_REFS],
                "n_refs": len(r["refs"]),
                "docs": r["docs"],
                "status": r["status"],
            }
        )
    return out


# --------------------------------------------------------------------------- unknowns


def unknown_rows(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What the lint could not judge (grouped) and the rules that did not run (with the reason), for the
    planner to decide which intent would help. The constraint primitives are left out: they idle unless the
    intent has some."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for u in as_map(body.get("summary")).get("unknowns", []):
        m = as_map(u)
        key = (str(m.get("kind", "")), _clip(m.get("detail", ""), EVIDENCE_SHOWN))
        g = groups.setdefault(
            key, {"type": "unknown", "kind": key[0], "detail": key[1], "refs": [], "count": 0}
        )
        g["count"] += 1
        for r in cast("list[Any]", m.get("refs", [])):
            if r not in g["refs"] and len(g["refs"]) < 10:
                g["refs"].append(r)
    out: list[dict[str, Any]] = [groups[k] for k in sorted(groups)]
    rules = as_map(as_map(body.get("ruleset")).get("rules"))
    for rid in sorted(rules):
        r = as_map(rules[rid])
        if r.get("status") in ("not_applicable", "skipped") and not rid.startswith("CON-"):
            out.append(
                {"type": "inactive_rule", "rule": rid, "reason": _clip(r.get("reason", r["status"]), 200)}
            )
    return out


# --------------------------------------------------------------------------- kinds


def kind_rows() -> list[dict[str, Any]]:
    import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)
    from copperlint.rules.registry import REGISTRY

    out: list[dict[str, Any]] = []
    for rule in sorted(REGISTRY.rules(), key=lambda r: r.id):
        if rule.id.startswith("CON-"):
            fields = sorted(CONSTRAINT_FIELDS.get(rule.id, ()))
            out.append({"rule": rule.id, "type": "primitive", "section": "constraints", "fields": fields})
            continue
        for name in sorted(rule.params):
            p = rule.params[name]
            if not p.keys:
                continue
            out.append(
                {
                    "rule": rule.id,
                    "type": "param",
                    "section": "limits",
                    "param": name,
                    "unit": p.unit,
                    "default": p.default,
                    "on": sorted(p.keys),
                    "stricter": p.stricter,
                }
            )
    return out


# --------------------------------------------------------------------------- documents


def document_units(text_pages: Sequence[str], lo: int, hi: int) -> list[dict[str, Any]]:
    """Page text of pages ``lo..hi`` (1-based) as units of at most ``DOC_CHUNK`` characters; joining the units
    of a page gives the page text."""
    units: list[dict[str, Any]] = []
    for n in range(max(lo, 1), min(hi, len(text_pages)) + 1):
        body = text_pages[n - 1]
        parts = [body[i : i + DOC_CHUNK] for i in range(0, len(body), DOC_CHUNK)] or [""]
        for i, part in enumerate(parts):
            u: dict[str, Any] = {"page": n, "text": part}
            if len(parts) > 1:
                u["part"] = i + 1
            units.append(u)
    return units


def find_rows(text_pages: Sequence[str], needle: str) -> list[dict[str, Any]]:
    """Lines containing ``needle`` (compared in canonical form: ligatures, dashes, spacing), at most
    ``MAX_FIND``, in page order."""
    want = canonical(needle)
    out: list[dict[str, Any]] = []
    for n, body in enumerate(text_pages, 1):
        for line in body.splitlines():
            if want and want in canonical(line):
                out.append({"page": n, "snippet": _clip(line, SNIPPET)})
                if len(out) >= MAX_FIND:
                    return out
    return out


def check_row(c: CitationCheck) -> dict[str, Any]:
    row: dict[str, Any] = {"doc": c.doc, "page": c.page, "status": c.status}
    if c.found_pages:
        row["found_pages"] = list(c.found_pages)
    for k, v in (("value", c.value_check), ("direction", c.direction_check), ("mpn", c.mpn_check)):
        if v != "n/a":
            row[k] = v
    return row


def verify_rows(inputs: PlannerInputs, store: DocStore, refs: Sequence[str]) -> list[dict[str, Any]]:
    doc = inputs.intent_doc
    wanted = set(refs)
    out: list[dict[str, Any]] = []
    for ref, e in entries_by_ref(doc).items():
        if wanted and ref not in wanted:
            continue
        if not citations_of(e.entry):
            continue
        checks = check_entry_citations(e.entry, store, inputs.static, doc)
        out.append(
            {
                "entry": ref,
                "status": status_of(e.entry),
                "ok": all(c.status == "found" for c in checks),
                "checks": [check_row(c) for c in checks],
            }
        )
    return sorted(out, key=lambda r: str(r["entry"]))


# --------------------------------------------------------------------------- suggestions


_MINED: dict[str, dict[str, Any]] = {}
_MINED_CAP = 4


def _sibling_inputs(board: Path | None) -> tuple[dict[str, Any], str]:
    """The files beside the board the proposers read (project, DRC rules, schematics, symbol caches), and a
    signature of them for the cache. Read only."""
    if board is None or not board.is_file():
        return {}, ""
    d = board.parent
    sch: dict[str, str] = {}
    legacy: dict[str, str] = {}
    sig: list[str] = []
    for pat, dest in (("*.kicad_sch", sch), ("*.sch", legacy), ("*.lib", legacy)):
        for p in sorted(d.glob(pat)):
            text = _read_file(p)
            if text is not None:
                dest[p.name] = text
                sig.append(f"{p.name}:{len(text)}")
    pro = _read_file(board.with_suffix(".kicad_pro"))
    dru = _read_file(board.with_suffix(".kicad_dru"))
    root = board.with_suffix(".kicad_sch").name
    kw = {
        "pro_text": pro,
        "dru_text": dru,
        "sch_texts": {**sch, **legacy},
        "root_sch": root if root in sch else None,
    }
    sig += [f"pro:{len(pro or '')}", f"dru:{len(dru or '')}"]
    return kw, "|".join(sig)


def mined_doc(inputs: PlannerInputs) -> dict[str, Any]:
    """The label miner's draft for this board with the mixed-signal, front-end and layout pattern proposers
    on (every entry ``status: proposed``). Deterministic; cached per board text, neighbouring files and the
    intent sections the pattern detector reads."""
    from copperlint.tools.label_miner import mine_board

    kw, sig = _sibling_inputs(inputs.board_path)
    read = [inputs.intent_doc.get(k) for k in ("components", "anchors", "layout_patterns", "proximity_rules")]
    text = "\0".join((inputs.board_text, sig, repr(read)))
    key = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    hit = _MINED.get(key)
    if hit is not None:
        return hit
    name = inputs.board_path.stem if inputs.board_path is not None else "board"
    doc = mine_board(name, inputs.board_text, mixed=True, patterns=True, intent=inputs.intent_doc, **kw).doc
    doc = _without_parked_positions(doc, inputs)
    while len(_MINED) >= _MINED_CAP:
        _MINED.pop(next(iter(_MINED)))
    _MINED[key] = doc
    return doc


def _without_parked_positions(doc: Mapping[str, Any], inputs: PlannerInputs) -> dict[str, Any]:
    """The miner's draft with no anchor taken from where a part is parked on a fresh board."""
    from copperlint.intent.fresh_board import fix_fresh_anchors
    from copperlint.io.kicad_file.reader import parse_board

    read = parse_board(inputs.board_text)
    return fix_fresh_anchors(doc, read.static, read.placement, inputs.outline_box)


def outline_rows(inputs: PlannerInputs, sections: Sequence[str], refs: Sequence[str]) -> list[dict[str, Any]]:
    """The outline size advice for a fresh board, listed with the anchors. Not an intent entry: it cannot be
    accepted."""
    from copperlint.intent.fresh_board import outline_advice
    from copperlint.io.kicad_file.reader import parse_board

    ref = "advice/outline"
    if (sections and "anchors" not in sections) or (refs and ref not in refs):
        return []
    read = parse_board(inputs.board_text)
    text = outline_advice(read.static, read.placement, inputs.outline_box)
    if text is None:
        return []
    return [{"ref": ref, "section": "outline", "change": "advice", "evidence": text}]


def _entry_summary(kind: str, e: Mapping[str, Any]) -> str:
    ev = as_map(e.get("provenance")).get("evidence")
    if isinstance(ev, str) and ev.strip():
        return _clip(ev, EVIDENCE_SHOWN)
    keys = [k for k in ("part", "rule", "param", "value", "net", "kind", "a", "b") if k in e]
    return _clip(", ".join(f"{k}={e[k]}" for k in keys), EVIDENCE_SHOWN) or kind


def suggestion_rows(
    inputs: PlannerInputs, sections: Sequence[str], refs: Sequence[str], *, full: bool
) -> list[dict[str, Any]]:
    """Entries the proposers would add (``new``) or replace while still proposed (``update``) in the current
    intent. With ``refs`` only those, each with its entry."""
    mined = mined_doc(inputs)
    res = merge_proposal(inputs.intent_doc, mined, static=inputs.static)
    have = entries_by_ref(res.doc)
    wanted, kinds = set(refs), set(sections)
    out: list[dict[str, Any]] = []
    for change, rows in (("new", res.added), ("update", res.updated)):
        for ref in rows:
            e = have.get(ref)
            if e is None or (kinds and e.kind not in kinds) or (wanted and ref not in wanted):
                continue
            row: dict[str, Any] = {
                "ref": ref,
                "section": e.kind,
                "change": change,
                "evidence": _entry_summary(e.kind, e.entry),
            }
            if full:
                row["entry"] = copy.deepcopy(dict(e.entry))
            out.append(row)
    return sorted(out, key=lambda r: (r["section"], r["ref"])) + outline_rows(inputs, sections, refs)


def _accept_proposal(
    inputs: PlannerInputs, ref: str
) -> tuple[str, dict[str, Any], dict[str, dict[str, str]]] | None:
    """``(section, entry, alias definitions it needs)`` of the suggestion ``ref``, or ``None``."""
    mined = mined_doc(inputs)
    table = as_map(mined.get("components"))
    for pe in iter_entries(mined):
        if pe.ref == ref and pe.kind in LIST_KINDS:
            names = {comp for _, comp, _ in entry_tokens(pe.kind, pe.entry)}
            aliases = {n: dict(as_map(table[n])) for n in sorted(names) if n in table}
            return pe.kind, copy.deepcopy(dict(pe.entry)), cast("dict[str, dict[str, str]]", aliases)
    return None


# --------------------------------------------------------------------------- propose


@dataclass
class ProposeResult:
    before: str
    after: str
    results: list[dict[str, Any]]
    path: Path
    written: bool
    new_doc: dict[str, Any] = field(default_factory=lambda: {})


def _atomic_write(path: Path, text: str, board: Path | None) -> None:
    if path.suffix.lower() in PROTECTED_SUFFIXES or path.name.endswith(PROTECTED_SUFFIXES):
        raise ServiceError("unsafe_path", f"refusing to write {path.name}: not an intent file")
    if board is not None and path.resolve() == board.resolve():
        raise ServiceError("unsafe_path", "refusing to write the board file")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _base_doc(inputs: PlannerInputs) -> tuple[Path, dict[str, Any]]:
    path = inputs.intent_path
    if path is None:
        raise ServiceError("no_intent", "this session has no project folder to keep an intent file in")
    if path.is_file():
        try:
            return path, loads_intent(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise ServiceError("bad_path", f"cannot read the intent file {path.name}: {exc}") from exc
    name = inputs.board_path.stem if inputs.board_path is not None else "board"
    return path, {"schema": "copperlint/intent@0", "project": {"name": name}}


def _new_id(section: str, entry: Mapping[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k not in ("id", "provenance", "status", "note", "bound")}
    return ID_PREFIX + hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:8]


UNRESOLVED: Final = frozenset({"override-unresolved", "ambiguous-ref", "override-bad-key"})


_NAMES_ENTRY: Final = frozenset({"chain_path", "pattern_order_from", "rail_tie"})
"""Intent-lint codes of a layout pattern that names another entry."""


def _blocks(f: Finding) -> bool:
    """A finding that stops an agent's entry from being written: an error, or a name, pin, net or rule it
    cannot resolve (a warning for a person editing a file, but a proposal naming nothing is no proposal)."""
    return f.severity == "error" or f.code.startswith("unknown-") or f.code in UNRESOLVED


def _without(doc: Mapping[str, Any], kind: str, ref: str) -> dict[str, Any]:
    """``doc`` without the list entry ``ref`` (an emptied section is dropped)."""
    out = copy.deepcopy(dict(doc))
    kept = [x for x in cast("list[Any]", out.get(kind, [])) if entry_ref(kind, as_map(x)) != ref]
    if kept:
        out[kind] = kept
    else:
        out.pop(kind, None)
    return out


def _in_place(
    doc: dict[str, Any], base: Mapping[str, Any], restored: Sequence[tuple[str, str, Mapping[str, Any]]]
) -> dict[str, Any]:
    """``doc`` with every ``(section, ref, entry)`` of ``restored`` back at its index in ``base``."""

    def index(item: tuple[str, str, Mapping[str, Any]]) -> int:
        section, ref, _ = item
        return [entry_ref(section, as_map(x)) for x in as_list(base.get(section))].index(ref)

    for item in sorted(restored, key=lambda item: (item[0], index(item))):
        section, ref, entry = item
        kept = [x for x in as_list(doc.get(section)) if entry_ref(section, as_map(x)) != ref]
        kept.insert(index(item), dict(entry))
        doc[section] = kept
    return doc


def _same_as(text: str, ref: str) -> str:
    """The ref a duplicate message names: ``"<ref> (same as <other>)"`` gives ``<other>``, else ``ref``."""
    marker = "(same as "
    return text.split(marker, 1)[1].rstrip(")") if marker in text else ref


def _same_content(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    def norm(e: Mapping[str, Any]) -> dict[str, Any]:
        d = copy.deepcopy(dict(e))
        prov = dict(as_map(d.get("provenance")))
        prov.pop("at", None)
        d["provenance"] = prov
        return d

    return norm(old) == norm(new)


def _approved_attempt(entry: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    st = entry.get("status")
    if st is not None and st != "proposed":
        out.append(f"status {st!r}: an agent proposes (status: proposed); a person approves")
    prov = as_map(entry.get("provenance"))
    if "approved_by" in prov or "approved_at" in prov:
        out.append("provenance.approved_by / approved_at are written only by the approve command")
    if "reject" in entry or dict(entry) != without_citation_checks(entry):
        out.append("a rejection and a citation check are written only by a person")
    return out


def _binding_rows(entry: Mapping[str, Any], inputs: PlannerInputs, doc: Mapping[str, Any]) -> list[str]:
    """Component ids a ``limits`` / ``constraints`` entry names (a net selector binds nothing)."""
    from copperlint.io.documents import entry_part_rows

    on = as_map(entry.get("on"))
    if "net" in on or "net" in entry:
        return []
    rows = entry_part_rows(entry, inputs.static, doc)
    return [inputs.static.footprints[r].key for r in rows]


def _prepare(
    section: str,
    entry: Mapping[str, Any],
    inputs: PlannerInputs,
    doc: Mapping[str, Any],
    store: DocStore,
    source: str,
) -> tuple[dict[str, Any], list[CitationCheck], list[str]]:
    """The entry as it will be written (provenance, status, id, binding set by copperlint) with its citation
    checks and the reasons it is refused (empty when it may be written)."""
    reasons: list[str] = []
    e = copy.deepcopy(dict(entry))
    prov_in = as_map(e.get("provenance"))
    evidence = prov_in.get("evidence")
    e["status"] = "proposed"
    e["provenance"] = {"by": "ai", "source": source, "at": _stamp()}
    if isinstance(evidence, str) and evidence.strip():
        e["provenance"]["evidence"] = evidence
    e.pop("bound", None)
    if not isinstance(e.get("id"), str) or not e["id"]:
        e["id"] = _new_id(section, e)
    cits = citations_of(e)
    checks: list[CitationCheck] = []
    if section in CITED_SECTIONS and not cits:
        reasons.append(
            "citation_missing: limits and constraints need a citation {doc, page, quote} "
            "(or {ref_text, quote} when there is no document file)"
        )
    if cits:
        checks = check_entry_citations(e, store, inputs.static, doc)
        for i, c in enumerate(checks):
            if c.status == "doc_missing":
                reasons.append(f"citations[{i}]: unknown_document: {c.doc} is not in the document store")
            elif c.status in ("not_found", "found_other_page", "too_short", "unreadable"):
                where = (
                    f" (the quote is on page {', '.join(map(str, c.found_pages))})" if c.found_pages else ""
                )
                reasons.append(f"citations[{i}]: {c.status}{where}")
    if section in CITED_SECTIONS and (is_constraint(e) or section == "limits"):
        ids = _binding_rows(e, inputs, doc)
        if ids:
            e["bound"] = bind_parts(inputs.static, ids)
    return e, checks, reasons


def propose(
    inputs: PlannerInputs,
    store: DocStore,
    *,
    entries: Sequence[tuple[str, Mapping[str, Any]]],
    accept: Sequence[str],
    withdraw: Sequence[str],
    expected_hash: str | None,
    dry_run: bool,
    source: str = "planner (mcp)",
) -> ProposeResult:
    """Add proposed entries, accept suggestions, withdraw proposed entries. See the module doc.

    Raises ``ServiceError``: ``stale_intent`` (``expected_hash`` is not the file's hash), ``no_intent``,
    ``intent_refused`` (the call touches an approved entry, or claims approval); nothing is written then.
    Entries that fail on their own (no or wrong citation, schema, lint error) come back ``refused`` and the
    others are still written.
    """
    path, base = _base_doc(inputs)
    before = intent_hash_of(base)
    if expected_hash is not None and expected_hash != before:
        raise ServiceError(
            "stale_intent",
            "the intent file changed since you read it",
            details={"intent_hash": before},
            hint="read it again (get_planner_context kind=verify or suggestions) and resend",
        )
    ctx = check_context(inputs)
    doc: dict[str, Any] = copy.deepcopy(base)
    results: list[dict[str, Any]] = []
    approved_hits: list[str] = []
    # Layout patterns may name each other (an array and its chain), so a name of another entry of this call
    # is judged once all of them are in.
    patterns = "layout_patterns"
    call_ids = {str(as_map(raw).get("id")) for section, raw in entries if section == patterns}
    call_ids |= {ref.partition("/")[2] for ref in accept if ref.startswith(f"{patterns}/")}
    # Entries of this call that name a pattern, by ref: (section, the entry it replaced, its result rows)
    naming: dict[str, tuple[str, Mapping[str, Any] | None, list[dict[str, Any]]]] = {}

    def add_one(section: str, entry: dict[str, Any], aliases: Mapping[str, Any], row: dict[str, Any]) -> None:
        nonlocal doc
        ref = entry_ref(section, entry)
        row["ref"] = ref
        old = entries_by_ref(doc).get(ref)
        if old is not None and status_of(old.entry) == "approved":
            approved_hits.append(f"{ref}: approved; propose a new entry under a new id")
            row.update(state="refused", reasons=["an approved entry has this id"])
            return
        # a rejected entry stays, so the merge refuses with the rejection
        mine = old is not None and status_of(old.entry) == "proposed"
        trial = _without(doc, old.kind, ref) if old is not None and mine else doc
        proposal: dict[str, Any] = {"schema": doc.get("schema", "copperlint/intent@0"), section: [entry]}
        if aliases:
            proposal["components"] = dict(aliases)
        try:
            res = merge_proposal(trial, proposal, static=inputs.static)
        except ApprovalError as exc:
            approved_hits.extend(exc.reasons)
            row.update(state="refused", reasons=exc.reasons[:3])
            return
        if res.refused:
            row.update(state="refused", reasons=[m for _, m in res.refused][:3])
            return
        if res.duplicates:
            same = _same_as(res.duplicates[0], ref)
            row.update(state="duplicate", same_as=same)
            if old is None:
                held = entries_by_ref(doc).get(same)
                row["reasons"] = [
                    f"{same} ({status_of(held.entry) if held else '?'}) already covers this instance; "
                    "withdraw it if it is proposed, or ask a person"
                ]
            return
        if old is not None and _same_content(old.entry, entry):
            row["state"] = "unchanged"
            return
        findings = check(res.doc, ctx)
        bad = [f for f in findings if f.code == "schema" or (f.entry == ref and _blocks(f))]
        named = {str(entry.get("array")), *(str(v) for v in as_map(entry.get("order_from")).values())}
        later = section == patterns and named & call_ids and all(f.code in _NAMES_ENTRY for f in bad)
        if bad and not later:
            row.update(
                state="refused",
                reasons=[_clip(f"{f.code}: {f.path}: {f.message}", 240) for f in bad[:3]],
            )
            return
        doc = res.doc
        if section == patterns and ("array" in entry or "order_from" in entry):
            _, first, rows = naming.get(ref, (section, old.entry if old else None, []))
            naming[ref] = (section, first, [*rows, row])
        row["state"] = "proposed"
        if old is not None:
            row["replaced"] = True
        notes = [f for f in findings if f.entry == ref and not _blocks(f)]
        if notes:
            row["findings"] = [
                {"severity": f.severity, "code": f.code, "message": _clip(f.message, 160)} for f in notes[:3]
            ]

    for ref in withdraw:
        row: dict[str, Any] = {"op": "withdraw", "ref": ref}
        results.append(row)
        have = entries_by_ref(doc).get(ref)
        if have is None:
            row.update(state="refused", reasons=["no such entry"])
        elif status_of(have.entry) in ("approved", "rejected"):
            st = status_of(have.entry)
            approved_hits.append(f"{ref}: {st}; an agent cannot withdraw it")
            row.update(state="refused", reasons=[f"{st} entries are never changed by an agent"])
        elif have.kind not in LIST_KINDS:
            row.update(state="refused", reasons=["only entries of list sections can be withdrawn"])
        else:
            doc = _without(doc, have.kind, ref)
            row["state"] = "withdrawn"

    for section, raw in entries:
        erow: dict[str, Any] = {"op": "propose", "ref": entry_ref(section, as_map(raw))}
        results.append(erow)
        claims = _approved_attempt(raw)
        if claims:
            approved_hits.extend(f"{erow['ref']}: {c}" for c in claims)
            erow.update(state="refused", reasons=claims)
            continue
        entry, checks, reasons = _prepare(section, raw, inputs, doc, store, source)
        erow["ref"] = entry_ref(section, entry)
        if checks:
            erow["checks"] = [check_row(c) for c in checks]
        if reasons:
            erow.update(state="refused", reasons=reasons)
            continue
        add_one(section, entry, {}, erow)

    for ref in accept:
        arow: dict[str, Any] = {"op": "accept", "ref": ref}
        results.append(arow)
        found = _accept_proposal(inputs, ref)
        if found is None:
            arow.update(state="refused", reasons=["not a current suggestion (see kind=suggestions)"])
            continue
        section, entry, aliases = found
        add_one(section, entry, aliases, arow)

    restored: list[tuple[str, str, Mapping[str, Any]]] = []
    while naming:
        findings = check(doc, ctx)
        failed = {
            ref: bad for ref in naming if (bad := [f for f in findings if f.entry == ref and _blocks(f)])
        }
        if not failed:
            break
        for ref, bad in failed.items():
            section, old_entry, rows = naming.pop(ref)
            doc = _without(doc, section, ref)
            if old_entry is not None:
                doc[section] = [*as_list(doc.get(section)), dict(old_entry)]
                restored.append((section, ref, old_entry))
            for row in rows:
                row.pop("replaced", None)
                row.pop("findings", None)
                row.update(
                    state="refused", reasons=[_clip(f"{f.code}: {f.path}: {f.message}", 240) for f in bad[:3]]
                )
    doc = _in_place(doc, base, restored)
    if not any(r.get("state") in ("proposed", "withdrawn") for r in results):
        doc = copy.deepcopy(base)

    if approved_hits:
        raise ServiceError(
            "intent_refused",
            "an agent cannot change or approve approved entries; nothing was written",
            details={"reasons": sorted(set(approved_hits))[:10]},
            hint="propose a new entry under a new id; a person approves with `copperlint intent approve`",
        )
    try:
        doc = apply_agent_change(base, doc)
    except ApprovalError as exc:
        raise ServiceError(
            "intent_refused", "the change is not allowed for an agent", details={"reasons": exc.reasons[:10]}
        ) from exc
    after = intent_hash_of(doc)
    changed = after != before
    written = False
    if changed and not dry_run:
        _atomic_write(path, dumps_intent(doc), inputs.board_path)
        written = True
    return ProposeResult(before, after, results, path, written, doc)
