"""What the copperlint window does with the intent file and the document store, so a person needs no command
line: review the plan and approve entries, pick a fab profile, bring in a plan made elsewhere, add datasheets.

Every write here is a person's action taken in the window (the HTTP routes that call these accept only the
window's cookie login, never an agent's bearer token). They write the same files, with the same checks, as
``copperlint intent approve | propose-merge`` and ``copperlint documents add``: the intent file and its
approval log, and the document store. Never the board.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
import secrets
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any, Final

import yaml

from copperlint.core.model import Placement
from copperlint.daemon import planner
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.facts_ui import write_logged
from copperlint.daemon.service import PlannerInputs
from copperlint.intent import found
from copperlint.intent.approval import (
    Approval,
    ApprovalError,
    UndoRefused,
    check_log,
    is_human,
    parse_log,
    undo_entries,
)
from copperlint.intent.entries import (
    LIST_KINDS,
    approved_entry_hash,
    as_list,
    as_map,
    entries_by_ref,
    priorities_status,
    provenance_by,
    status_of,
)
from copperlint.intent.evidence import bind_parts, citations_of
from copperlint.intent.lint import (
    check,
    counts,
    dumps_intent,
    entry_findings,
    loads_intent,
    make_scope,
)
from copperlint.io.documents import MAX_BYTES, DocStore, DocumentError
from copperlint.rules.params import ParamError, selector_from_key

SUMMARY_KEYS: Final = (
    "part",
    "parts",
    "components",
    "members",
    "rule",
    "param",
    "value",
    "net",
    "nets",
    "kind",
    "a",
    "b",
)
SUMMARY_MAX = 160
NOT_EDITABLE: Final = ("id", "provenance", "status", "reject", "bound", "citations")
MAX_ENTRIES_SHOWN = 500


def _clip(text: str, n: int = SUMMARY_MAX) -> str:
    one = " ".join(text.split())
    return one if len(one) <= n else one[: n - 3] + "..."


def _summary(kind: str, entry: Mapping[str, Any]) -> str:
    ev = as_map(entry.get("provenance")).get("evidence")
    if isinstance(ev, str) and ev.strip():
        return _clip(ev)
    parts = [f"{k}: {entry[k]}" for k in SUMMARY_KEYS if k in entry]
    return _clip("; ".join(parts)) or kind


def _read(path: Path) -> dict[str, Any]:
    try:
        return loads_intent(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ServiceError("bad_path", f"cannot read the intent file {path.name}: {exc}") from exc


def _path(inputs: PlannerInputs) -> Path:
    if inputs.intent_path is None:
        raise ServiceError("no_intent", "this session has no project folder to keep an intent file in")
    return inputs.intent_path


def _person(by: object) -> str:
    if not isinstance(by, str) or not by.strip() or len(by) > 200:
        raise ServiceError("invalid_arguments", "enter your name: it is recorded with what you approve")
    name = by.strip()
    if not is_human(name):
        raise ServiceError("invalid_arguments", f"{name!r} is not accepted: only a person's name approves")
    return name


def fab_profiles() -> list[dict[str, str]]:
    """The fab profiles shipped with copperlint: file stem (what ``project.fab_profile`` names) and text."""
    from copperlint.pipeline import FAB_DIR

    out: list[dict[str, str]] = []
    for f in sorted(FAB_DIR.glob("*.yaml")):
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        d = as_map(doc)
        out.append(
            {"id": f.stem, "name": str(d.get("name", f.stem)), "description": str(d.get("description", ""))}
        )
    return out


def review(inputs: PlannerInputs, store: DocStore) -> dict[str, Any]:
    """The plan as a person reviews it: every entry with its status, author, findings and cited pages, the
    findings of the file as a whole, and the fab profile it names."""
    path = inputs.intent_path
    exists = path is not None and path.is_file()
    doc = _read(path) if exists and path is not None else dict(inputs.intent_doc)
    findings = check(doc, planner.check_context(inputs))
    if exists and path is not None:
        log = path.with_suffix(".approvals.jsonl")
        if log.is_file():
            try:
                findings = [*findings, *check_log(doc, parse_log(log.read_text(encoding="utf-8")))]
            except (OSError, UnicodeDecodeError):
                pass
    by_entry = entry_findings(findings)
    in_store = {r.doc for r in store.records()}
    rows: list[dict[str, Any]] = []
    for ref, e in entries_by_ref(doc).items():
        fs = by_entry.get(ref, [])
        cites = [
            {
                "doc": c.get("doc"),
                "page": c.get("page"),
                "mpn": c.get("mpn"),
                "quote": _clip(str(c.get("quote") or c.get("ref_text") or ""), 300),
                "checked_by": str(c.get("checked_by", "")),
                "in_store": bool(c.get("doc") and c.get("doc") in in_store),
            }
            for c in citations_of(e.entry)
        ]
        rows.append(
            {
                "ref": ref,
                "kind": e.kind,
                "status": status_of(e.entry) or "unknown",
                "by": provenance_by(e.entry),
                "approved_by": str(as_map(e.entry.get("provenance")).get("approved_by", "")),
                "summary": _summary(e.kind, e.entry),
                "note": str(e.entry.get("note", "")),
                "text": yaml.safe_dump(dict(e.entry), sort_keys=False, allow_unicode=True, width=100),
                "findings": [f.as_dict() for f in fs],
                "blocked": any(f.severity == "error" for f in fs),
                "citations": cites,
                "checkable_citations": bool(e.entry.get("citations")),
                "reject": dict(as_map(e.entry.get("reject"))),
                "fields": {k: v for k, v in e.entry.items() if k not in NOT_EDITABLE},
                "editable": e.kind in LIST_KINDS and e.kind != "fact_overrides",
            }
        )
    rows.sort(key=lambda r: (r["status"] != "proposed", r["kind"], r["ref"]))
    pri = priorities_status(doc)
    if pri:
        fs = by_entry.get("priorities", [])
        rows.insert(
            0 if pri == "proposed" else len(rows),
            {
                "ref": "priorities",
                "kind": "priorities",
                "status": pri,
                "by": provenance_by(as_map(doc.get("priorities"))),
                "approved_by": str(
                    as_map(as_map(doc.get("priorities")).get("provenance")).get("approved_by", "")
                ),
                "summary": "Rule priorities for this board",
                "note": "",
                "text": yaml.safe_dump(
                    dict(as_map(doc.get("priorities"))), sort_keys=False, allow_unicode=True
                ),
                "findings": [f.as_dict() for f in fs],
                "blocked": any(f.severity == "error" for f in fs),
                "citations": [],
            },
        )
    project = as_map(doc.get("project"))
    fab = project.get("fab_profile")
    return {
        "intent": str(path) if path is not None else None,
        "exists": exists,
        "counts": counts(findings),
        "file_findings": [f.as_dict() for f in findings if f.entry is None],
        "proposed": sum(1 for r in rows if r["status"] == "proposed"),
        "approvable": sum(1 for r in rows if r["status"] == "proposed" and not r["blocked"]),
        "entries": rows[:MAX_ENTRIES_SHOWN],
        "truncated": len(rows) > MAX_ENTRIES_SHOWN,
        "fab_profile": str(fab) if isinstance(fab, str) else None,
        "fab_profiles": fab_profiles(),
    }


def approve(inputs: PlannerInputs, refs: Sequence[str], all_proposed: bool, by: object) -> dict[str, Any]:
    """Approve ``refs`` (or every proposed entry without errors) as the person ``by``; appends the approval
    log and rewrites the intent file, exactly as ``copperlint intent approve``."""
    from copperlint.tools.intent_cli import CliError, approve_file

    name = _person(by)
    if not refs and not all_proposed:
        raise ServiceError("invalid_arguments", "choose the entries to approve")
    path = _path(inputs)
    if not path.is_file():
        raise ServiceError("no_intent", "there is no intent file yet: nothing to approve")
    try:
        done = approve_file(
            path,
            planner.check_context(inputs),
            refs=list(refs),
            by=name,
            all_proposed=all_proposed,
            board=inputs.board_path,
        )
    except CliError as exc:
        raise ServiceError("intent_refused", str(exc)) from exc
    except OSError as exc:
        raise ServiceError("internal", f"cannot write the intent file: {exc}") from exc
    return {"approved": [a.ref for a in done], "by": name, "path": str(path)}


def set_fab_profile(inputs: PlannerInputs, profile: object) -> dict[str, Any]:
    """Set (or with ``None`` remove) ``project.fab_profile`` in the intent file; creates the file when the
    board has none yet. Only a profile that copperlint ships is accepted."""
    if profile is not None and (
        not isinstance(profile, str) or profile not in {p["id"] for p in fab_profiles()}
    ):
        raise ServiceError("invalid_arguments", "choose one of the listed fab profiles")
    path = _path(inputs)
    if path.is_file():
        doc = _read(path)
    else:
        name = inputs.board_path.stem if inputs.board_path is not None else "board"
        doc = {"schema": "copperlint/intent@0", "project": {"name": name}}
    project = dict(as_map(doc.get("project")))
    if profile is None:
        project.pop("fab_profile", None)
    else:
        project["fab_profile"] = profile
    doc["project"] = project
    try:
        planner._atomic_write(path, dumps_intent(doc), inputs.board_path)  # pyright: ignore[reportPrivateUsage]
    except OSError as exc:
        raise ServiceError("internal", f"cannot write the intent file: {exc}") from exc
    return {"fab_profile": profile, "path": str(path)}


def set_found_placement(inputs: PlannerInputs, mode: object) -> dict[str, Any]:
    """Set ``project.found_placement`` in the intent file (creates the file when the board has none yet):
    ``ignore`` makes the whole pipeline treat the positions found on the board as carrying no intent, ``keep``
    removes the field (the default), so the file is as it was before the switch. Moves nothing. A person's
    action in the window: the ``project`` section is not writable by an agent."""
    if mode not in found.VALUES:
        raise ServiceError("invalid_arguments", "mode must be 'keep' or 'ignore'")
    path = _path(inputs)
    if path.is_file():
        doc = _read(path)
    elif mode == "keep":
        return {"found_placement": "keep", "path": str(path), "changed": False}
    else:
        name = inputs.board_path.stem if inputs.board_path is not None else "board"
        doc = {"schema": "copperlint/intent@0", "project": {"name": name}}
    project = dict(as_map(doc.get("project")))
    before = found.found_placement(doc)
    if mode == "ignore":
        project[found.KEY] = "ignore"
    else:
        project.pop(found.KEY, None)
    doc["project"] = project
    if before == mode and path.is_file():
        return {"found_placement": mode, "path": str(path), "changed": False}
    try:
        planner._atomic_write(path, dumps_intent(doc), inputs.board_path)  # pyright: ignore[reportPrivateUsage]
    except OSError as exc:
        raise ServiceError("internal", f"cannot write the intent file: {exc}") from exc
    return {"found_placement": mode, "path": str(path), "changed": True}


MAX_PLAN_CHARS = 512 * 1024


def merge_plan(inputs: PlannerInputs, text: object, write: bool) -> dict[str, Any]:
    """Bring in a plan made elsewhere (a ``copperlint/intent@0`` file) as proposed entries, as
    ``copperlint intent propose-merge``. Without ``write`` it only reports what would change."""
    from copperlint.tools.intent_cli import CliError, merge_file

    if not isinstance(text, str) or not text.strip():
        raise ServiceError("invalid_arguments", "the plan file is empty")
    if len(text) > MAX_PLAN_CHARS:
        raise ServiceError("invalid_arguments", "the plan file is larger than 512 KB")
    try:
        draft = loads_intent(text)
    except ValueError as exc:
        raise ServiceError("invalid_arguments", f"the plan is not a YAML intent file: {exc}") from exc
    path = _path(inputs)
    try:
        out = merge_file(path, draft, planner.check_context(inputs), write=write, board=inputs.board_path)
    except CliError as exc:
        raise ServiceError("intent_refused", str(exc)) from exc
    except OSError as exc:
        raise ServiceError("internal", f"cannot write the intent file: {exc}") from exc
    res = out.result
    c = counts(out.findings)
    return {
        "written": out.written,
        "valid": out.valid,
        "changed": res.changed,
        "path": str(path),
        "added": list(res.added),
        "updated": list(res.updated),
        "duplicates": len(res.duplicates),
        "refused": [{"ref": r, "why": w} for r, w in res.refused],
        "ignored_sections": list(res.ignored_sections),
        "changes": [ch.as_dict() for ch in out.changes],
        "errors": c["error"],
        "warnings": c["warning"],
    }


def documents(inputs: PlannerInputs, store: DocStore) -> dict[str, Any]:
    """The part groups of the board with the datasheets the store holds for them."""
    from copperlint.tools.documents_cli import missing_rows

    rows = missing_rows(inputs.static, store.records(), all_parts=False)
    return {"parts": rows, "missing": sum(1 for r in rows if r["status"] == "missing")}


def add_document(store: DocStore, doc: Mapping[str, Any]) -> dict[str, Any]:
    """Store a datasheet picked in the window (``data``: base64 of the file's bytes)."""
    name, data, mpn, title = doc.get("name"), doc.get("data"), doc.get("mpn"), doc.get("title")
    if not isinstance(name, str) or not name or len(name) > 255:
        raise ServiceError("invalid_arguments", "name must be the file's name")
    for key, val in (("mpn", mpn), ("title", title)):
        if val is not None and (not isinstance(val, str) or len(val) > 200):
            raise ServiceError("invalid_arguments", f"{key} must be a string of at most 200 characters")
    if not isinstance(data, str):
        raise ServiceError("invalid_arguments", "data must be the file's bytes in base64")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ServiceError("invalid_arguments", "data is not valid base64") from exc
    if len(raw) > MAX_BYTES:
        raise ServiceError("payload_too_large", f"{name}: larger than {MAX_BYTES // (1024 * 1024)} MB")
    try:
        info = store.register_bytes(raw, name, mpn=(mpn or "").strip() or None, title=title or None)
    except DocumentError as exc:
        raise ServiceError("invalid_arguments", str(exc)) from exc
    except OSError as exc:
        raise ServiceError("internal", f"cannot write the document store: {exc}") from exc
    text = store.text(info.doc)
    return {
        "doc": info.doc,
        "kind": info.kind,
        "bytes": info.bytes,
        "mpn": info.mpn,
        "title": info.title,
        "pages": len(text.pages) if text is not None and text.error is None else 0,
        "text_error": text.error if text is not None else None,
    }


VERDICTS: Final = ("pass", "fail", "waived")


def _names(raw: object, key: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) and x for x in raw):  # pyright: ignore[reportUnknownVariableType]
        raise ServiceError("invalid_arguments", f"scope.{key} must be a list of names")
    return list(raw)  # pyright: ignore[reportUnknownArgumentType]


