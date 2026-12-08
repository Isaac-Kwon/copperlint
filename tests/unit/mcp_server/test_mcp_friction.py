"""Opening a board twice, one action set for repeated findings, and the stale routing mark."""

from __future__ import annotations

from typing import Any

from conftest import BOARD, MakeEnv

from copperlint.mcp.tools import group_fixes


def _hex(ref: str) -> str:
    return ref.encode().hex().ljust(12, "0")


def _outline(ref: str, dx: float) -> dict[str, Any]:
    return {
        "id": f"HARD-OUTLINE:{_hex(ref)}",
        "rule": "HARD-OUTLINE",
        "tier": "HARD",
        "refs": [ref],
        "ids": [f"fp:{ref}"],
        "measured": 3.0,
        "limit": 0,
        "unit": "mm",
        "magnitude_mm": 3.0,
        "at_mm": [90.0, 10.0],
        "side": "top",
        "hint": f"{ref} is outside the board edge.",
        "fix": [{"tool": "move_inward", "args": {"ref": ref, "dx_mm": dx, "dy_mm": 0.0}}],
    }


def _tomb(ref: str, cost: float) -> dict[str, Any]:
    return {
        "id": f"TOMBSTONE:{_hex(ref)}",
        "rule": "TOMBSTONE",
        "tier": "SOFT",
        "priority": "P2",
        "refs": [ref],
        "ids": [f"fp:{ref}"],
        "measured": 1.0,
        "limit": 0.5,
        "unit": "mm",
        "cost": cost,
        "hint": "Unequal copper on the pads.",
        "fix": [{"tool": "reroute", "args": {"ref": ref}}],
    }


def test_opening_an_open_board_says_so_and_fresh_starts_over(make_env: MakeEnv) -> None:
    e = make_env()
    c = e.client()
    first = c.ok("open_session", mode="offline", board_path=str(BOARD))
    assert first["already_open"] is False and first["unapplied_edits"] is False and "note" not in first
    again = c.ok("open_session", mode="offline", board_path=str(BOARD))
    assert again["session"] == first["session"] and again["already_open"] is True
    assert again["unapplied_edits"] is False and "fresh: true" in again["note"]
    c.ok("apply_actions", actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}])
    edited = c.ok("open_session", mode="offline", board_path=str(BOARD))
    assert edited["already_open"] is True and edited["unapplied_edits"] is True
    assert "export_copy" in edited["note"]
    fresh = c.ok("open_session", mode="offline", board_path=str(BOARD), fresh=True)
    assert fresh["session"] != first["session"] and fresh["replaced"] == first["session"]
    assert fresh["already_open"] is False and fresh["unapplied_edits"] is False
    assert [s["session"] for s in c.ok("list_sessions")["sessions"]] == [fresh["session"]]


def test_one_action_set_for_every_part_off_the_board(make_env: MakeEnv) -> None:
    e = make_env()
    c = e.client()
    e.open_board(c)
    e.board.extra_violations = [_outline("C1", -3.0), _outline("C4", -3.5), _outline("C3", -4.0)]  # type: ignore[attr-defined]
    page = c.ok("get_lint_report", rule=["HARD-OUTLINE"])
    (g,) = page["group_fixes"]
    assert g["rule"] == "HARD-OUTLINE" and sorted(g["refs"]) == ["C1", "C3", "C4"] and g["more"] == 0
    assert [a["tool"] for a in g["actions"]] == ["move_inward"] * 3
    prev = c.ok("preview_actions", actions=g["actions"])
    assert [r["moves"][0]["ref"] for r in prev["resolved"]] == g["refs"]
    assert prev["legalise_failed"] is False and prev["legalise_failed_refs"] == []
    assert "group_fixes" not in c.ok("get_lint_report", rule=["PROX-CRIT"])


def test_group_fixes_needs_two_parts_and_caps_the_set() -> None:
    one = [{**_outline("C1", -1.0), "fix": [{"tool": "move_inward", "args": {"ref": "C1"}}]}]
    assert group_fixes(one) == []
    many = [_outline(f"C{i}", -1.0) for i in range(1, 26)]
    (g,) = group_fixes(many)
    assert len(g["actions"]) == 20 and g["more"] == 5
    other = [
        {**_outline("C1", -1.0), "rule": "HARD-OVERLAP"},
        {**_outline("C2", -1.0), "rule": "HARD-OVERLAP"},
    ]
    assert group_fixes(other) == []


def test_routing_findings_on_moved_parts_are_marked_not_removed(make_env: MakeEnv) -> None:
    e = make_env()
    c = e.client()
    e.open_board(c)
    e.board.extra_violations = [_tomb("C1", 2.5), _tomb("C2", 1.0)]  # type: ignore[attr-defined]
    quiet = c.ok("get_lint_report", rule=["TOMBSTONE"])
    assert "stale_routing" not in quiet and all("stale_routing" not in v for v in quiet["violations"])
    e.board.extra_info = {"moved_refs": ["C1"], "routing_rules": ["TOMBSTONE"]}  # type: ignore[attr-defined]
    page = c.ok("get_lint_report", rule=["TOMBSTONE"])
    assert page["stale_routing"] == {"count": 1, "cost": 2.5, "refs": ["C1"]}
    marked = {v["refs"][0]: v.get("stale_routing", False) for v in page["violations"]}
    assert marked == {"C1": True, "C2": False}
    assert len(page["violations"]) == 2  # nothing is hidden
