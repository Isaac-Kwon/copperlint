"""Approval policy: who may propose what, who may approve, and the append-only approval log.

* An agent (AI planner, skill, label miner) may only *propose*: it adds entries with ``status: proposed`` and
  may replace or withdraw entries that are still proposed. It can never change, remove or create an
  approved entry, flip a status, touch ``project``, ``approval_policy`` or ``attestations``, or re-point
  an existing component alias. It may propose ``priorities`` (``status: proposed``, unused until a person
  approves) and replace priorities that are still proposed, never approved ones. ``verify_agent_change``
  states that rule; ``apply_agent_change`` is the one function a caller (the MCP layer) uses to install
  an agent's result.
* A person approves (``approve``). The owner may also write a policy file that lets named kinds of
  entries be approved without a visit (``auto_approve``); the default policy approves nothing. Entries
  approved that way carry ``approved_by: policy:<rule name>``. An agent cannot approve, by policy or
  otherwise: the policy is the owner's decision.
* A person may reject a proposal (``reject``). A rejected entry has no effect, an agent can neither change
  nor propose it again, and ``unreject`` brings it back as a proposal. ``edit_approve`` approves an edited
  copy and rejects the proposal; ``revoke`` turns a policy approval back into a proposal.
* Every approval and each of these actions is appended to a hash-chained log. ``check_log`` reports a log
  that was cut or edited, and an approved entry that no longer matches what was approved.
* A person may take back the entries one capture answer wrote (``undo_entries``, window only): the
  entries leave the file and one ``undo`` record per entry ends their approval.

Pure: nothing here reads or writes files; the caller supplies times and persists the log.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, cast

from copperlint.intent.entries import (
    ENTRY_KINDS,
    HUMAN_ONLY_SECTIONS,
    PRIORITIES,
    REJECT_REASONS,
    REJECTABLE_KINDS,
    RULES_KIND,
    SINGLETON_KINDS,
    Finding,
    approved_entry_hash,
    as_list,
    as_map,
    content_hash,
    entries_by_ref,
    equal_docs,
    fresh_name,
    priorities_status,
    provenance_by,
    status_of,
    without_citation_checks,
)

MACHINE_ACTORS: Final = frozenset({"ai", "auto", "skill", "policy"})
"""Provenance / actor names that are not a person."""
HUMAN: Final = "human"
LOG_SCHEMA: Final = "copperlint/approval-log@0"
_ENDS_APPROVAL: Final = frozenset({"reject", "unreject", "revoke", "undo"})
"""Log actions after which the entry is no longer compared with what was approved."""
MAX_REJECT_TEXT: Final = 300
_NOT_CONTENT: Final = ("id", "provenance", "status", "reject", "bound")
_MACHINE_NAME: Final = re.compile(r"^(ai|auto|skill|claude|gemini|gpt|llm|bot)(?![a-z])")
GENESIS: Final = "sha256:" + "0" * 64


class ApprovalError(Exception):
    """An approval or an agent write the policy refuses. ``reasons`` lists every refusal."""

    def __init__(self, reasons: Sequence[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = list(reasons)


# --------------------------------------------------------------------------- policy


@dataclass(frozen=True, slots=True)
class AutoRule:
    """One auto-approval rule: entries of ``kinds`` whose provenance is in ``by`` may be approved when they
    are free of findings and (if ``require_evidence``) carry an evidence text. ``rules`` optionally limits
    ``proximity_rules`` entries to those rule ids."""

    name: str
    kinds: frozenset[str]
    by: frozenset[str]
    require_evidence: bool = True
    rules: frozenset[str] = frozenset()
    require_verified_citation: bool = False
    tighten_only: bool = True
    """Only meaningful with ``require_verified_citation``: how the caller computes ``cited_ok``."""


@dataclass(frozen=True, slots=True)
class Policy:
    name: str
    agent_kinds: frozenset[str]
    auto: tuple[AutoRule, ...] = ()


AGENT_PROPOSABLE: Final = frozenset((*ENTRY_KINDS, PRIORITIES))
"""What a policy's ``agent_may_propose`` can name. ``auto_approve`` covers only ``ENTRY_KINDS``: priorities
are always approved by a person."""
BUILTIN_NONE: Final = Policy("none", AGENT_PROPOSABLE, ())
CITED_KINDS: Final = frozenset({"limits", "constraints"})
BUILTIN_CITED_LIMITS: Final = Policy(
    "cited-limits",
    AGENT_PROPOSABLE,
    (
        AutoRule(
            "cited-limits",
            CITED_KINDS,
            frozenset({"ai"}),
            require_evidence=False,
            require_verified_citation=True,
            tighten_only=True,
        ),
    ),
)
BUILTIN_POLICIES: Final = {"none": BUILTIN_NONE, "cited-limits": BUILTIN_CITED_LIMITS}


def builtin_policy(name: str) -> Policy:
    """``builtin:none`` (the default: nothing is approved without a person) or ``builtin:cited-limits``."""
    key = name.removeprefix("builtin:")
    if key not in BUILTIN_POLICIES:
        raise ApprovalError([f"unknown builtin policy {name!r}"])
    return BUILTIN_POLICIES[key]


def agent_may_propose(kind: str, policy: Policy = BUILTIN_NONE) -> bool:
    return kind in policy.agent_kinds


def parse_policy(name: str, doc: Mapping[str, Any]) -> Policy:
    """A policy from its parsed file. Shape::

    schema: copperlint/approval-policy@0
    agent_may_propose: [groups, anchors, ...]        # optional, default: every entry kind
    auto_approve:
      - name: decap-auto
        kinds: [proximity_rules]
        by: [auto]                                   # provenance.by values
        require_evidence: true                       # default true
        rules: [PROX-DECAP]                          # optional
        require_verified_citation: false             # true: approve only entries whose citations verify
        tighten_only: true                           # with the above: never approve a loosening
    """
    if doc.get("schema") != "copperlint/approval-policy@0":
        raise ApprovalError(["policy file must start with schema: copperlint/approval-policy@0"])
    extra = set(doc) - {"schema", "agent_may_propose", "auto_approve"}
    if extra:
        raise ApprovalError([f"unknown policy keys: {', '.join(sorted(extra))}"])
    agent = doc.get("agent_may_propose")
    kinds = AGENT_PROPOSABLE if agent is None else frozenset(str(k) for k in as_list(agent))
    known = AGENT_PROPOSABLE | CITED_KINDS
    if not kinds <= known:
        raise ApprovalError([f"unknown entry kinds: {', '.join(sorted(kinds - known))}"])
    rules: list[AutoRule] = []
    for i, raw in enumerate(as_list(doc.get("auto_approve"))):
        r = as_map(raw)
        name_i = r.get("name")
        if not isinstance(name_i, str) or not name_i or ":" in name_i:
            raise ApprovalError([f"auto_approve[{i}]: name is required and must not contain ':'"])
        rk = frozenset(str(k) for k in as_list(r.get("kinds")))
        if not rk or not rk <= frozenset(ENTRY_KINDS) | CITED_KINDS:  # never priorities
            raise ApprovalError([f"auto_approve[{i}]: kinds must be a non-empty list of entry kinds"])
        if "fact_overrides" in rk:
            raise ApprovalError([f"auto_approve[{i}]: fact_overrides are always approved by a person"])
        if "net_signals" in rk:
            raise ApprovalError([f"auto_approve[{i}]: net_signals are always approved by a person"])
        by = frozenset(str(b) for b in as_list(r.get("by")))
        if not by or "human" in by:
            raise ApprovalError([f"auto_approve[{i}]: by must name machine provenance (ai, auto, skill)"])
        cited = r.get("require_verified_citation", False)
        tighten = r.get("tighten_only", True)
        if not isinstance(cited, bool) or not isinstance(tighten, bool):
            raise ApprovalError(
                [f"auto_approve[{i}]: require_verified_citation and tighten_only are booleans"]
            )
        if rk & CITED_KINDS and not cited:
            raise ApprovalError([f"auto_approve[{i}]: limits and constraints need require_verified_citation"])
        rules.append(
            AutoRule(
                name_i,
                rk,
                by,
                bool(r.get("require_evidence", True)),
                frozenset(str(x) for x in as_list(r.get("rules"))),
                cited,
                tighten,
            )
        )
    names = [r.name for r in rules]
    if len(set(names)) != len(names):
        raise ApprovalError(["auto_approve rule names must be unique"])
    return Policy(name, kinds, tuple(rules))


def policy_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- the agent guard


def is_human(name: str) -> bool:
    """A name an approval may be recorded under: not blank, not a tool or policy label."""
    low = name.strip().lower()
    return bool(low) and not low.startswith("policy:") and _MACHINE_NAME.match(low) is None


def verify_agent_change(
    old: Mapping[str, Any], new: Mapping[str, Any], policy: Policy = BUILTIN_NONE
) -> list[str]:
    """Reasons ``new`` is not an allowed result of an agent editing ``old``; empty when it is allowed.

    Allowed: adding proposed entries (of kinds the policy lets agents propose), replacing or withdrawing
    entries that are proposed in ``old``, adding component aliases, ``x-`` extension keys. Nothing else.
    """
    reasons: list[str] = []
    old_e, new_e = entries_by_ref(old), entries_by_ref(new)
    for ref, e in old_e.items():
        status = status_of(e.entry)
        if status in ("approved", "rejected"):
            n = new_e.get(ref)
            if n is None:
                reasons.append(f"{ref} is {status} and was removed")
            elif not equal_docs(e.entry, n.entry):
                reasons.append(f"{ref} is {status} and was changed")
    for ref, n in new_e.items():
        before = old_e.get(ref)
        if status_of(n.entry) == "approved" and (before is None or status_of(before.entry) != "approved"):
            reasons.append(f"{ref} is marked approved; only a person or the owner's policy approves")
        if before is None or not equal_docs(before.entry, n.entry):
            if status_of(n.entry) == "rejected" or "reject" in n.entry:
                reasons.append(f"{ref} carries a rejection; only a person rejects")
            if dict(n.entry) != without_citation_checks(n.entry):
                reasons.append(f"{ref} marks a citation checked; only a person checks")
            if not agent_may_propose(n.kind, policy):
                reasons.append(f"{ref}: agents may not propose {n.kind} entries")
        prov = as_map(n.entry.get("provenance"))
        if any(k in prov for k in ("approved_by", "approved_at")) and (
            before is None or not equal_docs(before.entry, n.entry)
        ):
            reasons.append(f"{ref} carries an approval stamp the agent cannot write")
    for section in HUMAN_ONLY_SECTIONS:
        if section in old or section in new:
            if section == "project" and "project" not in old:
                # a new file starts with the proposer's project name, nothing else (no fetch opt-in)
                if "documents" in as_map(new.get("project")):
                    reasons.append("project.documents is not agent-writable")
                continue
            if not equal_docs(old.get(section), new.get(section)):
                reasons.append(f"{section} is not agent-writable")
    reasons.extend(_priorities_reasons(old, new, policy))
    old_c, new_c = as_map(old.get("components")), as_map(new.get("components"))
    for name in sorted(old_c):
        if name not in new_c:
            reasons.append(f"components.{name} was removed")
        elif not equal_docs(old_c[name], new_c[name]):
            reasons.append(f"components.{name} was re-pointed; an existing alias is never changed")
    if old.get("schema") != new.get("schema") and "schema" in old:
        reasons.append("schema marker changed")
    return sorted(set(reasons))


def _priorities_reasons(old: Mapping[str, Any], new: Mapping[str, Any], policy: Policy) -> list[str]:
    if equal_docs(old.get(PRIORITIES), new.get(PRIORITIES)):
        return []
    if priorities_status(old) not in ("", "proposed"):
        return ["priorities are approved and cannot be changed by an agent"]
    if priorities_status(new) == "":
        return []  # withdrawing proposed priorities
    out: list[str] = []
    if priorities_status(new) != "proposed":
        out.append("priorities are marked approved; only a person approves")
    if not agent_may_propose(PRIORITIES, policy):
        out.append("agents may not propose priorities")
    if any(
        k in as_map(as_map(new.get(PRIORITIES)).get("provenance")) for k in ("approved_by", "approved_at")
    ):
        out.append("priorities carry an approval stamp the agent cannot write")
    return out


def apply_agent_change(
    old: Mapping[str, Any], new: Mapping[str, Any], policy: Policy = BUILTIN_NONE
) -> dict[str, Any]:
    """Return ``new`` if an agent may turn ``old`` into it, else raise ``ApprovalError``.

    The MCP layer and the merge both install agent results through this function, so there is one path
    and it has no way to alter an approved entry.
    """
    reasons = verify_agent_change(old, new, policy)
    if reasons:
        raise ApprovalError(reasons)
    return copy.deepcopy(dict(new))


# --------------------------------------------------------------------------- approving


@dataclass(frozen=True, slots=True)
class Approval:
    ref: str
    approved_by: str
    entry_hash: str
    checks: tuple[Mapping[str, Any], ...] = ()
    """Citation checks made for the approval (``CitationCheck.as_log()`` rows); empty when none were run."""
    action: str = "approve"
    """What the person did; ``approved_by`` names who, whatever the action."""


LogAction = Approval
"""One line to add to the approval log."""


def approve(
    doc: Mapping[str, Any],
    refs: Sequence[str],
    *,
    by: str,
    at: str,
    blocked: Collection[str] = (),
    checks: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[dict[str, Any], list[Approval]]:
    """Mark the proposed entries ``refs`` approved by the person ``by`` at ``at``.

    Refuses (``ApprovalError``, nothing changes) when ``by`` is not a person, a ref names no entry, or an
    entry is in ``blocked`` (it has error findings). Already approved entries are left alone.
    """
    if not is_human(by):
        raise ApprovalError([f"{by!r} cannot approve: only a person's name is accepted"])
    return _stamp(doc, [(r, by) for r in refs], at, blocked, checks)


def approve_by_policy(
    doc: Mapping[str, Any],
    policy: Policy,
    *,
    at: str,
    clean: Collection[str],
    cited_ok: Collection[str] = (),
    checks: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[dict[str, Any], list[Approval]]:
    """Approve every proposed entry an auto-approval rule of ``policy`` covers.

    ``clean`` lists the refs without any error or warning finding; only those qualify. A rule that requires
    verified citations also needs the ref in ``cited_ok`` (the caller checks the citations against the
    document store; see ``copperlint.intent.evidence.cited_ok``). With the builtin policy nothing is approved.
    """
    picks: list[tuple[str, str]] = []
    for ref, e in entries_by_ref(doc).items():
        if status_of(e.entry) != "proposed" or ref not in clean:
            continue
        # a fact override, a net signal record and a HARD case allowed or required are a person's decision,
        # whatever the policy
        if e.kind in ("fact_overrides", "net_signals") or (
            e.kind == "limits" and ("allowance" in e.entry or e.entry.get("param") in ("allow", "required"))
        ):
            continue
        prov = as_map(e.entry.get("provenance"))
        for rule in policy.auto:
            if e.kind not in rule.kinds or provenance_by(e.entry) not in rule.by:
                continue
            if rule.require_evidence and not str(prov.get("evidence", "")).strip():
                continue
            if rule.rules and str(e.entry.get("rule", "")) not in rule.rules:
                continue
            if rule.require_verified_citation and ref not in cited_ok:
                continue
            picks.append((ref, f"policy:{rule.name}"))
            break
    return _stamp(doc, picks, at, (), checks)


def _stamp(
    doc: Mapping[str, Any],
    picks: Sequence[tuple[str, str]],
    at: str,
    blocked: Collection[str],
    checks: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> tuple[dict[str, Any], list[Approval]]:
    out = copy.deepcopy(dict(doc))
    index = entries_by_ref(out)
    reasons: list[str] = []
    done: list[Approval] = []
    for ref, who in picks:
        if ref == PRIORITIES:
            if priorities_status(out) == "":
                reasons.append(f"no entry {ref}")
            elif ref in blocked:
                reasons.append(f"{ref} has errors; fix them before approving")
            elif priorities_status(out) == "proposed":
                section = cast("dict[str, Any]", out[PRIORITIES])
                section["status"] = "approved"
                prov = section.setdefault("provenance", {})
                prov["approved_by"] = who
                prov["approved_at"] = at
                done.append(Approval(ref, who, approved_entry_hash(section)))
            continue
        e = index.get(ref)
        if e is None:
            reasons.append(f"no entry {ref}")
            continue
        if ref in blocked:
            reasons.append(f"{ref} has errors; fix them before approving")
            continue
        if status_of(e.entry) == "approved":
            continue
        if status_of(e.entry) != "proposed":
            reasons.append(f"{ref} is {status_of(e.entry) or 'without status'}, not proposed")
            continue
        entry = cast("dict[str, Any]", e.entry)
        entry["status"] = "approved"
        prov = entry.setdefault("provenance", {})
        prov["approved_by"] = who
        prov["approved_at"] = at
        done.append(Approval(ref, who, approved_entry_hash(entry), tuple((checks or {}).get(ref, ()))))
    if reasons:
        raise ApprovalError(reasons)
    return out, done


# --------------------------------------------------------------------------- rejecting, editing, revoking


def _need_person(by: str, what: str) -> None:
    if not is_human(by):
        raise ApprovalError([f"{by!r} cannot {what}: only a person's name is accepted"])


def _picked(doc: Mapping[str, Any], refs: Sequence[str], status: str) -> list[tuple[str, dict[str, Any]]]:
    """``(ref, entry)`` of the rejectable entries ``refs`` of ``doc``, each with ``status``."""
    index = entries_by_ref(doc)
    out: list[tuple[str, dict[str, Any]]] = []
    reasons: list[str] = []
    for ref in dict.fromkeys(refs):
        e = index.get(ref)
        if ref == PRIORITIES or ref in SINGLETON_KINDS:
            reasons.append(f"{ref} cannot be rejected; edit or delete it")
        elif e is None or e.kind not in REJECTABLE_KINDS:
            reasons.append(f"no entry {ref}")
        elif status_of(e.entry) != status:
            reasons.append(f"{ref} is {status_of(e.entry) or 'without status'}, not {status}")
        else:
            out.append((ref, cast("dict[str, Any]", e.entry)))
    if reasons:
        raise ApprovalError(reasons)
    return out


def _rejection(by: str, at: str, reason: str, text: str | None) -> dict[str, Any]:
    if reason not in REJECT_REASONS:
        raise ApprovalError([f"reason must be one of {', '.join(REJECT_REASONS)}"])
    words = (text or "").strip()
    if reason == "text" and not words:
        raise ApprovalError(["reason text needs a text"])
    if len(words) > MAX_REJECT_TEXT:
        raise ApprovalError([f"the text is longer than {MAX_REJECT_TEXT} characters"])
    return {"by": by, "at": at, "reason": reason, **({"text": words} if words else {})}


def reject(
    doc: Mapping[str, Any],
    refs: Sequence[str],
    *,
    by: str,
    at: str,
    reason: str,
    text: str | None = None,
) -> tuple[dict[str, Any], list[LogAction]]:
    """Reject the proposed entries ``refs`` as the person ``by``."""
    _need_person(by, "reject")
    record = _rejection(by, at, reason, text)
    out = copy.deepcopy(dict(doc))
    done: list[LogAction] = []
    for ref, entry in _picked(out, refs, "proposed"):
        entry["status"] = "rejected"
        entry["reject"] = dict(record)
        done.append(Approval(ref, by, content_hash(entry), action="reject"))
    return out, done


def unreject(
    doc: Mapping[str, Any], refs: Sequence[str], *, by: str, at: str
) -> tuple[dict[str, Any], list[LogAction]]:
    """Turn the rejected entries ``refs`` back into proposals. ``at`` is the time the caller logs with the
    actions."""
    _need_person(by, "un-reject")
    out = copy.deepcopy(dict(doc))
    done: list[LogAction] = []
    for ref, entry in _picked(out, refs, "rejected"):
        entry["status"] = "proposed"
        entry.pop("reject", None)
        done.append(Approval(ref, by, content_hash(entry), action="unreject"))
    return out, done


def revoke(
    doc: Mapping[str, Any], refs: Sequence[str], *, by: str, at: str
) -> tuple[dict[str, Any], list[LogAction]]:
    """Turn entries the policy approved back into proposals. A person's approval is not revoked."""
    _need_person(by, "revoke")
    out = copy.deepcopy(dict(doc))
    index = entries_by_ref(out)
    reasons: list[str] = []
    done: list[LogAction] = []
    for ref in dict.fromkeys(refs):
        e = index.get(ref)
        prov = as_map(e.entry.get("provenance") if e else None)
        if e is None:
            reasons.append(f"no entry {ref}")
        elif status_of(e.entry) != "approved" or not str(prov.get("approved_by", "")).startswith("policy:"):
            reasons.append(f"{ref} was not approved by the policy")
        else:
            entry = cast("dict[str, Any]", e.entry)
            entry["status"] = "proposed"
            for k in ("approved_by", "approved_at"):
                cast("dict[str, Any]", entry["provenance"]).pop(k, None)
            done.append(Approval(ref, by, content_hash(entry), action="revoke"))
    if reasons:
        raise ApprovalError(reasons)
    return out, done