def attest(
    inputs: PlannerInputs, placement: Placement, request: Mapping[str, Any], state_hash: str, items: set[str]
) -> dict[str, Any]:
    """Append to ``attestations`` what a person checked: ``{item, verdict, note?, scope?, by}``, at the board
    state ``state_hash``. ``items`` are the MANUAL items of the current report."""
    name = _person(request.get("by"))
    item, verdict, note = request.get("item"), request.get("verdict"), request.get("note")
    if not isinstance(item, str) or item not in items:
        raise ServiceError("invalid_arguments", "item must be a MANUAL item of the current report")
    if verdict not in VERDICTS:
        raise ServiceError("invalid_arguments", f"verdict must be one of {', '.join(VERDICTS)}")
    if note is not None and (not isinstance(note, str) or len(note) > 500):
        raise ServiceError("invalid_arguments", "note must be at most 500 characters")
    if not state_hash:
        raise ServiceError("unavailable", "the board has not been linted yet")
    path = _path(inputs)
    if path.is_file():
        doc = _read(path)
    else:
        board = inputs.board_path.stem if inputs.board_path is not None else "board"
        doc = {"schema": "copperlint/intent@0", "project": {"name": board}}
    record: dict[str, Any] = {
        "item": item,
        "by": name,
        "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "state_hash": state_hash,
        "verdict": verdict,
    }
    scope = as_map(request.get("scope"))
    components, nets = _names(scope.get("components"), "components"), _names(scope.get("nets"), "nets")
    if components or nets:
        record["scope"] = make_scope(inputs.static, placement, doc, components, nets)
    if note and note.strip():
        record["note"] = note.strip()
    doc["attestations"] = [*(doc.get("attestations") or []), record]
    try:
        planner._atomic_write(path, dumps_intent(doc), inputs.board_path)  # pyright: ignore[reportPrivateUsage]
    except OSError as exc:
        raise ServiceError("internal", f"cannot write the intent file: {exc}") from exc
    return {"item": item, "verdict": verdict, "by": name, "state_hash": state_hash, "path": str(path)}


