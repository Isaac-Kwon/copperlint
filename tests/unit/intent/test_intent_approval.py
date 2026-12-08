"""Approval policy: who may propose, who may approve, the agent guard and the append-only log."""

from __future__ import annotations

from typing import Any

import pytest
from intent_support import clone, doc, entry

from copperlint.intent.approval import (
    BUILTIN_NONE,
    GENESIS,
    ApprovalError,
    apply_agent_change,
    approve,
    approve_by_policy,
    check_log,
    is_human,
    log_records,
    log_tail,
    parse_log,
    parse_policy,
    verify_agent_change,
    verify_log,
)
from copperlint.intent.entries import entries_by_ref

AT = "2026-12-07T10:00:00Z"


def test_approve_stamps_who_and_when() -> None:
    new, done = approve(doc(), ["groups/G1"], by="Ada Lovelace", at=AT)
    g = new["groups"][0]
    assert g["status"] == "approved"
    assert g["provenance"]["approved_by"] == "Ada Lovelace" and g["provenance"]["approved_at"] == AT
    assert [a.ref for a in done] == ["groups/G1"]
    assert doc()["groups"][0]["status"] == "proposed"  # the input is not mutated


def test_approving_an_approved_entry_is_a_no_op() -> None:
    _, done = approve(doc(), ["anchors/A_J1"], by="Ada", at=AT)
    assert done == []


@pytest.mark.parametrize("name", ["", "  ", "policy:decap", "ai", "Claude Code", "auto", "skill:x", "GPT-5"])
def test_machine_names_cannot_approve(name: str) -> None:
    assert not is_human(name)
    with pytest.raises(ApprovalError):
        approve(doc(), ["groups/G1"], by=name, at=AT)


def test_unknown_entry_and_blocked_entry_refuse_everything() -> None:
    with pytest.raises(ApprovalError) as exc:
        approve(doc(), ["groups/G1", "groups/NOPE"], by="Ada", at=AT)
    assert "no entry groups/NOPE" in exc.value.reasons
    with pytest.raises(ApprovalError):
        approve(doc(), ["groups/G1"], by="Ada", at=AT, blocked={"groups/G1"})


def test_rules_block_and_board_section_have_refs() -> None:
    d = doc()
    d["rules"]["PROX-DECAP"]["status"] = "proposed"
    d["decap"] = {"provenance": {"by": "ai"}, "status": "proposed", "allow_bottom_under_ic": False}
    assert {"rules/PROX-DECAP", "decap"} <= set(entries_by_ref(d))
    new, done = approve(d, ["rules/PROX-DECAP", "decap"], by="Ada", at=AT)
    assert new["rules"]["PROX-DECAP"]["status"] == "approved" and new["decap"]["status"] == "approved"
    assert len(done) == 2


# --------------------------------------------------------------------------- the agent guard


def edits() -> dict[str, Any]:
    """Mutations an agent might attempt on ``doc()``, each as a function from a copy to the new document."""

    def change_approved(d: dict[str, Any]) -> None:
        d["anchors"][0]["edge"] = "E"

    def remove_approved(d: dict[str, Any]) -> None:
        d["anchors"].clear()

    def flip_proposed(d: dict[str, Any]) -> None:
        d["groups"][0]["status"] = "approved"

    def add_approved(d: dict[str, Any]) -> None:
        d["groups"].append(entry("G9", "approved", components=["R_ONE"]))

    def downgrade_approved(d: dict[str, Any]) -> None:
        d["anchors"][0]["status"] = "proposed"

    def edit_approved_rule(d: dict[str, Any]) -> None:
        d["rules"]["PROX-DECAP"]["params"]["max_distance_mm"] = 9.0

    def edit_priorities(d: dict[str, Any]) -> None:
        d["priorities"] = {"rules": {"PROX-DECAP": "P1"}, "provenance": {"by": "ai"}}

    def edit_project(d: dict[str, Any]) -> None:
        d["project"]["name"] = "other"

    def add_attestation(d: dict[str, Any]) -> None:
        d["attestations"] = [{"item": "MANUAL-X", "by": "ai", "at": AT, "state_hash": "x", "verdict": "pass"}]

    def repoint_alias(d: dict[str, Any]) -> None:
        d["components"]["U_MCU"]["sym_path"] = "/ffffffff-0000-0000-0000-000000000000"

    def drop_alias(d: dict[str, Any]) -> None:
        del d["components"]["J_IN"]

    def forge_stamp(d: dict[str, Any]) -> None:
        d["groups"][0]["provenance"]["approved_by"] = "Ada"

    def change_policy(d: dict[str, Any]) -> None:
        d["approval_policy"] = {"ref": "policies/everything.yaml"}

    return {f.__name__: f for f in (
        change_approved, remove_approved, flip_proposed, add_approved, downgrade_approved, edit_approved_rule,
        edit_priorities, edit_project, add_attestation, repoint_alias, drop_alias, forge_stamp, change_policy,
    )}  # fmt: skip