def edit_approve(
    doc: Mapping[str, Any], ref: str, changes: Mapping[str, Any], *, by: str, at: str
) -> tuple[dict[str, Any], str, list[LogAction]]:
    """Approve an edited copy of the proposed entry ``ref`` as the person's own entry ``<id>_h`` and reject
    the proposal (``edited``). ``changes`` sets content fields (``None`` removes one). Returns the new
    document, the new entry's ref and the log actions."""
    from copperlint.intent.lint import schema_findings

    _need_person(by, "approve")
    out = copy.deepcopy(dict(doc))
    ((_, old),) = _picked(out, [ref], "proposed")
    kind = entries_by_ref(out)[ref].kind
    if kind == RULES_KIND:
        raise ApprovalError([f"{ref} has no id to copy under; reject it and write the value"])
    fixed = sorted(set(changes) & set(_NOT_CONTENT))
    if fixed or not changes:
        named = f": not {', '.join(fixed)}" if fixed else ""
        raise ApprovalError([f"changes must set content fields{named}"])
    new = without_citation_checks(old)
    for k, v in changes.items():
        if v is None:
            new.pop(k, None)
        else:
            new[k] = copy.deepcopy(v)
    if set(changes) & {"on", "a", "b", "component", "components", "net"}:
        new.pop("bound", None)  # it names the parts of the proposal
    taken = {str(as_map(e).get("id")) for e in as_list(out[kind])}
    new_id = f"{old['id']}_h"
    if new_id in taken:
        new_id = fresh_name(taken, new_id)
    new["id"] = new_id
    new["status"] = "approved"
    new["provenance"] = {"by": HUMAN, "source": by, "at": at, "approved_by": by, "approved_at": at}
    new_ref = f"{kind}/{new_id}"
    old["status"] = "rejected"
    old["reject"] = {"by": by, "at": at, "reason": "edited", "superseded_by": new_ref}
    cast("list[Any]", out[kind]).append(new)
    problems = schema_findings(out)
    if problems:
        raise ApprovalError([f"{f.path}: {f.message}" for f in problems])
    actions = [
        Approval(new_ref, by, approved_entry_hash(new), action="edit_approve"),
        Approval(ref, by, content_hash(old), action="reject"),
    ]
    return out, new_ref, actions