# ---- what a person decides about one finding or one part: waive, allow, part constraints ----
# Every entry is the person's own (provenance human, approved by them at once) and the approval log gets
# a line with what they did. Nothing here moves a part, and an agent has no route to any of it.

MAX_TEXT = 300
WAIVE_STEPS: Final[Mapping[str, str]] = {
    "mm": "0.01", "mm2": "0.01", "um": "1", "deg": "0.1", "count": "1", "percent": "0.1", "ppm": "1",
}  # fmt: skip
"""How far the measured value is rounded, per unit, when a finding is waived."""
ALLOW_BASES: Final = ("fab_process", "datasheet", "mechanical", "engineering")
ALLOW_WAIT_S: Final = 300.0
"""The second step of an allowance must follow the first within five minutes."""
PART_KINDS: Final = ("keep_near_here", "keep_side", "keep_rotation", "next_to")
_NOW = time.monotonic
_pending_allows: dict[str, tuple[float, str, dict[str, Any], str]] = {}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(raw: object, what: str, *, required: bool = True, limit: int = MAX_TEXT) -> str:
    if raw is None and not required:
        return ""
    if not isinstance(raw, str) or (required and not raw.strip()) or len(raw.strip()) > limit:
        raise ServiceError("invalid_arguments", f"{what}: give text of at most {limit} characters")
    return raw.strip()


