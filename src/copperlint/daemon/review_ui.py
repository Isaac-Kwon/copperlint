"""The window's review actions on the intent file: edit then approve, reject and un-reject, revoke a policy
approval, check a citation, set rule priorities and edit the approval policy.

Every function here is a person's action: the routes that call them accept only the window's cookie login.
They write the intent file, its approval log and the approval policy file beside it. Never the board.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final, cast

import yaml

from copperlint.daemon import intent_ui, planner
from copperlint.daemon.errors import ServiceError
from copperlint.daemon.service import PlannerInputs
from copperlint.intent import approval
from copperlint.intent.entries import (
    PRIORITIES,
    as_list,
    as_map,
    content_hash,
    entries_by_ref,
    priorities_status,
)
from copperlint.intent.lint import (
    check,
    dumps_intent,
    entry_findings,
    policy_schema_errors,
    schema_findings,
)

POLICY_FILE: Final = "approval-policy.yaml"
MAX_POLICY_CHARS: Final = 32 * 1024
LEVELS: Final = ("P1", "P2", "P3", "off")
POLICY_TEMPLATE: Final = """schema: copperlint/approval-policy@0
# Entries a rule below covers are approved by `copperlint intent approve --auto`.
auto_approve: []
"""


def _now() -> str:
    from copperlint.tools.intent_cli import _now as now  # pyright: ignore[reportPrivateUsage]

    return now()


def _refs(body: Mapping[str, Any]) -> list[str]:
    refs = body.get("refs")
    items = as_list(refs)
    if not items or len(items) > 500 or not all(isinstance(r, str) for r in items):
        raise ServiceError("invalid_arguments", "refs must be a list of entry names")
    return cast("list[str]", items)


def _text(body: Mapping[str, Any], key: str) -> str:
    v = body.get(key)
    if not isinstance(v, str) or not v:
        raise ServiceError("invalid_arguments", f"{key} must be a string")
    return v


def _existing(inputs: PlannerInputs) -> tuple[Path, dict[str, Any]]:
    path = intent_ui._path(inputs)  # pyright: ignore[reportPrivateUsage]
    if not path.is_file():
        raise ServiceError("no_intent", "there is no intent file yet")
    return path, intent_ui._read(path)  # pyright: ignore[reportPrivateUsage]


def _or_new(inputs: PlannerInputs) -> tuple[Path, dict[str, Any]]:
    path = intent_ui._path(inputs)  # pyright: ignore[reportPrivateUsage]
    if path.is_file():
        return path, intent_ui._read(path)  # pyright: ignore[reportPrivateUsage]
    name = inputs.board_path.stem if inputs.board_path is not None else "board"
    return path, {"schema": "copperlint/intent@0", "project": {"name": name}}


def _write_text(path: Path, text: str, inputs: PlannerInputs) -> None:
    try:
        planner._atomic_write(path, text, inputs.board_path)  # pyright: ignore[reportPrivateUsage]
    except OSError as exc:
        raise ServiceError("internal", f"cannot write {path.name}: {exc}") from exc


def _save(
    inputs: PlannerInputs,
    path: Path,
    doc: Mapping[str, Any],
    actions: Sequence[approval.Approval],
    at: str,
) -> None:
    """The log first (a line without a changed file is harmless), then the intent file."""
    problems = schema_findings(doc)
    if problems:
        raise ServiceError("intent_refused", f"{problems[0].path}: {problems[0].message}")
    if actions:
        log = path.with_suffix(".approvals.jsonl")
        try:
            old = log.read_text(encoding="utf-8") if log.is_file() else ""
            records = approval.parse_log(old)
        except (OSError, UnicodeDecodeError) as exc:
            raise ServiceError("internal", f"cannot read the approval log: {exc}") from exc
        except approval.ApprovalError as exc:
            raise ServiceError("intent_refused", "; ".join(exc.reasons)) from exc
        damaged = approval.verify_log(records)
        if damaged:
            raise ServiceError("intent_refused", "the approval log is damaged: " + "; ".join(damaged))
        prev, seq = approval.log_tail(records)
        lines = (approval.format_log_line(r) for r in approval.log_records(prev, seq, actions, at))
        _write_text(log, old + "".join(lines), inputs)
    _write_text(path, dumps_intent(dict(doc)), inputs)


def _done(path: Path, by: str, refs: Sequence[str]) -> dict[str, Any]:
    return {"path": str(path), "by": by, "refs": list(refs)}


def _refused(exc: approval.ApprovalError) -> ServiceError:
    return ServiceError("intent_refused", "; ".join(exc.reasons))


def reject(inputs: PlannerInputs, body: Mapping[str, Any]) -> dict[str, Any]:
    by = intent_ui._person(body.get("by"))  # pyright: ignore[reportPrivateUsage]
    refs, reason = _refs(body), _text(body, "reason")
    text = body.get("text")
    if text is not None and not isinstance(text, str):
        raise ServiceError("invalid_arguments", "text must be a string")
    path, doc = _existing(inputs)
    at = _now()
    try:
        new, actions = approval.reject(doc, refs, by=by, at=at, reason=reason, text=text)
    except approval.ApprovalError as exc:
        raise _refused(exc) from exc
    _save(inputs, path, new, actions, at)
    return _done(path, by, refs)


def unreject(inputs: PlannerInputs, body: Mapping[str, Any]) -> dict[str, Any]:
    by = intent_ui._person(body.get("by"))  # pyright: ignore[reportPrivateUsage]
    refs = _refs(body)
    path, doc = _existing(inputs)
    at = _now()
    try:
        new, actions = approval.unreject(doc, refs, by=by, at=at)
    except approval.ApprovalError as exc:
        raise _refused(exc) from exc
    _save(inputs, path, new, actions, at)
    return _done(path, by, refs)


def revoke(inputs: PlannerInputs, body: Mapping[str, Any]) -> dict[str, Any]:
    by = intent_ui._person(body.get("by"))  # pyright: ignore[reportPrivateUsage]
    refs = _refs(body)
    path, doc = _existing(inputs)
    at = _now()
    try:
        new, actions = approval.revoke(doc, refs, by=by, at=at)
    except approval.ApprovalError as exc:
        raise _refused(exc) from exc
    _save(inputs, path, new, actions, at)
    return _done(path, by, refs)


def edit_approve(inputs: PlannerInputs, body: Mapping[str, Any]) -> dict[str, Any]:
    by = intent_ui._person(body.get("by"))  # pyright: ignore[reportPrivateUsage]
    ref, changes = _text(body, "ref"), body.get("changes")
    if not isinstance(changes, Mapping):
        raise ServiceError("invalid_arguments", "changes must be an object of field: value")
    path, doc = _existing(inputs)
    at = _now()
    try:
        new, new_ref, actions = approval.edit_approve(
            doc, ref, cast("Mapping[str, Any]", changes), by=by, at=at
        )
    except approval.ApprovalError as exc:
        raise _refused(exc) from exc
    found = entry_findings(check(new, planner.check_context(inputs))).get(new_ref, [])
    errors = [f.message for f in found if f.severity == "error"]
    if errors:
        raise ServiceError("intent_refused", "the edited entry has errors: " + "; ".join(errors))
    _save(inputs, path, new, actions, at)
    return {**_done(path, by, [ref, new_ref]), "entry": new_ref}


def cite_check(inputs: PlannerInputs, body: Mapping[str, Any]) -> dict[str, Any]:
    """Record (or take back) that a person checked citation ``index`` of the entry ``ref``."""
    by = intent_ui._person(body.get("by"))  # pyright: ignore[reportPrivateUsage]
    ref, index, checked = _text(body, "ref"), body.get("index"), body.get("checked")
    if not isinstance(index, int) or isinstance(index, bool) or not isinstance(checked, bool):
        raise ServiceError("invalid_arguments", "index must be a number and checked true or false")
    path, doc = _existing(inputs)
    doc = copy.deepcopy(doc)
    found = entries_by_ref(doc).get(ref)
    cites = [c for c in as_list(found.entry.get("citations")) if c] if found else []
    if found is None or not 0 <= index < len(cites):
        raise ServiceError("invalid_arguments", f"{ref} has no citation {index}")
    cite = cast("dict[str, Any]", cites[index])
    at = _now()
    if checked:
        cite["checked_by"], cite["checked_at"] = by, at
    else:
        cite.pop("checked_by", None)
        cite.pop("checked_at", None)
    action = approval.Approval(ref, by, content_hash(found.entry), action="cite_check")
    _save(inputs, path, doc, [action], at)
    return _done(path, by, [ref])


def priorities_view(inputs: PlannerInputs) -> dict[str, Any]:
    """Every implemented rule with its default class and what the intent sets."""
    path, doc = _or_new(inputs)
    section = as_map(doc.get(PRIORITIES))
    chosen = as_map(section.get("rules"))
    return {
        "status": priorities_status(doc),
        "profile": str(section.get("profile", "")),
        "rules": [
            {
                "id": r.id,
                "tier": str(r.tier),
                "default": r.default_priority.value if r.default_priority is not None else "",
                "value": str(chosen.get(r.id, "")),
            }
            for r in sorted(planner.check_context(inputs).rules, key=lambda r: r.id)
        ],
        "path": str(path),
    }


def priorities(inputs: PlannerInputs, body: Mapping[str, Any]) -> dict[str, Any]:
    """Write approved priorities: ``rules`` maps a rule id to P1, P2, P3, off or null (back to the default).
    Changes apply on top of approved priorities; a proposal that was not approved is replaced."""
    by = intent_ui._person(body.get("by"))  # pyright: ignore[reportPrivateUsage]
    changes, profile = body.get("rules"), body.get("profile")
    if not isinstance(changes, Mapping) or (profile is not None and not isinstance(profile, str)):
        raise ServiceError("invalid_arguments", "rules must be an object of rule id: class")
    changes = cast("Mapping[str, Any]", changes)
    known = {r.id: r for r in planner.check_context(inputs).rules}
    for rid, level in changes.items():
        if rid not in known:
            raise ServiceError("invalid_arguments", f"unknown rule {rid}")
        if level is not None and level not in LEVELS:
            raise ServiceError("invalid_arguments", f"{rid}: the class is P1, P2, P3 or off")
        if level not in (None, "off") and str(known[rid].tier) == "HARD":
            raise ServiceError("invalid_arguments", f"{rid} is HARD: it has no class, it can only be off")
    path, doc = _or_new(inputs)
    in_use = priorities_status(doc) == "approved"
    section = dict(as_map(doc.get(PRIORITIES))) if in_use else {}
    rules = dict(as_map(section.get("rules")))
    for rid, level in changes.items():
        if level is None:
            rules.pop(rid, None)
        else:
            rules[rid] = level
    at = _now()
    section["rules"] = {k: rules[k] for k in sorted(rules)}
    if profile:
        section["profile"] = profile
    section["status"] = "approved"
    section["provenance"] = {"by": "human", "source": by, "at": at, "approved_by": by, "approved_at": at}
    doc[PRIORITIES] = section
    action = approval.Approval(PRIORITIES, by, approval.approved_entry_hash(section))
    _save(inputs, path, doc, [action], at)
    return _done(path, by, [PRIORITIES])


def policy_view(inputs: PlannerInputs) -> dict[str, Any]:
    """The approval policy the intent file names, with its text when it is a file beside the board."""
    path, doc = _or_new(inputs)
    named = as_map(doc.get("approval_policy"))
    ref = str(named.get("ref", "builtin:none"))
    text = ""
    problem = ""
    rel = Path(ref)
    if not ref.startswith("builtin:"):
        problem = f"the policy file {ref} was not found"
        if not rel.is_absolute() and ".." not in rel.parts:
            for base in (path.parent, path.parent.parent):
                if (base / rel).is_file():
                    try:
                        text = (base / rel).read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError) as exc:
                        problem = f"cannot read {ref}: {exc}"
                        break
                    want = named.get("hash")
                    changed = want is not None and want != approval.policy_hash(text)
                    problem = "the file changed since it was saved here" if changed else ""
                    break
    return {"ref": ref, "text": text, "template": POLICY_TEMPLATE, "problem": problem}


def policy(inputs: PlannerInputs, body: Mapping[str, Any]) -> dict[str, Any]:
    """Save the approval policy beside the intent file; an empty text goes back to approving nothing."""
    by = intent_ui._person(body.get("by"))  # pyright: ignore[reportPrivateUsage]
    text = body.get("text")
    if not isinstance(text, str) or len(text) > MAX_POLICY_CHARS:
        raise ServiceError("invalid_arguments", "text must be the policy file, at most 32 KB")
    text = text.replace("\r\n", "\n")
    path, doc = _or_new(inputs)
    if not text.strip():
        doc.pop("approval_policy", None)
    else:
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ServiceError("invalid_arguments", f"the policy is not valid YAML: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ServiceError("invalid_arguments", "the policy must be a YAML mapping")
        parsed = cast("dict[str, Any]", parsed)
        try:
            # the parser's refusals name the reason; the schema catches what it lets through
            approval.parse_policy(POLICY_FILE, parsed)
        except approval.ApprovalError as exc:
            raise _refused(exc) from exc
        problems = policy_schema_errors(parsed)
        if problems:
            raise ServiceError("intent_refused", "; ".join(problems))
        doc["approval_policy"] = {"ref": POLICY_FILE, "hash": approval.policy_hash(text)}
    problems_doc = schema_findings(doc)
    if problems_doc:
        raise ServiceError("intent_refused", f"{problems_doc[0].path}: {problems_doc[0].message}")
    if text.strip():
        _write_text(path.parent / POLICY_FILE, text, inputs)
    _write_text(path, dumps_intent(doc), inputs)
    return _done(path, by, [])