_APPROVING: Final = frozenset({"approve", "waive", "part_constraint", "allow", "edit_approve"})
_UNDOABLE: Final = frozenset({"waive", "part_constraint"})


class UndoRefused(ApprovalError):
    """An undo the guard refuses; ``code`` is ``entry_changed`` or ``replaced_entry``."""

    def __init__(self, code: str, reasons: Sequence[str]) -> None:
        super().__init__(reasons)
        self.code = code


def _named(records: Sequence[Mapping[str, Any]], ref: str) -> list[Mapping[str, Any]]:
    return [r for r in records if r.get("entry") == ref and r.get("action", "approve") != "cite_check"]


def undo_entries(
    doc: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    refs: Sequence[str],
    *,
    by: str,
    answered_by: str,
) -> tuple[dict[str, Any], list[LogAction], list[str]]:
    """Take back exactly the entries one capture answer wrote: ``(doc, actions, gone)``.

    Each ref still in ``doc`` must be unchanged since the click: approved, written by a person, approved by
    ``answered_by``, its last log record a ``waive`` / ``part_constraint`` by the same name whose hash is the
    entry's hash now. The record before that one must not approve (the click would have replaced an older
    approved entry of the same id). A ref no longer in the file goes to ``gone``. All or nothing: a refusal
    raises ``UndoRefused`` and nothing changes. Not for agents: ``by`` must be a person."""
    _need_person(by, "undo")
    out = copy.deepcopy(dict(doc))
    index = entries_by_ref(out)
    changed: list[str] = []
    replaced: list[str] = []
    done: list[LogAction] = []
    gone: list[str] = []
    finished: list[str] = []  # logged as undone already; only the file still holds them
    for ref in dict.fromkeys(refs):
        e = index.get(ref)
        if e is None:
            gone.append(ref)
            continue
        named = _named(records, ref)
        if len(named) >= 2 and named[-1].get("action") == "undo" and named[-1].get("approved_by") == by:
            # a crash after the log line and before the file write: the undo is logged, the entry is still
            # there. Finish the removal when the entry is still what the click wrote; log nothing again.
            named = named[:-1]
            resume = named[-1].get("entry_hash") == approved_entry_hash(e.entry)
        else:
            resume = False
        last: Mapping[str, Any] = named[-1] if named else {}
        prov = as_map(e.entry.get("provenance"))
        if (
            status_of(e.entry) != "approved"
            or provenance_by(e.entry) != HUMAN
            or prov.get("approved_by") != answered_by
            or last.get("action", "approve") not in _UNDOABLE
            or last.get("approved_by") != answered_by
            or last.get("entry_hash") != approved_entry_hash(e.entry)
        ):
            changed.append(f"{ref} changed since it was written")
            continue
        if len(named) > 1 and named[-2].get("action", "approve") in _APPROVING:
            replaced.append(f"{ref} replaced an approved entry of the same id")
            continue
        if resume:
            finished.append(ref)
        else:
            done.append(Approval(ref, by, approved_entry_hash(e.entry), action="undo"))
    if changed:
        raise UndoRefused("entry_changed", changed)
    if replaced:
        raise UndoRefused("replaced_entry", replaced)
    for ref in [a.ref for a in done] + finished:
        kind, _, eid = ref.partition("/")
        out[kind] = [x for x in as_list(out.get(kind)) if as_map(x).get("id") != eid]
    return out, done, gone