def _doc_for_write(inputs: PlannerInputs) -> tuple[Path, dict[str, Any]]:
    path = _path(inputs)
    if path.is_file():
        return path, _read(path)
    stem = inputs.board_path.stem if inputs.board_path is not None else "board"
    return path, {"schema": "copperlint/intent@0", "project": {"name": stem}}


def _violation(inputs: PlannerInputs, vid: object) -> Mapping[str, Any]:
    for v in as_list(inputs.report_body.get("violations")):
        if as_map(v).get("id") == vid:
            return as_map(v)
    raise ServiceError("unknown_violation", f"no finding {vid} in the current report")


def _rules() -> dict[str, Any]:
    from copperlint.pipeline import default_ruleset

    return {r.id: r for r in default_ruleset().rules}


def _catalog_allowance(rule: str) -> Any:
    from copperlint.pipeline import default_ruleset

    return next((e.allowance for e in default_ruleset().catalog if e.id == rule), None)


def _ids_of_key(key: str) -> list[str]:
    """Component ids a key text names (``part:<id>``, ``pin:<id>#<pad>``, ``pair:<a>|<b>``)."""
    value = key.partition(":")[2]
    ids = (
        [v.partition("#")[0] for v in value.split("|")] if key.startswith(("part:", "pin:", "pair:")) else []
    )
    return sorted({i for i in ids if i})


