"""Undo of the entries one capture answer wrote: pure function, all or nothing, only if unchanged."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from copperlint.intent.approval import (
    Approval,
    ApprovalError,
    UndoRefused,
    check_log,
    log_records,
    log_tail,
    undo_entries,
    verify_log,
)
from copperlint.intent.entries import approved_entry_hash

WHO = "A. Designer"


def _limit(eid: str, value: float = 1.0, by: str = WHO) -> dict[str, Any]:
    return {
        "id": eid,
        "rule": "R",
        "param": "p",
        "value": value,
        "on": {"part": "u1"},
        "provenance": {"by": "human", "source": by, "approved_by": by, "approved_at": "t"},
        "status": "approved",
    }


def _con(eid: str) -> dict[str, Any]:
    return {
        "id": eid,
        "kind": "CON-DIST",
        "provenance": {"by": "human", "source": WHO, "approved_by": WHO, "approved_at": "t"},
        "status": "approved",
    }


def _log(*steps: tuple[str, dict[str, Any], str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ref, entry, action in steps:
        prev, seq = log_tail(out)
        out += log_records(prev, seq, [Approval(ref, WHO, approved_entry_hash(entry), action=action)], "t")
    return out


def _doc(*entries: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "copperlint/intent@0",
        "limits": [e for e in entries if "rule" in e],
        "constraints": [e for e in entries if "kind" in e],
    }


def test_undo_removes_the_entries_and_logs_one_record_each() -> None:
    a, b = _limit("w1"), _con("c1")
    doc = _doc(a, b)
    recs = _log(("limits/w1", a, "waive"), ("constraints/c1", b, "part_constraint"))
    new, actions, gone = undo_entries(
        doc, recs, ["limits/w1", "constraints/c1"], by="B. Other", answered_by=WHO
    )
    assert new["limits"] == [] and new["constraints"] == [] and gone == []
    assert [(x.ref, x.action, x.approved_by, x.entry_hash) for x in actions] == [
        ("limits/w1", "undo", "B. Other", approved_entry_hash(a)),
        ("constraints/c1", "undo", "B. Other", approved_entry_hash(b)),
    ]
    assert doc["limits"] == [a]  # the input is untouched
    prev, seq = log_tail(recs)
    full = recs + log_records(prev, seq, actions, "t2")
    assert verify_log(full) == [] and check_log(new, full) == []


def test_an_entry_changed_since_the_click_refuses_everything() -> None:
    a, b = _limit("w1"), _con("c1")
    recs = _log(("limits/w1", a, "waive"), ("constraints/c1", b, "part_constraint"))
    edited = copy.deepcopy(a)
    edited["value"] = 2.0
    for doc in (_doc(edited, b), _doc(_limit("w1", by="C"), b)):
        with pytest.raises(UndoRefused) as ei:
            undo_entries(doc, recs, ["limits/w1", "constraints/c1"], by=WHO, answered_by=WHO)
        assert ei.value.code == "entry_changed" and "limits/w1" in ei.value.reasons[0]
    with pytest.raises(UndoRefused):  # last record is not the click's
        undo_entries(_doc(a), _log(("limits/w1", a, "approve")), ["limits/w1"], by=WHO, answered_by=WHO)
    with pytest.raises(UndoRefused):  # approved by someone else than the answer's person
        undo_entries(_doc(a), recs, ["limits/w1"], by=WHO, answered_by="Other")


def test_a_click_that_replaced_an_approved_entry_is_refused() -> None:
    old, a = _limit("w1", 0.5), _limit("w1", 1.0)
    recs = _log(("limits/w1", old, "waive"), ("limits/w1", a, "waive"))
    with pytest.raises(UndoRefused) as ei:
        undo_entries(_doc(a), recs, ["limits/w1"], by=WHO, answered_by=WHO)
    assert ei.value.code == "replaced_entry"
    # after an undo or a rejection in between, the older one no longer stands
    recs = _log(("limits/w1", old, "waive"), ("limits/w1", old, "undo"), ("limits/w1", a, "waive"))
    assert undo_entries(_doc(a), recs, ["limits/w1"], by=WHO, answered_by=WHO)[2] == []


def test_missing_refs_go_to_gone_and_a_machine_name_cannot_undo() -> None:
    a = _limit("w1")
    recs = _log(("limits/w1", a, "waive"))
    new, actions, gone = undo_entries(_doc(), recs, ["limits/w1"], by=WHO, answered_by=WHO)
    assert actions == [] and gone == ["limits/w1"] and new == _doc()
    with pytest.raises(ApprovalError):
        undo_entries(_doc(a), recs, ["limits/w1"], by="ai-planner", answered_by=WHO)


def test_an_undo_logged_but_not_written_is_finished_by_a_retry_without_a_second_record() -> None:
    a = _limit("w1")
    first = _log(("limits/w1", a, "waive"))
    _, actions, _ = undo_entries(_doc(a), first, ["limits/w1"], by=WHO, answered_by=WHO)
    prev, seq = log_tail(first)
    crashed = first + log_records(prev, seq, actions, "t2")  # the log has the undo, the file kept the entry
    new, again, gone = undo_entries(_doc(a), crashed, ["limits/w1"], by=WHO, answered_by=WHO)
    assert new["limits"] == [] and again == [] and gone == []
    # an entry changed after the logged undo is still refused
    with pytest.raises(UndoRefused):
        undo_entries(_doc(_limit("w1", value=9.0)), crashed, ["limits/w1"], by=WHO, answered_by=WHO)