# --------------------------------------------------------------------------- the log


def _record_hash(rec: Mapping[str, Any]) -> str:
    body = {k: v for k, v in rec.items() if k != "hash"}
    return (
        "sha256:"
        + hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    )


def log_records(
    prev: str, seq: int, approvals: Sequence[Approval], at: str, checks_version: str | None = None
) -> list[dict[str, Any]]:
    """Log lines for ``approvals``, chained after the record whose hash is ``prev`` (``GENESIS`` for none).

    An approval that carries citation checks logs them (``checks``) with ``checks_version`` (the copperlint
    version and the text extractor); records without checks are unchanged."""
    out: list[dict[str, Any]] = []
    for i, a in enumerate(approvals):
        rec: dict[str, Any] = {
            "schema": LOG_SCHEMA,
            "seq": seq + i,
            "at": at,
            "approved_by": a.approved_by,
            "entry": a.ref,
            "entry_hash": a.entry_hash,
            "prev": prev,
        }
        if a.action != "approve":
            rec["action"] = a.action
        if a.checks:
            rec["checks"] = [dict(c) for c in a.checks]
            rec["checks_version"] = checks_version or ""
        rec["hash"] = _record_hash(rec)
        prev = rec["hash"]
        out.append(rec)
    return out


def format_log_line(rec: Mapping[str, Any]) -> str:
    return json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n"