@pytest.mark.parametrize("name", sorted(edits()))
def test_agent_cannot(name: str) -> None:
    old = doc()
    new = clone(old)
    edits()[name](new)
    assert verify_agent_change(old, new)
    with pytest.raises(ApprovalError):
        apply_agent_change(old, new)


def test_agent_can_propose_withdraw_and_add_aliases() -> None:
    old = doc()
    new = clone(old)
    new["groups"].append(entry("G2", components=["R_ONE"]))
    new["groups"][0]["components"].append("R_ONE")  # edit of a proposed entry
    new["partitions"].clear()  # withdraw a proposed entry
    new["components"]["NEW"] = {"ref": "R2"}
    assert verify_agent_change(old, new) == []
    assert apply_agent_change(old, new) == new


def test_agent_starting_a_file_may_set_the_project_name() -> None:
    assert (
        verify_agent_change(
            {"schema": "copperlint/intent@0"}, {"schema": "copperlint/intent@0", "project": {"name": "x"}}
        )
        == []
    )


def test_policy_can_restrict_what_agents_propose() -> None:
    policy = parse_policy("p", {"schema": "copperlint/approval-policy@0", "agent_may_propose": ["groups"]})
    old = doc()
    new = clone(old)
    new["anchors"].append(entry("A2", component="C_DEC", edge="N"))
    assert verify_agent_change(old, new, BUILTIN_NONE) == []
    assert any("may not propose anchors" in r for r in verify_agent_change(old, new, policy))


# --------------------------------------------------------------------------- policy files


def policy(**over: Any) -> Any:
    rule = {"name": "decap-auto", "kinds": ["proximity_rules"], "by": ["auto"], "rules": ["PROX-DECAP"]}
    rule.update(over)
    return parse_policy("p.yaml", {"schema": "copperlint/approval-policy@0", "auto_approve": [rule]})


def auto_doc() -> dict[str, Any]:
    d = doc()
    d["proximity_rules"][0]["provenance"] = {"by": "auto", "evidence": "C1 between VCC and GND"}
    return d


def test_builtin_policy_approves_nothing() -> None:
    d = auto_doc()
    new, done = approve_by_policy(d, BUILTIN_NONE, at=AT, clean=set(entries_by_ref(d)))
    assert done == [] and new == d


