"""What copperlint classified on the board, as the window shows it, and a person's corrections of it.

``override`` and ``remove`` are a person's actions (their routes accept only the window's cookie login). A
correction is one approved ``fact_overrides`` entry of the intent file, recorded in its approval log.
The board is never written.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from copperlint.daemon import planner
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import PlannerInputs
from copperlint.intent.approval import (
    Approval,
    ApprovalError,
    format_log_line,
    is_human,
    log_records,
    log_tail,
    parse_log,
    verify_log,
)
from copperlint.intent.entries import approved_entry_hash, as_list, as_map, content_hash, status_of
from copperlint.intent.fact_overrides import CHOICES, FIELDS, NET_FIELDS, valid_value
from copperlint.intent.lint import check, dumps_intent, entry_findings, loads_intent
from copperlint.rules.tokens import resolve_token

SECTION = "fact_overrides"
MAX_REASON = 300


def _path(inputs: PlannerInputs) -> Path:
    if inputs.intent_path is None:
        raise ServiceError("no_intent", "this session has no project folder to keep an intent file in")
    return inputs.intent_path


def _read(inputs: PlannerInputs) -> dict[str, Any]:
    """The intent file, or the session's document when there is no file yet."""
    path = inputs.intent_path
    if path is None or not path.is_file():
        return dict(inputs.intent_doc)
    try:
        return loads_intent(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ServiceError("bad_path", f"cannot read the intent file {path.name}: {exc}") from exc


def _person(by: object) -> str:
    if not isinstance(by, str) or not by.strip() or len(by) > 200 or not is_human(by.strip()):
        raise ServiceError("invalid_arguments", "enter your name: it is recorded with your correction")
    return by.strip()


def _target(inputs: PlannerInputs, doc: Mapping[str, Any], entry: Mapping[str, Any]) -> tuple[str, str]:
    """What an override is about, whatever token names the part: ``("net", name)`` or ``("part", key)``."""
    on = as_map(entry.get("on"))
    if "net" in on:
        return "net", str(on["net"])
    token = str(on.get("part", ""))
    row = resolve_token(inputs.static, doc, token)
    return "part", token if row is None else inputs.static.footprints[row].key


def view(inputs: PlannerInputs) -> dict[str, Any]:
    """Net kinds and planes, decap classes and part roles, packages and heights, each with its reason, and
    the corrections in the intent file."""
    facts, doc = inputs.facts, _read(inputs)
    parts = [
        {
            k: c.get(k)
            for k in (
                "id",
                "ref",
                "value",
                "role",
                "role_evidence",
                "package_class",
                "height_mm",
                "height_source",
            )
        }
        for c in map(as_map, as_list(facts.get("components")))
    ]
    nets = [
        {k: n.get(k) for k in ("name", "kind", "plane_net", "pin_count", "evidence")}
        for n in map(as_map, as_list(facts.get("nets")))
    ]
    decaps = [
        {
            "id": as_map(d.get("component")).get("id"),
            "ref": as_map(d.get("component")).get("ref"),
            "class": d.get("class"),
            "nets": d.get("nets"),
            "evidence": d.get("evidence"),
        }
        for d in map(as_map, as_list(facts.get("decap_candidates")))
    ]
    refs = {fp.key: fp.ref for fp in inputs.static.footprints}
    overrides: list[dict[str, Any]] = []
    for e in map(as_map, as_list(doc.get(SECTION))):
        kind, key = _target(inputs, doc, e)
        overrides.append(
            {
                "ref": f"{SECTION}/{e.get('id')}",
                "on": kind,
                "target": key,
                "label": refs.get(key, key) if kind == "part" else key,
                "field": e.get("field"),
                "value": e.get("value"),
                "reason": e.get("reason", ""),
                "status": status_of(e),
                "approved_by": str(as_map(e.get("provenance")).get("approved_by", "")),
            }
        )
    return {
        "nets": nets,
        "parts": sorted(parts, key=lambda p: (str(p["ref"]), str(p["id"]))),
        "decaps": sorted(decaps, key=lambda d: (str(d["ref"]), str(d["id"]))),
        "overrides": overrides,
        "choices": {f: list(v) for f, v in CHOICES.items()},
    }


def _new_id(entries: list[Any]) -> str:
    taken = {str(as_map(e).get("id")) for e in entries}
    n = 1
    while f"OVR_{n}" in taken:
        n += 1
    return f"OVR_{n}"


def _write(
    inputs: PlannerInputs, path: Path, doc: Mapping[str, Any], action: Approval | Sequence[Approval], at: str
) -> None:
    """The approval log first, then the intent file (a log line without a changed file is harmless)."""
    log = path.with_suffix(".approvals.jsonl")
    try:
        old = log.read_text(encoding="utf-8") if log.is_file() else ""
        records = parse_log(old)
        problems = verify_log(records)
        if problems:
            raise ServiceError(
                "intent_refused", "the approval log is damaged, refusing to append: " + "; ".join(problems)
            )
        prev, seq = log_tail(records)
        lines = "".join(
            format_log_line(r)
            for r in log_records(prev, seq, [action] if isinstance(action, Approval) else list(action), at)
        )
        planner._atomic_write(log, old + lines, inputs.board_path)  # pyright: ignore[reportPrivateUsage]
        planner._atomic_write(path, dumps_intent(doc), inputs.board_path)  # pyright: ignore[reportPrivateUsage]
    except ApprovalError as exc:
        raise ServiceError("intent_refused", "; ".join(exc.reasons)) from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ServiceError("internal", f"cannot write the intent file: {exc}") from exc


write_logged = _write
"""The approval log first, then the intent file: shared by the window's other entry writers."""


def override(
    inputs: PlannerInputs, on: object, field: object, value: object, reason: object, by: object
) -> dict[str, Any]:
    """Set one fact of one part or net to ``value``, as the person ``by``. Replaces an earlier entry (of
    anyone) about the same thing."""
    name = _person(by)
    if not isinstance(field, str) or field not in FIELDS:
        raise ServiceError("invalid_arguments", "field must be one of: " + ", ".join(FIELDS))
    if not valid_value(field, value):
        allowed = ", ".join(str(v) for v in CHOICES.get(field, ())) or "a number of millimetres above 0"
        raise ServiceError("invalid_arguments", f"{field} must be {allowed}")
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > MAX_REASON:
        raise ServiceError("invalid_arguments", f"say why, in at most {MAX_REASON} characters")
    key = "net" if field in NET_FIELDS else "part"
    where = as_map(on)
    target = where.get(key)
    if set(where) != {key} or not isinstance(target, str) or not target:
        raise ServiceError("invalid_arguments", f"{field} is set on a {key}")

    path = _path(inputs)
    doc = _read(inputs)
    if not path.is_file():
        stem = inputs.board_path.stem if inputs.board_path is not None else "board"
        doc = {"schema": "copperlint/intent@0", "project": {"name": stem}}
    if key == "net":
        if target not in {n.name for n in inputs.static.nets}:
            raise ServiceError("invalid_arguments", f"there is no net {target} on the board")
    else:
        row = resolve_token(inputs.static, doc, target)
        if row is None:
            raise ServiceError("invalid_arguments", f"there is no single part {target} on the board")
        target = inputs.static.footprints[row].key

    entries = list(as_list(doc.get(SECTION)))
    same = [
        i
        for i, e in enumerate(map(as_map, entries))
        if e.get("field") == field and _target(inputs, doc, e) == (key, target)
    ]
    entry_id = str(as_map(entries[same[0]]).get("id")) if same else _new_id(entries)
    at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry: dict[str, Any] = {
        "id": entry_id,
        "on": {key: target},
        "field": field,
        "value": value,
        "reason": reason.strip(),
        "provenance": {"by": "human", "source": name, "approved_by": name, "approved_at": at},
        "status": "approved",
    }
    kept = [e for i, e in enumerate(entries) if i not in same]
    kept.insert(same[0] if same else len(kept), entry)
    doc[SECTION] = kept
    ref = f"{SECTION}/{entry_id}"
    errors = [
        f.message
        for f in entry_findings(check(doc, planner.check_context(inputs))).get(ref, [])
        if f.severity == "error"
    ]
    if errors:
        raise ServiceError("intent_refused", "; ".join(errors))
    _write(inputs, path, doc, Approval(ref, name, approved_entry_hash(entry), action="fact_override"), at)
    return {"entry": ref, "by": name, "path": str(path)}


def remove(inputs: PlannerInputs, ref: object, by: object) -> dict[str, Any]:
    """Take a correction out of the intent file, as the person ``by``."""
    name = _person(by)
    path = _path(inputs)
    doc = _read(inputs)
    entries = list(as_list(doc.get(SECTION)))
    found = [e for e in map(as_map, entries) if ref == f"{SECTION}/{e.get('id')}"]
    if not path.is_file() or not found:
        raise ServiceError("invalid_arguments", f"there is no correction {ref}")
    kept = [e for e in entries if ref != f"{SECTION}/{as_map(e).get('id')}"]
    if kept:
        doc[SECTION] = kept
    else:
        del doc[SECTION]
    at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write(inputs, path, doc, Approval(str(ref), name, content_hash(dict(found[0])), action="revoke"), at)
    return {"removed": ref, "by": name, "path": str(path)}
