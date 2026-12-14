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
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import yaml

from copperlint.core.model import Placement
from copperlint.daemon import planner
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import PlannerInputs
from copperlint.intent import found
from copperlint.intent.approval import check_log, is_human, parse_log
from copperlint.intent.entries import (
    LIST_KINDS,
    as_map,
    entries_by_ref,
    priorities_status,
    provenance_by,
    status_of,
)
from copperlint.intent.evidence import citations_of
from copperlint.intent.lint import (
    check,
    counts,
    dumps_intent,
    entry_findings,
    loads_intent,
    make_scope,
)
from copperlint.io.documents import MAX_BYTES, DocStore, DocumentError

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
