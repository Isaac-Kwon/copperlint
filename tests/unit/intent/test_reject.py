"""Rejecting a proposal: what it does to the document, to merges and to agents."""

from __future__ import annotations

from typing import Any

import pytest
from intent_support import board, clone, doc, entry

from copperlint.intent.approval import (
    ApprovalError,
    approve,
    approve_by_policy,
    builtin_policy,
    edit_approve,
    parse_policy,
    reject,
    revoke,
    unreject,
    verify_agent_change,
)
from copperlint.intent.entries import entries_by_ref, priorities_status, without_rejected
from copperlint.intent.lint import CheckContext, check
from copperlint.intent.merge import merge_proposal
from copperlint.pipeline import load_intent
from copperlint.rules.weights import OFF, resolve_priority

AT = "2026-12-14T10:00:00Z"
REF = "groups/G1"


def rejected_doc(reason: str = "wrong", text: str | None = None) -> dict[str, Any]:
    out, _ = reject(doc(), [REF], by="Jane Doe", at=AT, reason=reason, text=text)
    return out


def proposal(**changes: Any) -> dict[str, Any]:
    group = {**clone(doc())["groups"][0], **changes}
    return {"schema": "copperlint/intent@0", "components": doc()["components"], "groups": [group]}


def test_reject_records_who_when_and_why() -> None:
    out, actions = reject(doc(), [REF], by="Jane Doe", at=AT, reason="text", text="not on this board")
    assert entries_by_ref(out)[REF].entry["status"] == "rejected"
    assert entries_by_ref(out)[REF].entry["reject"] == {
        "by": "Jane Doe",
        "at": AT,
        "reason": "text",
        "text": "not on this board",
    }
    assert [(a.ref, a.action, a.approved_by) for a in actions] == [(REF, "reject", "Jane Doe")]
    assert load_intent(out) == without_rejected(out)
    assert REF not in entries_by_ref(load_intent(out))


@pytest.mark.parametrize(
    ("refs", "by", "reason", "text"),
    [
        ([REF], "ai", "wrong", None),
        (["anchors/A_J1"], "Jane Doe", "wrong", None),  # approved
        (["priorities"], "Jane Doe", "wrong", None),
        (["board"], "Jane Doe", "wrong", None),
        (["groups/NOPE"], "Jane Doe", "wrong", None),
        ([REF], "Jane Doe", "because", None),
        ([REF], "Jane Doe", "text", "  "),
        ([REF], "Jane Doe", "text", "x" * 301),
    ],
)
def test_reject_refuses(refs: list[str], by: str, reason: str, text: str | None) -> None:
    with pytest.raises(ApprovalError):
        reject(doc(), refs, by=by, at=AT, reason=reason, text=text)


def test_a_rejected_entry_cannot_be_approved() -> None:
    bad = rejected_doc()
    with pytest.raises(ApprovalError, match="not proposed"):
        approve(bad, [REF], by="Jane Doe", at=AT)
    _, done = approve_by_policy(bad, builtin_policy("none"), at=AT, clean={REF})
    assert done == []


def test_reject_needs_its_record_and_singletons_take_none() -> None:
    d = clone(doc())
    d["groups"][0]["status"] = "rejected"
    codes = {f.code for f in check(d, CheckContext())}
    assert codes == {"schema", "reject-missing"}
    d = clone(doc())
    d["board"] = {"status": "rejected"}
    assert "schema" in {f.code for f in check(d, CheckContext())}
    assert not [f for f in check(rejected_doc(), CheckContext()) if f.severity == "error"]


@pytest.mark.parametrize("changes", [{}, {"provenance": {"by": "ai", "evidence": "another reason"}}])
def test_merge_names_the_rejection(changes: dict[str, Any]) -> None:
    static, _ = board()
    res = merge_proposal(rejected_doc(), proposal(id="G_again", **changes), static=static)
    assert not res.changed
    assert res.refused == [("groups/G_again", "rejected by Jane Doe on 2026-12-14: wrong")]


def test_merge_refuses_the_rejected_id_and_takes_no_rejection() -> None:
    res = merge_proposal(rejected_doc(), proposal(components=["R_ONE", "J_IN"], lead="R_ONE"))
    assert not res.changed and "this id was rejected" in res.refused[0][1]
    res = merge_proposal(doc(), {"groups": [rejected_doc()["groups"][0]]})
    assert not res.changed and res.refused


def test_any_value_on_a_rejected_limit_instance_is_refused() -> None:
    limit = entry("L1", rule="PROX-DECAP", param="max_distance_mm", value=1.5, on={"part": "C_DEC"})
    d = {**clone(doc()), "limits": [limit]}
    d, _ = reject(d, ["limits/L1"], by="Jane Doe", at=AT, reason="not_here")
    res = merge_proposal(d, {"limits": [{**limit, "id": "L2", "value": 9.0}]})
    assert res.refused == [("limits/L2", "rejected by Jane Doe on 2026-12-14: not_here")]


