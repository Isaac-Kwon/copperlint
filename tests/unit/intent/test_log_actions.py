"""The approval log's actions, and what the audit compares."""

from __future__ import annotations

from typing import Any

from intent_support import clone, doc

from copperlint.intent.approval import (
    GENESIS,
    Approval,
    approve,
    check_log,
    log_records,
    log_tail,
    reject,
    revoke,
    verify_log,
)
from copperlint.intent.entries import approved_entry_hash, entries_by_ref

AT = "2026-12-14T10:00:00Z"
REF = "groups/G1"


def append(records: list[dict[str, Any]], actions: list[Approval]) -> list[dict[str, Any]]:
    prev, seq = log_tail(records)
    return [*records, *log_records(prev, seq, actions, AT)]


def codes(d: dict[str, Any], records: list[dict[str, Any]]) -> list[str]:
    return sorted(f.code for f in check_log(d, records) if f.entry == REF)


def test_an_approval_record_has_no_action_and_other_actions_name_theirs() -> None:
    approved, done = approve(doc(), [REF], by="Jane Doe", at=AT)
    assert "action" not in log_records(GENESIS, 0, done, AT)[0]
    _, rejected = reject(doc(), [REF], by="Jane Doe", at=AT, reason="later")
    records = append(append([], done), rejected)
    assert records[1]["action"] == "reject" and verify_log(records) == []
    assert codes(approved, records[:1]) == []


def test_revoke_ends_the_comparison() -> None:
    d = clone(doc())
    d["groups"][0]["status"] = "approved"
    d["groups"][0]["provenance"] |= {"approved_by": "policy:x", "approved_at": AT}
    records = append([], [Approval(REF, "policy:x", approved_entry_hash(d["groups"][0]))])
    _, actions = revoke(d, [REF], by="Jane Doe", at=AT)
    records = append(records, actions)
    changed = clone(d)
    changed["groups"][0]["lead"] = "C_DEC"
    assert codes(changed, records) == ["approved-unlogged"]


def test_checking_a_citation_does_not_break_the_audit() -> None:
    d = clone(doc())
    d["groups"][0]["citations"] = [{"ref_text": "a book", "quote": "a long enough quote"}]
    approved, done = approve(d, [REF], by="Jane Doe", at=AT)
    entry = entries_by_ref(approved)[REF].entry
    records = append([], done)
    entry["citations"][0] |= {"checked_by": "Jane Doe", "checked_at": AT}  # type: ignore[index]
    records = append(records, [Approval(REF, "Jane Doe", approved_entry_hash(entry), action="cite_check")])
    assert codes(approved, records) == []
    entry["lead"] = "C_DEC"  # type: ignore[index]
    assert codes(approved, records) == ["approved-entry-modified"]