def _put(doc: dict[str, Any], section: str, entry: dict[str, Any]) -> bool:
    """Add ``entry`` to ``doc[section]`` (replacing one with the same id); True when it replaced."""
    entries = list(as_list(doc.get(section)))
    same = [i for i, e in enumerate(map(as_map, entries)) if e.get("id") == entry["id"]]
    if same:
        entries[same[0]] = entry
    else:
        entries.append(entry)
    doc[section] = entries
    return bool(same)


def _free_id(doc: Mapping[str, Any], section: str, base: str) -> str:
    """``base`` when no entry of the section has it, else ``base_<n>`` with the first free n >= 2."""
    taken = {str(as_map(e).get("id")) for e in as_list(doc.get(section))}
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


def _next_id(doc: Mapping[str, Any], section: str, prefix: str) -> str:
    taken = {str(as_map(e).get("id")) for e in as_list(doc.get(section))}
    n = 1
    while f"{prefix}_{n}" in taken:
        n += 1
    return f"{prefix}_{n}"


def _refuse_if_invalid(inputs: PlannerInputs, doc: Mapping[str, Any], ref: str) -> None:
    errors = [
        f.message
        for f in entry_findings(check(doc, planner.check_context(inputs))).get(ref, [])
        if f.severity == "error"
    ]
    if errors:
        raise ServiceError("intent_refused", "; ".join(errors))


def allowable(store: DocStore) -> dict[str, Any]:
    """What the allow dialog offers: per HARD rule that takes an allowance, its bases and scopes (the
    catalogue's own lists), the bases that need a citation, and the documents in the store a citation may
    name."""
    from copperlint.pipeline import default_ruleset

    rules = {
        e.id: {
            "bases": list(e.allowance.bases),
            "scopes": list(e.allowance.scopes),
            "drc": list(e.allowance.drc),
        }
        for e in default_ruleset().catalog
        if e.allowance is not None
    }
    docs = [
        {"doc": r.doc, "kind": r.kind, "mpn": r.mpn or "", "title": r.title or ""} for r in store.records()
    ]
    return {
        "rules": rules,
        "bases": list(ALLOW_BASES),
        "cited": ["fab_process", "datasheet"],
        "documents": docs,
    }


def waive_value(measured: object, unit: str, param_unit: str, stricter: str) -> Decimal | None:
    """The limit a waiver sets: ``measured`` rounded outward (up for an upper bound, ``stricter == "lower"``;
    down for a lower bound) to the step of the unit, in decimal arithmetic on the printed value. ``None``
    for a unit the table lacks, a finding in another unit than the parameter, or a measured value that is
    no number."""
    step = WAIVE_STEPS.get(param_unit)
    if (
        step is None
        or unit != param_unit
        or not isinstance(measured, (int, float))
        or isinstance(measured, bool)
    ):
        return None
    q = Decimal(step)
    return (Decimal(str(measured)) / q).to_integral_value(
        ROUND_CEILING if stricter == "lower" else ROUND_FLOOR
    ) * q