def parse_log(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ApprovalError([f"approval log line {n} is not JSON: {exc.msg}"]) from exc
        if not isinstance(rec, dict):
            raise ApprovalError([f"approval log line {n} is not an object"])
        out.append(cast("dict[str, Any]", rec))
    return out


def verify_log(records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Problems with the chain: gaps, a changed record, a record inserted or dropped."""
    problems: list[str] = []
    prev = GENESIS
    for i, r in enumerate(records):
        if r.get("seq") != i:
            problems.append(f"record {i}: sequence number is {r.get('seq')!r}")
        if r.get("prev") != prev:
            problems.append(f"record {i}: does not follow the previous record")
        if r.get("hash") != _record_hash(r):
            problems.append(f"record {i}: content does not match its hash")
        prev = str(r.get("hash"))
    return problems


def log_tail(records: Sequence[Mapping[str, Any]]) -> tuple[str, int]:
    """``(hash of the last record, next sequence number)``."""
    if not records:
        return GENESIS, 0
    return str(records[-1].get("hash")), len(records)


def check_log(doc: Mapping[str, Any], records: Sequence[Mapping[str, Any]]) -> list[Finding]:
    """Findings from comparing the document with its approval log (the I-2 audit)."""
    out = [Finding("error", "approval-log-broken", "approval log", p) for p in verify_log(records)]
    last: dict[str, Mapping[str, Any]] = {}
    for r in records:
        action = r.get("action", "approve")
        if action == "cite_check":
            continue  # changes nothing that was approved
        if action in _ENDS_APPROVAL:
            last.pop(str(r.get("entry")), None)
        else:
            last[str(r.get("entry"))] = r
    approved = {
        ref: (e.path, e.entry) for ref, e in entries_by_ref(doc).items() if status_of(e.entry) == "approved"
    }
    if priorities_status(doc) == "approved" and "status" in as_map(doc.get(PRIORITIES)):
        approved[PRIORITIES] = (PRIORITIES, as_map(doc.get(PRIORITIES)))
    for ref, (path, entry) in approved.items():
        rec = last.get(ref)
        if rec is None:
            out.append(
                Finding(
                    "info", "approved-unlogged", path, f"{ref} is approved but not in the approval log", ref
                )
            )
        elif rec.get("entry_hash") != approved_entry_hash(entry):
            out.append(
                Finding("error", "approved-entry-modified", path, f"{ref} changed after it was approved", ref)
            )
    return out
