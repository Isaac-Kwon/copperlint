"""The window's "what copperlint classified": the view, and a person's corrections of it."""

from __future__ import annotations

import json

from copperlint.intent.lint import loads_intent

from .test_window_tools import Window, win

__all__ = ["win"]  # the fixture


def test_a_correction_is_recorded_applied_and_taken_back(win: Window) -> None:
    before = win.board.read_bytes()
    view = win.get("/facts").json()
    net = next(n for n in view["nets"] if n["kind"] == "ground")
    assert net["evidence"] and all(p["role_evidence"] for p in view["parts"])
    assert view["overrides"] == []

    body = {
        "on": {"net": net["name"]},
        "field": "net_kind",
        "value": "signal",
        "reason": "a sense line",
        "by": "A. Designer",
    }
    r = win.post("/intent/fact-override", body)
    assert r.status == 200, r.body
    ref = r.json()["entry"]
    doc = loads_intent(win.intent.read_text(encoding="utf-8"))
    (entry,) = doc["fact_overrides"]
    assert entry["status"] == "approved" and entry["provenance"]["approved_by"] == "A. Designer"
    after = win.get("/facts").json()
    row = next(n for n in after["nets"] if n["name"] == net["name"])
    assert (row["kind"], row["evidence"]) == ("signal", f"override {ref}")

    # a second correction of the same thing replaces the first
    again = win.post("/intent/fact-override", {**body, "value": "power"})
    assert again.status == 200 and again.json()["entry"] == ref
    assert len(loads_intent(win.intent.read_text(encoding="utf-8"))["fact_overrides"]) == 1

    assert win.post("/intent/fact-override/remove", {"ref": ref, "by": "A. Designer"}).status == 200
    assert "fact_overrides" not in loads_intent(win.intent.read_text(encoding="utf-8"))
    log = win.intent.with_suffix(".approvals.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["action"] for x in log] == ["fact_override", "fact_override", "revoke"]
    assert win.board.read_bytes() == before


def test_corrections_are_a_persons_action_and_checked(win: Window) -> None:
    net = win.get("/facts").json()["nets"][0]["name"]
    body = {"on": {"net": net}, "field": "plane_net", "value": True, "reason": "r", "by": "A. Designer"}
    assert win.agent_post("/intent/fact-override", body).status == 403
    assert win.agent_post("/intent/fact-override/remove", {"ref": "x", "by": "A. Designer"}).status == 403
    for wrong in (
        {"by": "claude"},
        {"reason": " "},
        {"value": "yes"},
        {"field": "pins"},
        {"on": {"net": "no such net"}},
        {"on": {"part": "C1"}},
    ):
        assert win.post("/intent/fact-override", {**body, **wrong}).status == 400, wrong
    assert not win.intent.exists()