def waive(inputs: PlannerInputs, request: Mapping[str, Any]) -> dict[str, Any]:
    """Accept one SOFT finding as it is: a ``limits`` entry that sets the limit it was measured against to
    what it measured, rounded outward (so the finding goes), on the same instance, with the person's reason.
    Refused for a HARD finding (those are allowed by specification, with a basis), for a limit an entry
    already sets (edit that entry), for a limit with no direction or no key to set it on."""
    name = _person(request.get("by"))
    reason = _text(request.get("reason"), "reason")
    v = _violation(inputs, request.get("violation"))
    rule_id = str(v.get("rule"))
    if v.get("tier") != "SOFT" and v.get("tier") != "HARD":
        raise ServiceError("intent_refused", f"only a SOFT finding can be waived, not {v.get('tier')}")
    if v.get("tier") == "HARD":
        spec = _catalog_allowance(rule_id)
        raise ServiceError(
            "intent_refused",
            "a HARD finding cannot be waived"
            + ("; use Allow by specification, which needs a basis" if spec is not None else ""),
            details={"allowable": spec is not None},
        )
    src = as_map(v.get("limit_source"))
    if not src:
        raise ServiceError("intent_refused", f"{rule_id} has no limit to change: nothing to waive")
    if src.get("layer") == "instance":
        raise ServiceError(
            "intent_refused",
            f"an entry sets this limit: edit {src.get('entry')}",
            details={"entry": src.get("entry")},
        )
    keys = [str(k) for k in as_list(src.get("keys"))]
    if not keys:
        raise ServiceError("intent_refused", f"board-level only: change rules.{rule_id}")
    rule = _rules().get(rule_id)
    param = None if rule is None else rule.params.get(str(src.get("param")))
    if param is None or param.stricter is None:
        raise ServiceError(
            "intent_refused", "this limit has no direction (no stricter side): it cannot be waived"
        )
    value = waive_value(v.get("measured"), str(v.get("unit")), param.unit, param.stricter)
    if value is None:
        raise ServiceError("intent_refused", f"the unit {v.get('unit')!r} of this finding cannot be waived")
    try:
        on = selector_from_key(keys[0])
    except ParamError as exc:
        raise ServiceError("intent_refused", str(exc)) from exc
    path, doc = _doc_for_write(inputs)
    at = _now()
    digest = hashlib.sha256(keys[0].encode("utf-8")).hexdigest()[:6]
    entry: dict[str, Any] = {
        "id": _free_id(doc, "limits", f"{rule_id}_{digest}_w"),
        "rule": rule_id,
        "param": str(src["param"]),
        "value": float(value) if param.unit != "count" else int(value),
        "on": on,
        "bound": bind_parts(inputs.static, _ids_of_key(keys[0])),
        "provenance": {
            "by": "human",
            "source": name,
            "evidence": reason,
            "approved_by": name,
            "approved_at": at,
        },
        "status": "approved",
    }
    _put(doc, "limits", entry)  # the id is free: a waiver never replaces an entry
    replaced = False
    ref = f"limits/{entry['id']}"
    _refuse_if_invalid(inputs, doc, ref)
    write_logged(inputs, path, doc, Approval(ref, name, approved_entry_hash(entry), action="waive"), at)
    return {
        "entry": ref,
        "by": name,
        "path": str(path),
        "value": entry["value"],
        "unit": param.unit,
        "replaced": replaced,
        "refs": [ref],
    }


def _octagon(x: float, y: float, r: float) -> list[list[float]]:
    return [
        [
            round(x + r * math.cos(math.radians(22.5 + 45 * k)), 3),
            round(y + r * math.sin(math.radians(22.5 + 45 * k)), 3),
        ]
        for k in range(8)
    ]