@pytest.mark.parametrize("how", ["remove", "edit", "revive", "stamp_check"])
def test_an_agent_cannot_touch_a_rejected_entry(how: str) -> None:
    old = rejected_doc()
    new = clone(old)
    if how == "remove":
        del new["groups"]
    elif how == "edit":
        new["groups"][0]["lead"] = "C_DEC"
    elif how == "revive":
        new["groups"][0]["status"] = "proposed"
        del new["groups"][0]["reject"]
    else:
        new["groups"][0]["citations"] = [
            {"ref_text": "a book", "quote": "a long enough quote", "checked_by": "Jane", "checked_at": AT}
        ]
    assert verify_agent_change(old, new)


def test_an_agent_cannot_reject_or_mark_a_citation_checked() -> None:
    assert verify_agent_change(doc(), rejected_doc())
    new = clone(doc())
    new["groups"][0]["citations"] = [
        {"ref_text": "a book", "quote": "a long enough quote", "checked_by": "Jane", "checked_at": AT}
    ]
    assert verify_agent_change(doc(), new)


def test_unreject_restores_the_proposal() -> None:
    out, actions = unreject(rejected_doc(), [REF], by="Jane Doe", at=AT)
    assert out == doc()
    assert actions[0].action == "unreject"
    with pytest.raises(ApprovalError):
        unreject(doc(), [REF], by="Jane Doe", at=AT)


def test_edit_approve_makes_the_persons_entry_and_rejects_the_proposal() -> None:
    out, new_ref, actions = edit_approve(doc(), REF, {"lead": "C_DEC"}, by="Jane Doe", at=AT)
    assert new_ref == "groups/G1_h"
    new, old = entries_by_ref(out)[new_ref].entry, entries_by_ref(out)[REF].entry
    assert (new["status"], new["lead"], new["provenance"]["by"]) == ("approved", "C_DEC", "human")
    assert new["provenance"]["approved_by"] == "Jane Doe"
    assert old["status"] == "rejected"
    assert old["reject"] == {"by": "Jane Doe", "at": AT, "reason": "edited", "superseded_by": new_ref}
    assert [a.action for a in actions] == ["edit_approve", "reject"]
    assert verify_agent_change(out, doc())
    again, ref2, _ = edit_approve(
        unreject(out, [REF], by="Jane Doe", at=AT)[0], REF, {"lead": "C_DEC"}, by="J", at=AT
    )
    assert ref2 == "groups/G1_h_2" and new_ref in entries_by_ref(again)


@pytest.mark.parametrize("changes", [{}, {"status": "approved"}, {"id": "X"}, {"nonsense": 1}])
def test_edit_approve_changes_content_only(changes: dict[str, Any]) -> None:
    with pytest.raises(ApprovalError):
        edit_approve(doc(), REF, changes, by="Jane Doe", at=AT)


def test_revoke_only_takes_back_policy_approvals() -> None:
    d = clone(doc())
    d["groups"][0]["status"] = "approved"
    d["groups"][0]["provenance"] |= {"approved_by": "policy:x", "approved_at": AT}
    out, actions = revoke(d, [REF], by="Jane Doe", at=AT)
    assert out == doc() and actions[0].action == "revoke"
    d["groups"][0]["provenance"]["approved_by"] = "Jane Doe"
    with pytest.raises(ApprovalError):
        revoke(d, [REF], by="Jane Doe", at=AT)


def test_no_policy_approves_an_allowance_or_a_fact_override() -> None:
    with pytest.raises(ApprovalError):
        parse_policy(
            "p",
            {
                "schema": "copperlint/approval-policy@0",
                "auto_approve": [{"name": "n", "kinds": ["fact_overrides"], "by": ["ai"]}],
            },
        )
    policy = parse_policy(
        "p",
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [
                {"name": "n", "kinds": ["limits"], "by": ["ai"], "require_verified_citation": True}
            ],
        },
    )
    common = {"rule": "VIA-IN-PAD", "value": True, "on": {"part": "C_DEC"}}
    d = {
        **clone(doc()),
        "limits": [
            entry("A", param="allow", allowance={"basis": "datasheet"}, **common),
            entry("R", param="required", **common),
        ],
    }
    _, done = approve_by_policy(
        d, policy, at=AT, clean={"limits/A", "limits/R"}, cited_ok={"limits/A", "limits/R"}
    )
    assert done == []


@pytest.mark.parametrize("status", ["rejected", "proposed", "junk"])
def test_only_approved_priorities_are_used(status: str) -> None:
    class Soft:
        id, tier, default_priority = "X", "SOFT", "kept"

    intent = {"priorities": {"status": status, "rules": {"X": OFF}}}
    assert resolve_priority(Soft(), intent) == "kept"  # type: ignore[arg-type]
    assert priorities_status(intent) == status
    assert resolve_priority(Soft(), {"priorities": {"rules": {"X": OFF}}}) == OFF  # type: ignore[arg-type]
