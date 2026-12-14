"""The window's review actions on the intent file: edit then approve, reject and un-reject, revoke, citation
checks, rule priorities and the approval policy. All are refused to the daemon's bearer token."""

from __future__ import annotations

import json
from typing import Any

import pytest

from copperlint.intent.approval import check_log, parse_log, policy_hash
from copperlint.intent.lint import dumps_intent, loads_intent

from .test_window_tools import PLAN, Window, win

__all__ = ["win"]

WHO = "A. Designer"
ROUTES = (
    ("/intent/edit-approve", {"ref": "groups/SENSE", "changes": {"components": ["C1"]}}),
    ("/intent/reject", {"refs": ["groups/SENSE"], "reason": "wrong"}),
    ("/intent/unreject", {"refs": ["groups/SENSE"]}),
    ("/intent/revoke", {"refs": ["groups/SENSE"]}),
    ("/intent/cite-check", {"ref": "groups/SENSE", "index": 0, "checked": True}),
    ("/intent/priorities", {"rules": {"HPWL": "off"}}),
    ("/intent/policy", {"text": ""}),
)


def _doc(win: Window) -> dict[str, Any]:
    return loads_intent(win.intent.read_text(encoding="utf-8"))


def _log(win: Window) -> list[dict[str, Any]]:
    return parse_log(win.intent.with_suffix(".approvals.jsonl").read_text(encoding="utf-8"))


def _rows(win: Window) -> dict[str, Any]:
    return {e["ref"]: e for e in win.get("/intent/review").json()["entries"]}


def _plan(win: Window) -> None:
    assert win.post("/intent/merge", {"text": PLAN, "write": True}).status == 200


@pytest.mark.parametrize(("path", "body"), ROUTES)
def test_review_actions_refuse_the_token(win: Window, path: str, body: dict[str, Any]) -> None:
    _plan(win)
    before = win.intent.read_bytes()
    r = win.agent_post(path, {**body, "by": WHO})
    assert r.status == 403 and r.json()["error"]["code"] == "forbidden"
    assert win.intent.read_bytes() == before


@pytest.mark.parametrize("path", ["/intent/priorities", "/intent/policy"])
def test_review_reads_refuse_the_token(win: Window, path: str) -> None:
    assert win.run.request("GET", win.url(path)).status == 403


@pytest.mark.parametrize(("path", "body"), ROUTES)
def test_review_actions_need_a_persons_name(win: Window, path: str, body: dict[str, Any]) -> None:
    _plan(win)
    assert win.post(path, {**body, "by": "claude"}).status == 400


def test_reject_and_unreject(win: Window) -> None:
    _plan(win)
    r = win.post("/intent/reject", {"refs": ["groups/SENSE"], "reason": "text", "text": "not so", "by": WHO})
    assert r.status == 200, r.body
    row = _rows(win)["groups/SENSE"]
    assert row["status"] == "rejected" and row["reject"]["text"] == "not so"
    assert win.post("/intent/unreject", {"refs": ["groups/SENSE"], "by": WHO}).status == 200
    assert _rows(win)["groups/SENSE"]["status"] == "proposed"
    assert [x.get("action") for x in _log(win)] == ["reject", "unreject"]


def test_edit_then_approve_makes_the_persons_entry(win: Window) -> None:
    _plan(win)
    body = {"ref": "groups/SENSE", "changes": {"components": ["C1"]}, "by": WHO}
    r = win.post("/intent/edit-approve", body)
    assert r.status == 200, r.body
    groups = {g["id"]: g for g in _doc(win)["groups"]}
    assert groups["SENSE_h"]["status"] == "approved" and groups["SENSE_h"]["components"] == ["C1"]
    assert groups["SENSE_h"]["provenance"]["by"] == "human"
    assert groups["SENSE"]["reject"]["superseded_by"] == "groups/SENSE_h"
    assert [x.get("action") for x in _log(win)] == ["edit_approve", "reject"]
    assert not [f for f in check_log(_doc(win), _log(win)) if f.severity == "error"]


def test_an_edit_with_errors_writes_nothing(win: Window) -> None:
    _plan(win)
    before = win.intent.read_bytes()
    r = win.post(
        "/intent/edit-approve", {"ref": "groups/SENSE", "changes": {"components": ["C99"]}, "by": WHO}
    )
    assert r.status != 200
    assert win.intent.read_bytes() == before


def test_a_policy_approval_is_revoked(win: Window) -> None:
    _plan(win)
    doc = _doc(win)
    sense = next(g for g in doc["groups"] if g["id"] == "SENSE")
    sense["status"] = "approved"
    sense["provenance"]["approved_by"] = "policy:auto"
    win.intent.write_text(dumps_intent(doc), encoding="utf-8")
    r = win.post("/intent/revoke", {"refs": ["groups/SENSE"], "by": WHO})
    assert r.status == 200, r.body
    assert _rows(win)["groups/SENSE"]["status"] == "proposed"
    assert _log(win)[-1]["action"] == "revoke"


def test_a_citation_check_is_recorded_and_keeps_the_log_clean(win: Window) -> None:
    _plan(win)
    doc = _doc(win)
    sense = next(g for g in doc["groups"] if g["id"] == "SENSE")
    sense["citations"] = [{"ref_text": "app note", "quote": "keep these capacitors close"}]
    win.intent.write_text(dumps_intent(doc), encoding="utf-8")
    assert win.post("/intent/approve", {"refs": ["groups/SENSE"], "by": WHO}).status == 200
    body = {"ref": "groups/SENSE", "index": 0, "checked": True, "by": WHO}
    assert win.post("/intent/cite-check", body).status == 200
    assert _rows(win)["groups/SENSE"]["citations"][0]["checked_by"] == WHO
    assert not [f for f in check_log(_doc(win), _log(win)) if f.severity == "error"]
    assert win.post("/intent/cite-check", {**body, "index": 1}).status == 400


def test_priorities_turn_a_rule_off_in_the_report(win: Window) -> None:
    rules = win.get("/intent/priorities").json()["rules"]
    assert {r["id"] for r in rules} >= {"HPWL"}
    r = win.post("/intent/priorities", {"rules": {"HPWL": "off"}, "by": WHO})
    assert r.status == 200, r.body
    assert _doc(win)["priorities"]["status"] == "approved"
    report = json.loads(win.get("/report.json").body)
    assert report["body"]["ruleset"]["rules"]["HPWL"]["status"] != "ran"
    assert win.post("/intent/priorities", {"rules": {"NOPE": "off"}, "by": WHO}).status == 400


def test_the_policy_is_saved_beside_the_intent(win: Window) -> None:
    good = (
        "schema: copperlint/approval-policy@0\n"
        "auto_approve:\n  - {name: groups-auto, kinds: [groups], by: [ai]}\n"
    )
    r = win.post("/intent/policy", {"text": good, "by": WHO})
    assert r.status == 200, r.body
    assert _doc(win)["approval_policy"] == {"ref": "approval-policy.yaml", "hash": policy_hash(good)}
    view = win.get("/intent/policy").json()
    assert view["text"] == good and view["problem"] == ""
    bad = good.replace("kinds: [groups]", "kinds: [fact_overrides]")
    assert win.post("/intent/policy", {"text": bad, "by": WHO}).status != 200
    assert win.post("/intent/policy", {"text": "", "by": WHO}).status == 200
    assert "approval_policy" not in _doc(win)
