"""propose-merge: approved entries untouched, dedup by resolved identity, idempotence, the diff."""

from __future__ import annotations

from typing import Any

from hypothesis import given
from hypothesis import strategies as st
from intent_support import SYM, board, clone, doc, entry

from copperlint.intent.approval import approve, verify_agent_change
from copperlint.intent.entries import entries_by_ref
from copperlint.intent.lint import CheckContext, check, has_errors
from copperlint.intent.merge import diff_docs, merge_proposal, render_diff

STATIC, PLACEMENT = board()


def draft() -> dict[str, Any]:
    return {
        "schema": "copperlint/intent@0",
        "project": {"name": "draft-name"},
        "components": {
            "U1": {"sym_path": SYM[1], "ref": "U1"},  # same part as base alias U_MCU
            "C2": {"sym_path": SYM[5], "ref": "C2"},  # new part
            "J_IN": {"sym_path": SYM[6], "ref": "R9"},  # name clash with a different part
        },
        "groups": [
            entry(
                "MINED_G", components=["U1", "C2"], lead="U1", provenance={"by": "auto", "source": "miner"}
            ),
            entry("G1", components=["U1", "C2"]),  # id clash with a proposed base entry, new content
        ],
        "anchors": [
            entry("A_J1", component="J_IN", edge="E"),  # id clash with an APPROVED base entry
            entry("A_NEW", component="C2", edge="N"),
        ],
        "diff_pairs": [entry("DUP", p="USB_N", n="USB_P")],  # same pair as base DP_USB, other spelling
        "priorities": {"rules": {"PROX-DECAP": "P1"}, "provenance": {"by": "ai"}},
        "attestations": [],
    }


def test_merge_adds_updates_dedups_and_refuses() -> None:
    base = doc()
    res = merge_proposal(base, draft())
    assert "groups/MINED_G" in res.added and "anchors/A_NEW" in res.added
    assert res.updated == ["groups/G1"]  # still proposed in base: replaced
    assert [r for r, _ in res.refused] == ["anchors/A_J1"]  # approved: never touched
    assert any(d.startswith("diff_pairs/DUP") and "DP_USB" in d for d in res.duplicates)
    assert res.doc["anchors"][0] == base["anchors"][0]
    assert verify_agent_change(base, res.doc) == []


def test_alias_dedup_by_identity_and_name_clash() -> None:
    res = merge_proposal(doc(), draft())
    assert ("U1", "U_MCU") in res.aliases_mapped  # same part, project's alias wins
    assert res.doc["groups"][1]["components"] == ["U_MCU", "C2"]
    assert res.aliases_added == ["C2", "J_IN_2"]  # a different part under a taken name is renamed
    assert res.doc["components"]["J_IN"]["sym_path"] == SYM[4]  # existing alias untouched
    assert res.doc["components"]["J_IN_2"]["sym_path"] == SYM[6]


def test_dedup_with_a_board_sees_through_spelling() -> None:
    base = doc()
    prop = {
        "schema": "copperlint/intent@0",
        "project": {"name": "x"},
        "components": {"C_BYREF": {"ref": "C1"}},  # the base's C_DEC by reference only
        "proximity_rules": [
            entry("OTHER_ID", rule="PROX-DECAP", component="C_BYREF", target={"ref": "U_MCU", "pin": "1"})
        ],
    }
    with_board = merge_proposal(base, prop, static=STATIC)
    assert (
        with_board.added == [] and with_board.duplicates and ("C_BYREF", "C_DEC") in with_board.aliases_mapped
    )
    without = merge_proposal(base, prop)
    assert without.added == ["proximity_rules/OTHER_ID"]  # no board: identity is what the file says


def test_human_sections_and_incoming_approvals_are_not_taken() -> None:
    base = doc()
    prop = draft()
    prop["groups"].append(entry("SNEAKY", "approved", components=["C2"]))
    prop["groups"].append(
        entry("STAMPED", components=["C2"], provenance={"by": "ai", "approved_by": "Ada", "approved_at": "x"})
    )
    res = merge_proposal(base, prop)
    assert "priorities" in res.ignored_sections
    assert "priorities" not in res.doc and res.doc["project"] == base["project"]
    refused = dict(res.refused)
    assert "not proposed" in refused["groups/SNEAKY"] and "approval stamp" in refused["groups/STAMPED"]