def test_auto_approval_needs_matching_evidence_and_clean_entry() -> None:
    d = auto_doc()
    new, done = approve_by_policy(d, policy(), at=AT, clean={"proximity_rules/DECAP1"})
    assert [a.ref for a in done] == ["proximity_rules/DECAP1"]
    assert new["proximity_rules"][0]["provenance"]["approved_by"] == "policy:decap-auto"
    assert approve_by_policy(d, policy(), at=AT, clean=set())[1] == []  # has findings
    d["proximity_rules"][0]["provenance"].pop("evidence")
    assert approve_by_policy(d, policy(), at=AT, clean={"proximity_rules/DECAP1"})[1] == []
    d = auto_doc()
    d["proximity_rules"][0]["provenance"]["by"] = "ai"
    assert approve_by_policy(d, policy(), at=AT, clean={"proximity_rules/DECAP1"})[1] == []
    assert (
        approve_by_policy(auto_doc(), policy(rules=["PROX-OTHER"]), at=AT, clean={"proximity_rules/DECAP1"})[
            1
        ]
        == []
    )
    assert (
        approve_by_policy(auto_doc(), policy(kinds=["groups"]), at=AT, clean={"proximity_rules/DECAP1"})[1]
        == []
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"schema": "copperlint/approval-policy@1"},
        {"schema": "copperlint/approval-policy@0", "surprise": 1},
        {"schema": "copperlint/approval-policy@0", "agent_may_propose": ["nope"]},
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [{"name": "a:b", "kinds": ["groups"], "by": ["ai"]}],
        },
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [{"name": "a", "kinds": ["groups"], "by": ["human"]}],
        },
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [{"name": "a", "kinds": [], "by": ["ai"]}],
        },
    ],
)
def test_bad_policy_files_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ApprovalError):
        parse_policy("p", bad)


# --------------------------------------------------------------------------- the log


def make_log() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    d, done = approve(doc(), ["groups/G1", "partitions/P_DIG"], by="Ada", at=AT)
    return d, log_records(GENESIS, 0, done, AT)


def test_log_chain_verifies_and_continues() -> None:
    d, recs = make_log()
    assert verify_log(recs) == []
    prev, seq = log_tail(recs)
    d2, more = approve(d, ["net_classes/NC_USB"], by="Ada", at=AT)
    recs += log_records(prev, seq, more, AT)
    assert verify_log(recs) == []
    assert all(x.code == "approved-unlogged" for x in check_log(d2, recs))


def test_log_detects_edits_cuts_and_reordering() -> None:
    _, recs = make_log()
    assert verify_log(recs[1:])  # first record dropped
    assert verify_log(recs[:1] + [dict(recs[1], entry="groups/OTHER")])  # edited
    assert verify_log(list(reversed(recs)))  # reordered


def test_log_text_round_trip() -> None:
    from copperlint.intent.approval import format_log_line

    _, recs = make_log()
    assert parse_log("".join(format_log_line(r) for r in recs)) == recs
    with pytest.raises(ApprovalError):
        parse_log("not json\n")


def test_check_log_reports_an_approved_entry_changed_after_approval() -> None:
    d, recs = make_log()
    d["groups"][0]["components"].append("R_ONE")
    f = check_log(d, recs)
    assert [(x.code, x.entry) for x in f if x.code != "approved-unlogged"] == [
        ("approved-entry-modified", "groups/G1")
    ]


def test_check_log_notes_unlogged_approvals_and_tolerates_the_stamp() -> None:
    d, recs = make_log()
    assert [x.code for x in check_log(d, recs[:0])] == [
        "approved-unlogged"
    ] * 4  # G1, P_DIG, A_J1, rules/PROX-DECAP
    d["groups"][0]["provenance"]["approved_by"] = "someone else"  # the stamp is not part of what was approved
    assert all(x.code != "approved-entry-modified" for x in check_log(d, recs))


# --------------------------------------------------------------------------- priorities and the policy file

PROPOSED_PRIORITIES: dict[str, Any] = {
    "rules": {"PROX-DECAP": "P1"},
    "provenance": {"by": "ai", "evidence": "datasheet"},
    "status": "proposed",
}


def test_agent_may_propose_priorities_but_not_approve_or_change_approved_ones() -> None:
    old = doc()
    new = clone(old)
    new["priorities"] = dict(PROPOSED_PRIORITIES)
    assert verify_agent_change(old, new) == []
    approved = clone(new)
    approved["priorities"]["status"] = "approved"
    assert any("approved" in r for r in verify_agent_change(old, approved))
    stamped = clone(new)
    stamped["priorities"]["provenance"]["approved_by"] = "Ada"
    assert any("approval stamp" in r for r in verify_agent_change(old, stamped))
    # proposed priorities may be replaced or withdrawn; approved ones (also without a status) may not
    other = clone(new)
    other["priorities"]["rules"] = {"HPWL": "P3"}
    assert verify_agent_change(new, other) == []
    assert verify_agent_change(new, old) == []
    owner = clone(old)
    owner["priorities"] = {"rules": {"HPWL": "P2"}, "provenance": {"by": "human"}}
    assert verify_agent_change(owner, new) != [] and verify_agent_change(owner, old) != []