def part_entry(
    inputs: PlannerInputs, kind: object, args: object, pose: Mapping[str, Any], by: object
) -> dict[str, Any]:
    """The part menu: one constraint on one part, written approved at once under the person's name. ``pose``
    is the part as it is now (``BoardSession.part_pose``); a locked part gets the constraint too (it stays
    where it is: a lock is KiCad's, never changed here)."""
    name = _person(by)
    a = as_map(args)
    if kind not in PART_KINDS:
        raise ServiceError("invalid_arguments", f"kind must be one of {', '.join(PART_KINDS)}")
    pid = str(pose["id"])
    entry: dict[str, Any] = {"kind": ""}
    note = ""
    if kind == "keep_near_here":
        r = a.get("radius_mm", 5.0)
        if not isinstance(r, (int, float)) or isinstance(r, bool) or not 0.5 <= r <= 200:
            raise ServiceError("invalid_arguments", "radius_mm must be between 0.5 and 200")
        # the margin around the part's courtyard: the octagon's inscribed circle holds the courtyard's reach
        # from the origin plus the margin, so the part is inside it the moment it is clicked
        reach = float(pose.get("reach_mm", 0.0)) + float(r)
        entry |= {
            "kind": "CON-REGION", "components": [pid], "mode": "keep_in", "frame": "board",
            "basis": "courtyard",
            "polygon_mm": _octagon(
                float(pose["x_mm"]), float(pose["y_mm"]), reach / math.cos(math.radians(22.5))
            ),
        }  # fmt: skip
        note = f"keep {pose['ref']} within {r:g} mm of where it is"
    elif kind == "keep_side":
        entry |= {"kind": "CON-SIDE", "components": [pid], "side": str(pose["side"])}
        note = f"keep {pose['ref']} on the {pose['side']} side"
    elif kind == "keep_rotation":
        rot = float(pose["rot_deg"])
        entry |= {
            "kind": "CON-ORIENT",
            "components": [pid],
            "allowed_rot_deg": [int(rot) if rot == int(rot) else rot],
        }
        note = f"keep {pose['ref']} at {rot:g} degrees"
    else:
        other = as_map(pose.get("other"))
        if not other:
            raise ServiceError("invalid_arguments", "next_to needs the other part")
        mx = a.get("max_mm")
        if mx is None:
            d = pose.get("distance_mm")
            if not isinstance(d, (int, float)):
                raise ServiceError("invalid_arguments", "these parts have no pad to measure: give max_mm")
            mx = float((Decimal(str(d)) / Decimal("0.1")).to_integral_value(ROUND_CEILING) * Decimal("0.1"))
        if not isinstance(mx, (int, float)) or isinstance(mx, bool) or not 0 < mx <= 500:
            raise ServiceError("invalid_arguments", "max_mm must be above 0 and at most 500")
        entry |= {
            "kind": "CON-DIST",
            "a": pid,
            "b": str(other["id"]),
            "max_mm": float(mx),
            "measure": "pad_centre",
        }
        note = f"keep {pose['ref']} within {mx:g} mm of {other['ref']}"
    purpose = _text(a.get("purpose"), "purpose", required=False) or note
    bound_ids = [pid, *([str(as_map(pose.get("other"))["id"])] if kind == "next_to" else [])]
    path, doc = _doc_for_write(inputs)
    at = _now()
    entry = {
        "id": _next_id(doc, "constraints", f"PM_{pose['ref']}"),
        **entry,
        "purpose": purpose,
        "bound": bind_parts(inputs.static, bound_ids),
        "provenance": {"by": "human", "source": name, "approved_by": name, "approved_at": at},
        "status": "approved",
    }  # fmt: skip
    _put(doc, "constraints", entry)
    ref = f"constraints/{entry['id']}"
    _refuse_if_invalid(inputs, doc, ref)
    write_logged(
        inputs, path, doc, Approval(ref, name, approved_entry_hash(entry), action="part_constraint"), at
    )
    return {
        "entry": ref,
        "kind": entry["kind"],
        "by": name,
        "path": str(path),
        "purpose": purpose,
        "refs": [ref],
    }


def _allow_entry(
    inputs: PlannerInputs, req: Mapping[str, Any], name: str, doc: dict[str, Any]
) -> dict[str, Any]:
    v = _violation(inputs, req.get("violation"))
    rule_id = str(v.get("rule"))
    spec = _catalog_allowance(rule_id)
    if v.get("tier") != "HARD" or spec is None:
        raise ServiceError(
            "intent_refused",
            f"{rule_id} takes no allowance: only a HARD finding whose rule lists one can be allowed "
            "by specification",
        )
    basis = req.get("basis")
    if basis not in ALLOW_BASES or basis not in spec.bases:
        raise ServiceError("invalid_arguments", f"{rule_id} takes the basis {' or '.join(spec.bases)}")
    scope = req.get("scope")
    if scope not in spec.scopes:
        raise ServiceError("invalid_arguments", f"{rule_id} is allowed per {' or '.join(spec.scopes)} only")
    ids = [str(i) for i in as_list(v.get("ids"))]
    if scope == "part" and len(ids) >= 1:
        on: dict[str, Any] = {"part": ids[0]}
    elif scope == "pair" and len(ids) == 2:
        on = {"pair": ids}
    elif scope == "pin" and ids and as_list(v.get("pins")):
        pad = str(as_list(v.get("pins"))[0]).rpartition(".")[2]
        on = {"pin": f"{ids[0]}.{pad}"}
    else:
        raise ServiceError("invalid_arguments", f"this finding cannot be allowed per {scope}")
    allowance: dict[str, Any] = {"basis": basis}
    cons = as_map(req.get("consequence"))
    if cons:
        allowance["consequence"] = {str(k): str(x)[:MAX_TEXT] for k, x in cons.items() if str(x).strip()}
    within = req.get("within")
    if rule_id == "HARD-KEEPOUT":
        allowance["within"] = _text(within, "within (the keepout area this allows)")
    elif within:
        raise ServiceError("invalid_arguments", f"{rule_id} is not narrowed to an area")
    entry: dict[str, Any] = {
        "id": f"{rule_id}_{hashlib.sha256(json_key(on, allowance).encode()).hexdigest()[:6]}_a",
        "rule": rule_id, "param": "allow", "value": True, "on": on, "allowance": allowance,
        "bound": bind_parts(inputs.static, [i for i in ids]),
    }  # fmt: skip
    cites = [dict(as_map(c)) for c in as_list(req.get("citations")) if as_map(c)]
    if cites:
        entry["citations"] = cites
    note = _text(req.get("note"), "note", required=False, limit=1000)
    if note:
        entry["note"] = note
    return entry