def test_merge_into_nothing_starts_a_file_from_the_draft() -> None:
    res = merge_proposal({}, draft())
    assert res.doc["schema"] == "copperlint/intent@0" and res.doc["project"]["name"] == "draft-name"
    assert "groups/MINED_G" in res.added


def test_merge_is_idempotent() -> None:
    once = merge_proposal(doc(), draft())
    twice = merge_proposal(once.doc, draft())
    assert twice.doc == once.doc
    assert not twice.changed and twice.added == [] and twice.updated == []
    boarded = merge_proposal(doc(), draft(), static=STATIC)
    assert merge_proposal(boarded.doc, draft(), static=STATIC).doc == boarded.doc


def test_merge_is_deterministic() -> None:
    a = merge_proposal(doc(), draft())
    b = merge_proposal(clone(doc()), clone(draft()))
    assert a.doc == b.doc and render_diff(diff_docs(doc(), a.doc)) == render_diff(diff_docs(doc(), b.doc))


def test_merged_document_checks_clean_where_the_inputs_were() -> None:
    res = merge_proposal(doc(), draft(), static=STATIC)
    assert not has_errors(check(res.doc, CheckContext(static=STATIC, placement=PLACEMENT)))


def test_approved_entries_survive_any_proposal_after_approval() -> None:
    d, _ = approve(doc(), ["groups/G1"], by="Ada", at="2026-12-07T10:00:00Z")
    res = merge_proposal(d, draft())
    assert res.doc["groups"][0] == d["groups"][0]
    assert ("groups/G1", "an approved entry has this id; propose it under a new id") in res.refused


@given(
    st.lists(st.sampled_from(["groups", "anchors", "partitions", "diff_pairs", "net_classes"]), unique=True)
)
def test_merging_any_subset_never_changes_approved_entries_and_is_idempotent(kinds: list[str]) -> None:
    base, _ = approve(doc(), ["groups/G1", "net_classes/NC_USB"], by="Ada", at="2026-12-07T10:00:00Z")
    prop = {k: v for k, v in draft().items() if k in ("schema", "project", "components", *kinds)}
    once = merge_proposal(base, prop)
    before, after = entries_by_ref(base), entries_by_ref(once.doc)
    for ref, e in before.items():
        if e.entry["status"] == "approved":
            assert after[ref].entry == e.entry
    assert merge_proposal(once.doc, prop).doc == once.doc


def test_diff_lists_added_removed_and_changed_in_a_fixed_order() -> None:
    old = doc()
    new = clone(old)
    new["groups"][0]["components"].append("R_ONE")
    new["anchors"].clear()
    new["partitions"].append(entry("P2", components=["R_ONE"], ground_policy="split_at_boundary"))
    new["components"]["Z"] = {"ref": "Z1"}
    text = render_diff(diff_docs(old, new))
    lines = text.splitlines()
    assert lines[0].startswith("~ groups/G1") and "components" in lines[0]
    assert lines[1].startswith("- anchors/A_J1") and lines[2].startswith("+ partitions/P2")
    assert lines[3].startswith("+ components/Z")
    assert lines[-1] == "2 added, 1 removed, 1 changed"
    assert render_diff(diff_docs(old, old)) == "no differences\n"


def test_diff_shows_a_status_flip() -> None:
    old = doc()
    new, _ = approve(old, ["groups/G1"], by="Ada", at="2026-12-07T10:00:00Z")
    (c,) = diff_docs(old, new)
    assert c.op == "changed" and c.ref == "groups/G1"
    assert '"proposed" -> "approved"' in c.detail and "approved_by" in c.detail


def test_proposed_priorities_merge_only_while_nothing_is_approved() -> None:
    proposed = {"rules": {"PROX-DECAP": "P1"}, "provenance": {"by": "ai"}, "status": "proposed"}
    prop = draft()
    prop["priorities"] = proposed
    res = merge_proposal(doc(), prop)
    assert res.doc["priorities"] == proposed and "priorities" in res.added
    assert "priorities" not in res.ignored_sections
    # an approved priorities section (the owner's, no status) is never replaced
    base = doc()
    base["priorities"] = {"rules": {"HPWL": "P2"}, "provenance": {"by": "human"}}
    res = merge_proposal(base, prop)
    assert res.doc["priorities"] == base["priorities"] and "priorities" in res.ignored_sections
    # a proposal that claims approval is ignored
    prop["priorities"] = {**proposed, "status": "approved"}
    assert "priorities" in merge_proposal(doc(), prop).ignored_sections
