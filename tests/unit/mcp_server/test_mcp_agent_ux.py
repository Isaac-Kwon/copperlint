"""What the agent loop needs from the tools: ranked and quiet reports, honest fix entries, group fixes,
checkpoint noise, the instructions text."""

from __future__ import annotations

from typing import Any

from conftest import MakeEnv, McpClient
from mcp_fakes import default_parts

from copperlint.mcp.protocol import INSTRUCTIONS
from copperlint.mcp.tools import _checkpoints  # pyright: ignore[reportPrivateUsage]

VIA = {
    "id": "VIA-IN-PAD:0123456789ab",
    "rule": "VIA-IN-PAD",
    "tier": "HARD",
    "refs": ["U1"],
    "ids": ["fp:u1-0000"],
    "measured": 0.2,
    "limit": 0,
    "unit": "mm",
    "magnitude_mm": 9.0,  # the largest HARD item: it sorts first in the report
    "at_mm": [50.0, 50.0],
    "side": "top",
    "hint": "Via (50.00, 50.00) overlaps U1 pad 3.",
    "fix": [{"tool": "move_via", "args": {"uuid": "v1", "x_mm": 51.0, "y_mm": 50.0}}],
}
CRIT = {
    "id": "PROX-CRIT:0123456789ab",
    "rule": "PROX-CRIT",
    "tier": "SOFT",
    "priority": "P1",
    "refs": ["Y1", "U1"],
    "ids": ["fp:y1-0000", "fp:u1-0000"],
    "measured": 20.0,
    "limit": 7.5,
    "unit": "mm",
    "cost": 12.5,
    "at_mm": [30.0, 30.0],
    "side": "top",
    "hint": "Move Y1 next to U1 (pin 9).",
    "fix": [{"tool": "place_adjacent", "args": {"ref": "Y1", "target_ref": "U1", "target_pin": "9"}}],
}


def all_rows(c: McpClient, **filters: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    page = c.ok("get_lint_report", top=50, **filters)
    out += page["violations"]
    while page["page"]["next_cursor"]:
        page = c.ok("get_lint_report", cursor=page["page"]["next_cursor"])
        out += page["violations"]
    return out


def parts_with_crystal() -> dict[str, Any]:
    parts = default_parts()
    parts["Y1"] = {**parts["C1"], "id": "fp:y1-0000", "x": 30.0, "y": 30.0, "w": 3.0, "h": 2.0}
    return parts


def open_crystal_board(make_env: MakeEnv) -> tuple[Any, McpClient]:
    e = make_env(parts=parts_with_crystal)
    c = e.client()
    e.open_board(c)
    e.board.extra_violations = [VIA, CRIT]  # type: ignore[attr-defined]
    e.board.extra_facts = {  # type: ignore[attr-defined]
        "crystals": [{"component": {"ref": "Y1"}, "load_caps": [{"ref": "C9"}, {"ref": "C8"}]}]
    }
    return e, c


def test_report_lists_fixable_findings_first_and_actionable_only_drops_the_rest(make_env: MakeEnv) -> None:
    _e, c = open_crystal_board(make_env)
    rows = all_rows(c)
    flags = [r["fixable"] for r in rows]
    assert flags == sorted(flags, reverse=True) and flags[0] is True and flags[-1] is False
    assert rows[-1]["id"] == VIA["id"] and rows[-1]["fix"][0]["executable"] is False
    assert rows[-1]["fix"][0]["needs"] == "routing"
    only = all_rows(c, actionable_only=True)
    assert all(r["fixable"] for r in only) and VIA["id"] not in {r["id"] for r in only}
    assert len(only) == len(rows) - 1


def test_summary_has_no_zero_rows_and_names_the_silent_rules(make_env: MakeEnv) -> None:
    _e, c = open_crystal_board(make_env)
    sm = c.ok("get_lint_report", top=1)["summary"]
    assert all(r["count"] > 0 for r in sm["by_rule"].values())
    assert "HARD-OUTLINE" in sm["clean_rules"] and "HARD-OUTLINE" not in sm["by_rule"]
    assert sm["inactive_rules"] == [] and sm["unjudged"] == []


def test_a_fix_that_needs_routing_is_refused_with_its_own_code(make_env: MakeEnv) -> None:
    e, c = open_crystal_board(make_env)
    fix = VIA["fix"][0]
    pushed = e.board.commits_pushed
    for tool in ("preview_actions", "apply_actions"):
        err = c.err(tool, "needs_routing", actions=[fix])
        assert "route" in err["hint"] and err["details"]["tool"] == "move_via"
    c.err("apply_fix", "needs_routing", violation_id=VIA["id"])
    assert e.board.commits_pushed == pushed
    row = c.ok("get_violation", id=VIA["id"])["fixes"][0]
    assert row["executable"] is False and row["needs"] == "routing"


def test_every_executable_fix_entry_of_a_report_is_accepted_by_preview(make_env: MakeEnv) -> None:
    _e, c = open_crystal_board(make_env)
    seen = 0
    for v in all_rows(c):
        for fix in v["fix"]:
            if fix.get("executable") is False:
                continue
            out, err = c.call("preview_actions", actions=[{"tool": fix["tool"], "args": fix["args"]}])
            assert not err or out["error"]["code"] == "locked", out  # the fake board locks C2
            seen += 1
    assert seen >= 3


def test_a_crystal_fix_moves_its_load_caps_with_it(make_env: MakeEnv) -> None:
    e, c = open_crystal_board(make_env)
    row = c.ok("get_lint_report", rule=["PROX-CRIT"])["violations"][0]
    assert row["id"] == CRIT["id"]
    assert row["group"] == ["Y1", "C8", "C9"] and row["fix"][0]["group"] == ["Y1", "C8", "C9"]
    fixes = c.ok("get_violation", id=CRIT["id"])["fixes"]
    assert [a["args"].get("ref") for a in fixes[0]["actions"]] == ["Y1", "C8", "C9"]
    dry = c.ok("apply_fix", violation_id=CRIT["id"], dry_run=True)
    assert dry["group"] == ["Y1", "C8", "C9"] and len(dry["resolved"]) == 3
    done = c.ok("apply_fix", violation_id=CRIT["id"], allow_hard_increase=True)
    assert done["step"]["moved_refs"] == ["C8", "C9", "Y1"] and done["txn_state"] in (
        "committed",
        "rolled_back",
    )
    assert e.board.commits_pushed == 1


def test_checkpoint_list_leaves_out_step_and_automatic_begin_entries() -> None:
    cps = [
        {"id": 0, "label": "initial", "hard": 3},
        {"id": 1, "label": "begin nudge C1", "hard": 3},
        {"id": 2, "label": "txn 1 step 1", "hard": None},
        {"id": 3, "label": "commit 1", "hard": 2},
    ]
    assert [c["id"] for c in _checkpoints(cps, None)] == [0, 3]
    assert [c["id"] for c in _checkpoints(cps, {"auto": False, "state": "open"})] == [0, 1, 3]


def test_instructions_cover_opening_a_session_an_example_and_done() -> None:
    assert len(INSTRUCTIONS) <= 1500
    for needle in (
        "open_session",
        "place_adjacent",
        "Done:",
        "inactive_rules",
        "decap_serves",
        "board coordinates",
    ):
        assert needle in INSTRUCTIONS