def json_key(on: Mapping[str, Any], allowance: Mapping[str, Any]) -> str:
    import json

    return json.dumps([on, allowance], sort_keys=True)


def allow(inputs: PlannerInputs, request: Mapping[str, Any]) -> dict[str, Any]:
    """Allow one HARD finding by specification, in two steps so it is never done by one stray click or call.

    Step 1 (``violation``, ``basis``, ``scope``, ``citations`` or ``note``, ``by``): checks the entry the way
    the intent linter will, runs the lint on the board with it (nothing written) and returns the entry text,
    the effect on the HARD count and a ``confirm`` code. Step 2 (``confirm``, ``by``, within five minutes of
    step 1, by the same person): writes the entry approved under the person's name. Nothing is allowed by
    policy, by an agent or in one step."""
    name = _person(request.get("by"))
    confirm = request.get("confirm")
    if confirm is not None:
        held = _pending_allows.pop(str(confirm), None)
        if held is None or _NOW() - held[0] > ALLOW_WAIT_S:
            raise ServiceError(
                "intent_refused", "the confirmation code is unknown or older than five minutes: start again"
            )
        path, doc = _doc_for_write(inputs)
        if held[1] != name or held[3] != str(path):
            raise ServiceError(
                "intent_refused", "the confirmation belongs to another person or board: start again"
            )
        entry = dict(held[2])
        at = _now()
        entry["provenance"] = {"by": "human", "source": name, "approved_by": name, "approved_at": at}
        entry["status"] = "approved"
        replaced = _put(doc, "limits", entry)
        ref = f"limits/{entry['id']}"
        _refuse_if_invalid(inputs, doc, ref)
        write_logged(inputs, path, doc, Approval(ref, name, approved_entry_hash(entry), action="allow"), at)
        return {
            "entry": ref,
            "by": name,
            "path": str(path),
            "replaced": replaced,
            "refs": [ref],
            "written": True,
        }
    path, doc = _doc_for_write(inputs)
    entry = _allow_entry(inputs, request, name, doc)
    trial = dict(doc)
    shown = {
        **entry,
        "provenance": {
            "by": "human",
            "source": name,
            "approved_by": name,
            "approved_at": "(when you confirm)",
        },
        "status": "approved",
    }
    _put(trial, "limits", shown)
    ref = f"limits/{entry['id']}"
    _refuse_if_invalid(inputs, trial, ref)
    now = _NOW()
    for k in [k for k, h in _pending_allows.items() if now - h[0] > ALLOW_WAIT_S]:
        del _pending_allows[k]
    code = secrets.token_hex(8)
    _pending_allows[code] = (now, name, entry, str(path))
    return {
        "confirm": code,
        "entry": ref,
        "text": yaml.safe_dump(shown, sort_keys=False, allow_unicode=True, width=100),
        "valid_for_s": int(ALLOW_WAIT_S),
        "written": False,
        "trial_doc": trial,
    }


def undo(inputs: PlannerInputs, refs: Sequence[str], by: object, answered_by: str) -> dict[str, Any]:
    """Take back the entries one capture answer wrote (all or none; see ``approval.undo_entries``): the
    approval log first, then the intent file. Returns ``{"removed": [...], "gone": [...]}``; when every ref
    is gone, nothing is written."""
    name = _person(by)
    path = _path(inputs)
    doc = _read(path) if path.is_file() else {}
    log = path.with_suffix(".approvals.jsonl")
    try:
        records = parse_log(log.read_text(encoding="utf-8")) if log.is_file() else []
    except (OSError, UnicodeDecodeError) as exc:
        raise ServiceError("internal", f"cannot read the approval log: {exc}") from exc
    except ApprovalError as exc:
        raise ServiceError("intent_refused", "; ".join(exc.reasons)) from exc
    try:
        new, actions, gone = undo_entries(doc, records, refs, by=name, answered_by=answered_by)
    except UndoRefused as exc:
        raise ServiceError(exc.code, "; ".join(exc.reasons), http_status=409) from exc
    except ApprovalError as exc:
        raise ServiceError("invalid_arguments", "; ".join(exc.reasons)) from exc
    removed = [r for r in dict.fromkeys(refs) if r not in gone]
    if removed:  # also when the log already says undone and only the file still holds the entry
        write_logged(inputs, path, new, actions, _now())
    return {"removed": removed, "gone": gone, "by": name, "path": str(path)}