def test_policy_can_forbid_priorities_proposals_and_never_auto_approves_them() -> None:
    policy = parse_policy("p", {"schema": "copperlint/approval-policy@0", "agent_may_propose": ["groups"]})
    new = clone(doc())
    new["priorities"] = dict(PROPOSED_PRIORITIES)
    assert any("may not propose priorities" in r for r in verify_agent_change(doc(), new, policy))
    allowed = parse_policy(
        "p", {"schema": "copperlint/approval-policy@0", "agent_may_propose": ["priorities"]}
    )
    assert verify_agent_change(doc(), new, allowed) == []
    with pytest.raises(ApprovalError):
        parse_policy(
            "p",
            {
                "schema": "copperlint/approval-policy@0",
                "auto_approve": [{"name": "a", "kinds": ["priorities"], "by": ["ai"]}],
            },
        )


def test_a_person_approves_proposed_priorities_and_the_log_tracks_them() -> None:
    d = clone(doc())
    d["priorities"] = dict(PROPOSED_PRIORITIES)
    new, done = approve(d, ["priorities"], by="Ada", at=AT)
    assert new["priorities"]["status"] == "approved"
    assert new["priorities"]["provenance"]["approved_by"] == "Ada"
    assert [a.ref for a in done] == ["priorities"]
    recs = log_records(GENESIS, 0, done, AT)
    assert [f.code for f in check_log(new, recs) if f.code != "approved-unlogged"] == []
    new["priorities"]["rules"]["PROX-DECAP"] = "P3"
    assert "approved-entry-modified" in {f.code for f in check_log(new, recs)}
    with pytest.raises(ApprovalError):
        approve(doc(), ["priorities"], by="Ada", at=AT)


def test_proposed_priorities_are_not_used() -> None:
    import copperlint.rules.builtin  # noqa: F401
    from copperlint.rules.registry import REGISTRY
    from copperlint.rules.weights import resolve_priority

    rule = REGISTRY.get("PROX-DECAP")
    default = resolve_priority(rule, {})
    other = "P3" if str(default) != "P3" else "P2"
    intent = {"priorities": {"rules": {"PROX-DECAP": other}, "status": "proposed"}}
    assert resolve_priority(rule, intent) == default
    intent["priorities"]["status"] = "approved"
    assert str(resolve_priority(rule, intent)) == other


def test_policy_schema_matches_the_code() -> None:
    from copperlint.intent.lint import policy_schema_errors

    good = {
        "schema": "copperlint/approval-policy@0",
        "agent_may_propose": ["groups", "priorities"],
        "auto_approve": [{"name": "a", "kinds": ["groups"], "by": ["auto"], "require_evidence": False}],
    }
    assert policy_schema_errors(good) == []
    parse_policy("p", good)
    for bad in (
        {"schema": "copperlint/approval-policy@1"},
        {"schema": "copperlint/approval-policy@0", "surprise": 1},
        {"schema": "copperlint/approval-policy@0", "agent_may_propose": ["nope"]},
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [{"name": "a:b", "kinds": ["groups"], "by": ["ai"]}],
        },
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [{"name": "a", "kinds": ["groups"], "by": ["human"]}],
        },
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [{"name": "a", "kinds": [], "by": ["ai"]}],
        },
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [{"name": "a", "kinds": ["priorities"], "by": ["ai"]}],
        },
        {
            "schema": "copperlint/approval-policy@0",
            "auto_approve": [{"name": "a", "kinds": ["groups"], "by": ["ai"], "x": 1}],
        },
    ):
        assert policy_schema_errors(bad), bad
