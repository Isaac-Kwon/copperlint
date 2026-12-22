"""What a person decides about one finding or one part, in the window: waive a SOFT finding, allow a HARD
one by specification (two steps, a basis, never by an agent), and constrain a part from its menu. Every entry
is the person's own, approved at once, with a line in the approval log; the board is never written."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from copperlint.daemon.intent_ui import waive_value
from copperlint.intent.lint import loads_intent
from copperlint.rules.params import selector_from_key, selector_keys

from .test_preview_routes import Window, win

__all__ = ["win"]

WHO = "A. Designer"


def _violations(w: Window) -> list[dict[str, Any]]:
    return w.get("/report.json").json()["body"]["violations"]


def _doc(w: Window) -> dict[str, Any]:
    return loads_intent(w.intent.read_text(encoding="utf-8"))


def _log(w: Window) -> list[dict[str, Any]]:
    return [
        json.loads(x)
        for x in w.intent.with_suffix(".approvals.jsonl").read_text(encoding="utf-8").splitlines()
    ]


def _soft_with_keys(w: Window) -> dict[str, Any]:
    return next(
        v
        for v in _violations(w)
        if v["tier"] == "SOFT"
        and (v.get("limit_source") or {}).get("layer") == "default"
        and v["limit_source"].get("keys")
        and v["rule"].startswith("PROX-")
    )


def test_waive_rounds_outward_in_the_params_unit() -> None:
    up = waive_value(2.004, "mm", "mm", "lower")  # an upper bound: the limit goes up
    low = waive_value(2.006, "mm", "mm", "higher")  # a lower bound: it goes down
    assert up == Decimal("2.01") and low == Decimal("2.00")
    assert waive_value(7, "count", "count", "lower") == Decimal("7")
    assert waive_value(12.34, "deg", "deg", "lower") == Decimal("12.4")
    assert waive_value(1.0, "ps", "ps", "lower") is None  # a unit the table lacks
    assert waive_value(1.0, "mm", "mm2", "lower") is None  # the finding is in another unit
    assert waive_value("1", "mm", "mm", "lower") is None


def test_a_waiver_is_the_persons_entry_and_goes_stale_with_the_part(win: Window) -> None:
    board = win.board.read_bytes()
    v = _soft_with_keys(win)
    body = {"violation": v["id"], "reason": "accepted after review", "by": WHO}
    assert win.agent_post("/intent/waive", body).status == 403
    assert win.post("/intent/waive", {**body, "by": "claude"}).status == 400
    assert win.post("/intent/waive", {**body, "reason": " "}).status == 400
    assert not win.intent.exists()
    r = win.post("/intent/waive", body)
    assert r.status == 200, r.body
    out = r.json()
    (entry,) = _doc(win)["limits"]
    assert f"limits/{entry['id']}" == out["entry"] and entry["id"].endswith("_w")
    assert entry["status"] == "approved" and entry["provenance"]["approved_by"] == WHO
    assert entry["provenance"]["evidence"] == "accepted after review" and entry["bound"]["parts"]
    assert entry["value"] >= v["measured"] > v["limit"]  # an upper bound moved up past what was measured
    assert selector_keys(win.run and _static(win), _doc(win), entry["on"]).error is None
    assert _log(win)[-1]["action"] == "waive"
    assert win.board.read_bytes() == board
    # the finding is gone once the new limit is read
    import time

    time.sleep(0.8)
    assert v["id"] not in {x["id"] for x in _violations(win)}


def _static(w: Window) -> Any:
    from copperlint.io.kicad_file.reader import parse_board

    return parse_board(w.board.read_text(encoding="utf-8")).static


def test_waive_refuses_hard_instance_limits_and_findings_with_no_limit(win: Window) -> None:
    vs = _violations(win)
    hard = next(v for v in vs if v["tier"] == "HARD")
    r = win.post("/intent/waive", {"violation": hard["id"], "reason": "r", "by": WHO})
    assert r.status == 409 and "HARD" in r.json()["error"]["message"]
    nolimit = next(v for v in vs if v["tier"] == "SOFT" and not v.get("limit_source"))
    assert win.post("/intent/waive", {"violation": nolimit["id"], "reason": "r", "by": WHO}).status == 409
    assert win.post("/intent/waive", {"violation": "none", "reason": "r", "by": WHO}).status == 404
    assert not win.intent.exists()


def _inputs(violation: dict[str, Any], path: Any = None) -> Any:
    from copperlint.daemon.service import PlannerInputs

    return PlannerInputs(
        static=None, board_text="", board_path=None, intent_doc={}, intent_path=path, facts={},
        report_body={"violations": [{"id": "x", "tier": "SOFT", "rule": "PROX-DECAP", **violation}]},
        state_hash="h",
    )  # fmt: skip


def test_waive_points_to_the_entry_or_the_board_rule_when_it_cannot_set_the_limit() -> None:
    from copperlint.daemon.errors import ServiceError
    from copperlint.daemon.intent_ui import waive

    def refusal(src: dict[str, Any]) -> str:
        with pytest.raises(ServiceError) as exc:
            waive(_inputs({"limit_source": src}), {"violation": "x", "reason": "r", "by": WHO})
        assert exc.value.code == "intent_refused"
        return exc.value.message

    assert refusal({"layer": "instance", "entry": "limits/E1", "param": "max_distance_mm"}) == (
        "an entry sets this limit: edit limits/E1"
    )
    assert refusal({"layer": "board", "param": "max_distance_mm", "keys": []}) == (
        "board-level only: change rules.PROX-DECAP"
    )


def test_selector_from_key_inverts_the_key_builders(win: Window) -> None:
    static = _static(win)
    v = _soft_with_keys(win)
    for key in v["limit_source"]["keys"] + ["net:GND", "pin:" + static.footprints[0].key + "#1"]:
        on = selector_from_key(key)
        got = selector_keys(static, {}, on)
        if key.startswith("pin:") and got.error:  # a pad number the fixture part lacks
            continue
        assert got.error is None and [k.text() for k in got.keys] == [key], (key, on, got)
    with pytest.raises(ValueError):
        selector_from_key("nonsense")
    with pytest.raises(ValueError):
        selector_from_key("part:")


def test_part_menu_entries_are_approved_human_constraints(win: Window) -> None:
    parts = [p.ref for p in win.backend.footprints()]
    ref = "U1" if "U1" in parts else parts[0]
    base = {"part": ref, "by": WHO}
    assert win.agent_post("/intent/part", {**base, "kind": "keep_side"}).status == 403
    assert win.post("/intent/part", {**base, "kind": "keep_side", "by": "ai"}).status == 400
    assert win.post("/intent/part", {**base, "kind": "bogus"}).status == 400
    for kind, con in (
        ("keep_near_here", "CON-REGION"),
        ("keep_side", "CON-SIDE"),
        ("keep_rotation", "CON-ORIENT"),
    ):
        r = win.post("/intent/part", {**base, "kind": kind})
        assert r.status == 200, (kind, r.body)
        assert r.json()["kind"] == con
    cons = _doc(win)["constraints"]
    assert [c["kind"] for c in cons] == ["CON-REGION", "CON-SIDE", "CON-ORIENT"]
    assert all(c["status"] == "approved" and c["provenance"]["approved_by"] == WHO for c in cons)
    region = cons[0]
    assert len(region["polygon_mm"]) == 8 and region["mode"] == "keep_in"
    other = next(p for p in parts if p != ref)
    near = win.post("/intent/part", {**base, "kind": "next_to", "other": other})
    assert near.status == 200, near.body
    dist = _doc(win)["constraints"][-1]
    assert dist["kind"] == "CON-DIST" and dist["max_mm"] > 0 and round(dist["max_mm"], 1) == dist["max_mm"]
    assert dist["measure"] == "pad_centre"
    via_args = win.post("/intent/part", {**base, "kind": "next_to", "args": {"other": other, "max_mm": 40}})
    assert via_args.status == 200, via_args.body  # the other part may be named in args alone
    assert [x["action"] for x in _log(win)] == ["part_constraint"] * 5


def test_a_locked_part_stays_locked_when_constrained(win: Window) -> None:
    uuid = win.backend.footprints()[0].uuid
    ref = win.backend.pose(uuid).ref
    win.backend.user_edit(uuid, locked=True)
    import time

    time.sleep(0.6)
    before = {p.uuid: (p.x, p.y, p.rot, p.locked) for p in win.backend.footprints()}
    assert win.post("/intent/part", {"part": ref, "kind": "keep_near_here", "by": WHO}).status == 200
    assert {p.uuid: (p.x, p.y, p.rot, p.locked) for p in win.backend.footprints()} == before


# ---- allow by specification -------------------------------------------------------------------------------


def _hard_outline(w: Window) -> dict[str, Any]:
    return next(v for v in _violations(w) if v["rule"] == "HARD-OUTLINE")


def test_allow_is_two_steps_with_a_basis_and_never_an_agents(win: Window) -> None:
    v = _hard_outline(win)
    hard_before = win.get("/report.json").json()["body"]["summary"]["hard"]
    body = {"violation": v["id"], "basis": "mechanical", "scope": "part", "by": WHO,
            "note": "the card edge hangs over the outline on purpose"}  # fmt: skip
    assert win.agent_post("/intent/allow", body).status == 403
    one = win.post("/intent/allow", body)
    assert one.status == 200, one.body
    first = one.json()
    assert first["written"] is False and first["confirm"] and "allowance" in first["text"]
    assert first["effect"]["hard_before"] == hard_before and first["effect"]["hard_after"] == hard_before - 1
    assert not win.intent.exists()  # step one writes nothing

    assert win.agent_post("/intent/allow", {"confirm": first["confirm"], "by": WHO}).status == 403
    assert win.post("/intent/allow", {"confirm": first["confirm"], "by": "someone else"}).status == 409
    assert not win.intent.exists()
    again = win.post("/intent/allow", body).json()
    two = win.post("/intent/allow", {"confirm": again["confirm"], "by": WHO})
    assert two.status == 200, two.body
    (entry,) = _doc(win)["limits"]
    assert (
        entry["param"] == "allow" and entry["value"] is True and entry["allowance"]["basis"] == "mechanical"
    )
    assert entry["status"] == "approved" and entry["provenance"]["approved_by"] == WHO
    assert _log(win)[-1]["action"] == "allow"
    assert win.post("/intent/allow", {"confirm": again["confirm"], "by": WHO}).status == 409  # used up
    import time

    time.sleep(0.8)
    body_now = win.get("/report.json").json()["body"]
    assert v["id"] not in {x["id"] for x in body_now["violations"]}
    assert v["id"] in {a["id"] for a in body_now["allowed"]}


def test_allow_checks_the_basis_the_scope_and_the_rule(win: Window) -> None:
    v = _hard_outline(win)
    base = {"violation": v["id"], "basis": "mechanical", "scope": "part", "by": WHO, "note": "x" * 20}
    assert (
        win.post("/intent/allow", {**base, "basis": "fab_process"}).status == 400
    )  # not a basis of this rule
    assert win.post("/intent/allow", {**base, "basis": "luck"}).status == 400
    assert win.post("/intent/allow", {**base, "scope": "pin"}).status == 400
    assert (
        win.post("/intent/allow", {**base, "note": "short"}).status == 409
    )  # the linter wants 12 characters
    soft = next(x for x in _violations(win) if x["tier"] == "SOFT")
    assert win.post("/intent/allow", {**base, "violation": soft["id"]}).status == 409
    assert win.post("/intent/allow", {**base, "violation": "none"}).status == 404
    assert not win.intent.exists()


def test_the_allow_dialog_lists_what_the_catalogue_allows(win: Window) -> None:
    assert win.run.request("GET", win.url("/intent/allowable")).status == 403
    out = win.get("/intent/allowable").json()
    assert set(out["rules"]) == {"HARD-KEEPOUT", "HARD-OUTLINE", "HARD-OVERLAP", "VIA-IN-PAD"}
    assert out["rules"]["HARD-OUTLINE"]["bases"] == ["mechanical", "datasheet"]
    assert out["rules"]["VIA-IN-PAD"]["scopes"] == ["pin", "part"] and out["cited"] == [
        "fab_process",
        "datasheet",
    ]


def test_keep_near_here_never_makes_a_finding_for_a_big_part(win: Window) -> None:
    import time

    sess = win.run.daemon.get_session(win.sid)
    poses = {p.ref: sess.part_pose(p.ref) for p in win.backend.footprints()}
    big = max(poses.values(), key=lambda p: p["reach_mm"])
    assert big["reach_mm"] > 4.6  # a courtyard past what a plain 5 mm octagon around the origin holds
    r = win.post("/intent/part", {"part": big["ref"], "kind": "keep_near_here", "by": WHO})
    assert r.status == 200, r.body
    entry = _doc(win)["constraints"][0]
    assert entry["basis"] == "courtyard"
    time.sleep(0.8)
    assert [v for v in _violations(win) if v["rule"] == "CON-REGION"] == []


def test_the_allow_trial_ignores_rejected_entries(win: Window) -> None:
    sess = win.run.daemon.get_session(win.sid)
    ref = next(p.ref for p in win.backend.footprints() if p.ref not in ("C1", "C2", "C3"))
    anchor = {
        "id": "AN",
        "component": ref,
        "at_mm": [5, 5],
        "status": "approved",
        "provenance": {"by": "human"},
    }
    base = {"schema": "copperlint/intent@0", "project": {"name": "t"}}
    approved = sess.hard_under_intent({**base, "anchors": [anchor]})
    assert approved["hard_after"] > approved["hard_before"]  # the anchor is a HARD finding when it counts
    rejected = {
        **anchor,
        "status": "rejected",
        "reject": {"by": WHO, "at": "2026-12-15T00:00:00Z", "reason": "wrong"},
    }
    out = sess.hard_under_intent({**base, "anchors": [rejected]})
    assert out["hard_after"] == out["hard_before"]


def test_a_confirmation_expires_after_five_minutes(win: Window, monkeypatch: pytest.MonkeyPatch) -> None:
    from copperlint.daemon import intent_ui

    clock = [1000.0]
    monkeypatch.setattr(intent_ui, "_NOW", lambda: clock[0])
    v = _hard_outline(win)
    body = {
        "violation": v["id"],
        "basis": "mechanical",
        "scope": "part",
        "by": WHO,
        "note": "the card edge overhangs",
    }
    code = win.post("/intent/allow", body).json()["confirm"]
    clock[0] += intent_ui.ALLOW_WAIT_S + 1
    late = win.post("/intent/allow", {"confirm": code, "by": WHO})
    assert late.status == 409 and not win.intent.exists()
    code = win.post("/intent/allow", body).json()["confirm"]
    clock[0] += intent_ui.ALLOW_WAIT_S - 1
    assert win.post("/intent/allow", {"confirm": code, "by": WHO}).status == 200


def test_allow_and_waive_refuse_what_they_cannot_take(tmp_path: Any) -> None:
    from copperlint.daemon.errors import ServiceError
    from copperlint.daemon.intent_ui import allow, waive

    body = {"violation": "x", "basis": "mechanical", "scope": "part", "by": WHO, "note": "x" * 20}
    with pytest.raises(ServiceError) as exc:
        allow(_inputs({"tier": "HARD", "rule": "HARD-PAD-SHORT", "ids": ["/a"]}, tmp_path / "i.yaml"), body)
    assert exc.value.code == "intent_refused" and "takes no allowance" in exc.value.message
    for tier in ("INFO", "MANUAL"):
        with pytest.raises(ServiceError) as soft:
            waive(
                _inputs({"tier": tier, "limit_source": {"layer": "default", "keys": ["part:/a"]}}),
                {**body, "reason": "r"},
            )
        assert soft.value.code == "intent_refused" and "SOFT" in soft.value.message


def test_free_id_keeps_the_base_when_free_and_counts_up_from_two() -> None:
    from copperlint.daemon.intent_ui import _free_id

    doc = {"limits": [{"id": "R_ab_w"}, {"id": "R_ab_w_2"}, {"id": "other"}]}
    assert _free_id(doc, "limits", "R_cd_w") == "R_cd_w"
    assert _free_id(doc, "limits", "R_ab_w") == "R_ab_w_3"
    assert _free_id({}, "limits", "R_ab_w") == "R_ab_w"


def test_a_waiver_never_replaces_an_entry_holding_its_id(win: Window) -> None:
    import time

    import yaml

    v = _soft_with_keys(win)
    body = {"violation": v["id"], "reason": "accepted after review", "by": WHO}
    first = win.post("/intent/waive", body).json()["entry"]
    doc = _doc(win)
    (entry,) = doc["limits"]
    # put a different, proposed entry under that id, then waive the same finding again
    doc["limits"] = [{**entry, "status": "proposed", "value": entry["value"] * 2, "provenance": {"by": "ai"}}]
    win.intent.write_text(yaml.safe_dump(doc), encoding="utf-8")
    time.sleep(0.8)
    r = win.post("/intent/waive", body)
    assert r.status == 200, r.body
    assert r.json()["entry"] == first + "_2" and r.json()["replaced"] is False
    ids = [e["id"] for e in _doc(win)["limits"]]
    assert ids == [first.split("/", 1)[1], first.split("/", 1)[1] + "_2"]
    assert _doc(win)["limits"][0]["status"] == "proposed"
