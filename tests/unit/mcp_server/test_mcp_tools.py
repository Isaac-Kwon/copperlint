"""Every tool against the fake board session: valid call, invalid call, behaviour of the write path."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import Env, MakeEnv, McpClient
from mcp_fakes import BOARD

from copperlint.daemon.runtime import Config
from copperlint.mcp import schemas
from copperlint.mcp.tools import compact_violation


def poses(env: Env) -> dict[str, Any]:
    return {r: (p["x"], p["y"], p["rot"]) for r, p in env.board.parts.items()}


def first_soft(client: McpClient) -> dict[str, Any]:
    rep = client.ok("get_lint_report", tier="SOFT", top=1)
    return rep["violations"][0]


# ---- M10: every tool, one valid call and one invalid argument ------------------------------------


def valid_calls(env: Env, client: McpClient) -> dict[str, dict[str, Any]]:
    rep = client.ok("get_lint_report", top=1)
    vid = rep["violations"][0]["id"]
    soft = first_soft(client)["id"]
    nudge = {"actions": [{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}]}
    return {
        "list_sessions": {},
        "open_session": {"mode": "offline", "board_path": str(BOARD)},
        "get_board_summary": {},
        "get_lint_report": {"top": 2},
        "get_violation": {"id": vid},
        "get_components": {"refs": ["U1"]},
        "get_facts": {"kinds": ["board"]},
        "get_pins": {"ref": "D3"},
        "get_placement_map": {"ref": "U1", "best": 2},
        "get_board_digest": {"pins": False},
        "get_project_docs": {},
        "get_netgraph": {"view": "summary"},
        "preview_actions": nudge,
        "apply_actions": nudge,
        "apply_fix": {"violation_id": soft, "dry_run": True},
        "begin": {"label": "t"},
        "commit": {},
        "rollback": {},
        "revert_to": {"checkpoint": 1},
        "render_overlays": {},
        "clear_overlays": {},
        "select_in_kicad": {"refs": ["C1"]},
        "run_drc": {},
        "get_flow": {},
        "run_placer": {"mode": "scratch"},
        "cancel_job": {"job": "job-1"},
        "get_job": {"job": "job-1"},
        "request_human_checkpoint": {"kind": "review", "message": "look"},
        "export_copy": {},
        "get_planner_context": {"kind": "kinds", "refs": ["PROX-DECAP"]},
        "propose_intent": {"withdraw": ["limits/NOPE"], "dry_run": True},
        "get_assembly": {"kind": "summary"},
        "assembly_step": {"answer": "skip", "step_id": "st:x:1"},
        "propose_assembly": {"start": "proposal", "dry_run": True},
    }


"""One valid call of every operation, under the tool name it had before tools were merged (the merged tools'
operations are hidden aliases now: ``schemas.ALIASES``)."""


INVALID: dict[str, dict[str, Any]] = {
    "list_sessions": {"x": 1},
    "open_session": {"mode": "sideways"},
    "get_board_summary": {"session": "bogus"},
    "get_lint_report": {"top": 0},
    "get_violation": {"id": "nope"},
    "get_components": {"refs": "C1"},
    "get_facts": {"kinds": [1]},
    "get_pins": {"ref": "U1", "net": "x"},
    "get_placement_map": {"ref": "U1", "pitch_mm": 0.3},
    "get_board_digest": {"pins": "yes"},
    "get_project_docs": {"path": ""},
    "get_netgraph": {"view": "nope"},
    "preview_actions": {"actions": []},
    "apply_actions": {"actions": [{"tool": "nudge"}]},
    "apply_fix": {"violation_id": "x"},
    "begin": {"label": "x" * 81},
    "commit": {"x": 1},
    "rollback": {"x": 1},
    "revert_to": {"checkpoint": -1},
    "render_overlays": {"top": 0},
    "clear_overlays": {"x": 1},
    "select_in_kicad": {},
    "run_drc": {"x": 1},
    "get_flow": {"x": 1},
    "run_placer": {"mode": "everywhere"},
    "cancel_job": {"job": "abc"},
    "get_job": {"job": "abc"},
    "request_human_checkpoint": {"kind": "CP9", "message": "x"},
    "export_copy": {"dest_dir": 5},
    "get_planner_context": {"kind": "nope"},
    "propose_intent": {"entries": "x"},
    "get_assembly": {"kind": "cluster"},
    "assembly_step": {"answer": "accept"},
    "propose_assembly": {"ops": "x"},
}


def merged(name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The listed tool and its arguments for a call under an old name."""
    return schemas.alias_args(name, args)


def test_every_operation_valid_and_invalid_under_its_tool_and_its_old_name(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the committed fixture board has no .kicad_pro, which the project documents tool requires
    monkeypatch.setattr("copperlint.daemon.projectdocs.project_root", lambda board: board.parent)
    c = env.client()
    env.open_board(c)
    env.board.overlay_layer = "User.1"
    env.board.mode = "live"  # select_in_kicad needs live
    calls = valid_calls(env, c)
    assert set(calls) == set(schemas.OP_NAMES) == set(INVALID) and len(calls) == 34
    assert set(schemas.ALIASES) <= set(schemas.OP_NAMES)
    assert set(schemas.TOOL_NAMES) - set(schemas.OP_NAMES) == {"transaction", "overlays"}
    assert len(schemas.TOOL_NAMES) == 28 and not set(schemas.TOOL_NAMES) & set(schemas.ALIASES)
    # export_copy is offline-only, so exercise it first in offline mode
    env.board.mode = "offline"
    c.ok("export_copy")
    env.board.mode = "live"
    for old in (False, True):  # each operation through its listed tool, then through its old name
        for name in schemas.OP_NAMES:
            if name == "export_copy":
                continue
            if name == "revert_to":
                c.ok("transaction", op="begin")
                c.ok("transaction", op="rollback")
            if name == "rollback":
                c.ok("transaction", op="begin")
            if name == "commit":
                c.ok("transaction", op="begin")
                c.ok("transaction", op="rollback")
                c.ok("transaction", op="begin")
            tool, args = (name, calls[name]) if old else merged(name, calls[name])
            c.ok(tool, **args)
            if name == "begin":
                c.ok("transaction", op="rollback")
    for name, bad in INVALID.items():
        for tool, args in ((name, bad), merged(name, bad)):
            err = c.err(tool, "invalid_arguments", **args)
            assert err["message"] and not err["retryable"]


def test_merged_tools_refuse_arguments_of_another_operation(client: McpClient) -> None:
    e = client.err("transaction", "invalid_arguments", op="commit", label="x")
    assert e["message"] == "label: not an argument of op commit"
    e = client.err("transaction", "invalid_arguments", op="revert")
    assert e["message"] == "checkpoint: is a required property of op revert"
    e = client.err("transaction", "invalid_arguments", op="begin", checkpoint=1)
    assert e["message"] == "checkpoint: not an argument of op begin"
    e = client.err("overlays", "invalid_arguments", op="clear", top=5)
    assert e["message"] == "top: not an argument of op clear"
    assert "op" in client.err("overlays", "invalid_arguments")["message"]
    vid = client.ok("get_lint_report", top=1)["violations"][0]["id"]
    e = client.err("get_lint_report", "invalid_arguments", violation=vid, top=3)
    assert e["message"] == "top: not an argument of violation (one finding)"
    # the old names keep their old schemas: the selecting arguments are unknown there
    e = client.err("preview_actions", "invalid_arguments", dry_run=False, actions=[])
    assert e["message"].startswith("dry_run: unknown argument")
    e = client.err("commit", "invalid_arguments", op="rollback")
    assert e["message"].startswith("op: unknown argument")
    e = client.err("get_violation", "invalid_arguments", id=vid, violation=vid)
    assert e["message"].startswith("violation: unknown argument")


def test_an_old_name_runs_the_same_operation_as_its_merged_tool(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    vid = c.ok("get_lint_report", top=1)["violations"][0]["id"]
    assert c.ok("get_violation", id=vid) == c.ok("get_lint_report", violation=vid)
    nudge = [{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}]
    before = poses(env)
    pv = c.ok("apply_actions", actions=nudge, dry_run=True)
    assert pv == c.ok("preview_actions", actions=nudge)
    assert "applied" not in pv and poses(env) == before  # a dry run changes nothing
    began = c.ok("begin", label="old")
    assert began["txn"]["state"] == "open"
    c.err("transaction", "transaction_open", op="begin")  # one transaction, whichever name opened it
    assert c.ok("apply_actions", actions=nudge)["applied"] is True
    assert c.ok("transaction", op="rollback")["txn"]["state"] == "rolled_back"
    assert poses(env) == before
    env.board.overlay_layer = "User.1"
    assert c.ok("render_overlays") == c.ok("overlays", op="render")
    assert c.ok("clear_overlays") == c.ok("overlays", op="clear")


def test_merged_operations_keep_their_write_gates(env: Env) -> None:
    """Paused agents and report sessions refuse the writing operations of a merged tool exactly as they
    refused the old tools, under both names; a preview stays allowed while paused."""
    c = env.client()
    env.open_board(c)
    nudge = [{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}]
    env.board.overlay_layer = "User.1"
    env.board.pause_agents()
    for tool, args in (
        ("apply_actions", {"actions": nudge}),
        ("overlays", {"op": "render"}),
        ("render_overlays", {}),
        ("overlays", {"op": "clear"}),
        ("transaction", {"op": "revert", "checkpoint": 0}),
        ("revert_to", {"checkpoint": 0}),
    ):
        c.err(tool, "paused", **args)
    c.ok("apply_actions", actions=nudge, dry_run=True)
    c.ok("preview_actions", actions=nudge)


def test_calls_are_counted_by_operation(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    nudge = [{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}]
    c.ok("apply_actions", actions=nudge, dry_run=True)
    c.ok("preview_actions", actions=nudge)
    c.ok("transaction", op="begin")
    c.ok("rollback")
    (row,) = env.daemon.mcp_sessions.snapshot()
    assert {k: row["calls_by_tool"].get(k) for k in ("preview_actions", "begin", "rollback")} == {
        "preview_actions": 2,
        "begin": 1,
        "rollback": 1,
    }
    assert "transaction" not in row["calls_by_tool"]


def test_invalid_arguments_suggest_the_right_name_and_shape(client: McpClient) -> None:
    e = client.err("get_facts", "invalid_arguments", kind=["crystals"])
    assert e["message"] == "kind: unknown argument (did you mean 'kinds'?)"
    e = client.err("get_lint_report", "invalid_arguments", rule="PROX-CRIT")
    assert 'pass a list, e.g. ["PROX-CRIT"]' in e["message"]
    e = client.err("get_facts", "invalid_arguments", zzzz=1)
    assert e["message"] == "zzzz: unknown argument"


def test_invalid_arguments_name_the_json_path(client: McpClient) -> None:
    e = client.err(
        "apply_actions",
        "invalid_arguments",
        actions=[{"tool": "move_to", "args": {"ref": "C1", "y_mm": 1.0}}],
    )
    assert e["message"].startswith("actions[0].args.x_mm")
    e = client.err(
        "apply_actions",
        "invalid_arguments",
        actions=[{"tool": "move_to", "args": {"ref": "C1", "x_mm": "a", "y_mm": 1.0}}],
    )
    assert e["message"].startswith("actions[0].args.x_mm")
    e = client.err(
        "apply_actions",
        "invalid_arguments",
        actions=[{"tool": "nudge", "args": {"ref": "C1", "dx_mm": 0, "dy_mm": 0, "bogus": 1}}],
    )
    assert "actions[0].args.bogus" in e["message"]
    e = client.err(
        "preview_actions",
        "invalid_arguments",
        actions=[{"tool": "nudge", "args": {"ref": "C1", "id": "fp:x", "dx_mm": 0, "dy_mm": 0}}],
    )
    assert "exactly one of ref or id" in e["message"]
    e = client.err(
        "preview_actions", "invalid_arguments", actions=[{"tool": "place_adjacent", "args": {"ref": "C1"}}]
    )
    assert "target_ref or target_id" in e["message"]
    e = client.err("get_lint_report", "invalid_arguments", top=99)
    assert e["message"].startswith("top")
    e = client.err("select_in_kicad", "invalid_arguments", refs=["C1"], ids=["fp:c1"])
    assert "exactly one of" in e["message"]


# ---- sessions and summary ----------------------------------------------------------------------------


def test_session_selection(env: Env) -> None:
    c = env.client()
    c.err("get_board_summary", "no_session")
    sid = env.open_board(c)
    assert sid == "s1"
    c.err("get_board_summary", "unknown_session", session="s9")
    out = c.ok("list_sessions")
    assert [s["session"] for s in out["sessions"]] == ["s1"] and out["sessions"][0]["txn_open"] is False
    # a second board makes the session argument required
    from copperlint.daemon.service import SessionSpec

    env.daemon.open_session(SessionSpec(mode="live", kicad_socket="x"))
    c.err("get_board_summary", "session_required")
    assert c.ok("get_board_summary", session="s1")["session"] == "s1"


def test_open_session_paths_are_validated(env: Env, tmp_path: Any) -> None:
    c = env.client()
    c.err("open_session", "bad_path", mode="offline", board_path="relative.kicad_pcb")
    c.err("open_session", "bad_path", mode="offline", board_path=str(tmp_path / "missing.kicad_pcb"))
    c.err("open_session", "bad_path", mode="offline", board_path=str(BOARD.with_suffix(".txt")))
    c.err("open_session", "invalid_arguments", mode="offline")
    out = c.ok("open_session", mode="offline", board_path=str(BOARD))
    assert out["board"]["footprints"] == 14 and out["agent"]["steps_left_txn"] == 50
    assert c.ok("open_session", mode="offline", board_path=str(BOARD))["session"] == out["session"]


def test_summary_budgets_follow_steps(client: McpClient, env: Env) -> None:
    client.ok("begin")
    client.ok("apply_actions", actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}])
    s = client.ok("get_board_summary")
    assert s["agent"]["steps_left_txn"] == 49 and s["agent"]["steps_left_session"] == 999
    assert s["txn"]["state"] == "open" and s["txn"]["steps"] == 1
    assert s["checkpoints"][-1]["label"] == "t" or s["checkpoints"][-1]["label"] == "begin"


# ---- violation, components, facts -----------------------------------------------------------------------


def test_get_violation_and_fixes(client: McpClient) -> None:
    soft = first_soft(client)
    out = client.ok("get_violation", id=soft["id"])
    v = out["violation"]
    assert v["ids"] and v["nets"] == ["+3V3"] and v["prio"] == "P1"
    assert [f["tool"] for f in out["fixes"]] == ["place_adjacent", "run_placer"]
    assert [f["executable"] for f in out["fixes"]] == [True, False]
    assert out["fixes"][1]["reason"]
    err = client.err("get_violation", "unknown_violation", id="PROX-DECAP:000000000000")
    assert err["details"]["existed_in_state_hash"] is False


def test_components_filters_order_and_ids(client: McpClient) -> None:
    out = client.ok("get_components")
    refs = [c["ref"] for c in out["components"]]
    assert refs[:3] == ["C1", "C2", "C3"] and refs.index("C10") > refs.index("C9") and refs[-1] == "U1"
    assert out["page"]["total"] == 14 and out["page"]["next_cursor"] is None
    assert "id" in out["components"][0]
    out = client.ok("get_components", refs=["U1", "C1"], include_ids=False)
    assert [c["ref"] for c in out["components"]] == ["C1", "U1"] and "id" not in out["components"][0]
    near = client.ok("get_components", near={"x_mm": 50, "y_mm": 50, "radius_mm": 1})
    assert [c["ref"] for c in near["components"]] == ["U1"]


def test_components_cursor_and_expiry(make_env: MakeEnv) -> None:
    from mcp_fakes import default_parts

    e = make_env(parts=lambda: default_parts(n_caps=70))
    c = e.client()
    e.open_board(c)
    seen: list[str] = []
    page = c.ok("get_components")
    while True:
        seen += [x["ref"] for x in page["components"]]
        cur = page["page"]["next_cursor"]
        if cur is None:
            break
        page = c.ok("get_components", cursor=cur)
    assert len(seen) == len(set(seen)) == 72
    first = c.ok("get_components")
    cur = first["page"]["next_cursor"]
    again = c.ok("get_components", cursor=cur)
    assert again == c.ok("get_components", cursor=cur)
    c.ok("apply_actions", actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}])
    c.err("get_components", "cursor_expired", cursor=cur)
    c.err("get_components", "cursor_invalid", cursor="zzz")
    c.err("get_lint_report", "cursor_invalid", cursor=cur)  # another tool's cursor


def test_facts_paging(client: McpClient) -> None:
    out = client.ok("get_facts")
    assert out["kinds_available"] == ["board", "decap_candidates", "n_parts", "sheets"]
    sheets = client.ok("get_facts", kinds=["sheets"])["page"]["total"]
    assert out["page"]["total"] == 13 + 1 + 1 + sheets
    assert client.ok("get_facts", kinds=["n_parts"])["items"] == [{"kind": "n_parts", "data": {"value": 14}}]
    e = client.err("get_facts", "invalid_arguments", kinds=["zzz"])
    assert "zzz" in e["message"]


# ---- preview / apply ---------------------------------------------------------------------------------------


def test_preview_changes_nothing(client: McpClient, env: Env) -> None:
    before = poses(env)
    pushed = env.board.commits_pushed
    soft = first_soft(client)
    out = client.ok(
        "preview_actions",
        actions=[{"tool": "place_adjacent", "args": soft["fix"][0]["args"]}],
        expected_state_hash=client.ok("get_board_summary")["state_hash"],
    )
    assert out["improves"] is True and out["state_hash_before"] != out["state_hash_after"]
    assert out["resolved"][0]["moves"][0]["ref"] == soft["fix"][0]["args"]["ref"]
    assert out["violations"]["counts"]["resolved"] == 2  # the decap and the overlap with C99
    assert poses(env) == before and env.board.commits_pushed == pushed and env.board.txn is None


def test_apply_is_one_commit_and_matches_fresh_lint(client: McpClient, env: Env) -> None:
    soft = first_soft(client)
    summary = client.ok("get_board_summary")
    out = client.ok(
        "apply_actions",
        actions=[{"tool": "place_adjacent", "args": soft["fix"][0]["args"]}],
        expected_state_hash=summary["state_hash"],
        message="decap",
    )
    assert env.board.commits_pushed == 1
    assert out["applied"] is True and out["txn_state"] == "committed" and out["txn"]["auto"] is True
    assert out["prediction_matched"] is True and out["predicted"]["state_hash"] == out["state_hash_after"]
    assert out["step"]["moved_refs"] == [soft["fix"][0]["args"]["ref"]]
    fresh = client.ok("get_board_summary")
    assert out["state_hash_after"] == fresh["state_hash"] and out["score_after"] == fresh["score"]


def test_stale_state_and_held_and_locked(client: McpClient, env: Env) -> None:
    act = [{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}]
    before = poses(env)
    e = client.err("apply_actions", "stale_state", actions=act, expected_state_hash="sha256:" + "0" * 64)
    assert e["details"]["current_state_hash"].startswith("sha256:")
    assert poses(env) == before
    client.err(
        "apply_actions", "locked", actions=[{"tool": "nudge", "args": {"ref": "C2", "dx_mm": 1, "dy_mm": 0}}]
    )
    env.board.parts["C3"]["held"] = True
    e = client.err("apply_actions", "held", actions=act)
    assert e["details"]["refs"] == ["C3"] and poses(env) == before


def test_apply_that_would_raise_hard_is_refused_before_anything_runs(client: McpClient, env: Env) -> None:
    before = poses(env)
    c4 = env.board.parts["C4"]
    act = [{"tool": "move_to", "args": {"ref": "C4", "x_mm": c4["x"] + 8.0, "y_mm": c4["y"]}}]
    prev = client.ok("preview_actions", actions=act)
    assert prev["would_raise_hard"] is True
    e = client.err("apply_actions", "would_raise_hard", actions=act)  # C4 would land on top of C5
    assert e["details"]["hard_before"] == 1 and "allow_hard_increase" in e["hint"]
    assert poses(env) == before and env.board.commits_pushed == 0 and env.board.txn is None


def test_auto_transaction_rolls_back_when_hard_rises_and_says_so(client: McpClient, env: Env) -> None:
    before = poses(env)
    summary = client.ok("get_board_summary")
    c4 = env.board.parts["C4"]
    out = client.ok(
        "apply_actions",
        actions=[{"tool": "move_to", "args": {"ref": "C4", "x_mm": c4["x"] + 8.0, "y_mm": c4["y"]}}],
        allow_hard_increase=True,
    )
    # C4 lands on top of C5: HARD rises, the gate rolls back
    assert (
        out["applied"] is False and out["txn_state"] == "rolled_back" and out["txn"]["state"] == "rolled_back"
    )
    assert out["state_hash_after"] == summary["state_hash"] and out["score_after"] == summary["score"]
    assert out["prediction_matched"] is False and out["predicted"]["score"]["hard"] > summary["score"]["hard"]
    assert poses(env) == before


def test_explicit_transaction_and_step_budget(client: McpClient, env: Env) -> None:
    client.ok("begin", label="work")
    client.err("begin", "transaction_open")
    for i in range(50):
        client.ok(
            "apply_actions", actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.001, "dy_mm": 0}}]
        )
        assert env.board.txn is not None, i
    e = client.err(
        "apply_actions",
        "budget_exhausted",
        actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.001, "dy_mm": 0}}],
    )
    assert "commit" in e["hint"]
    out = client.ok("commit")
    assert out["committed"] is True and out["rollback"] is None and out["txn"]["state"] == "committed"
    client.ok("apply_actions", actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.001, "dy_mm": 0}}])
    client.err("commit", "no_transaction")


def test_commit_gate_reports_rollback(client: McpClient, env: Env) -> None:
    before = poses(env)
    client.ok("begin")
    c4 = env.board.parts["C4"]
    step = client.ok(
        "apply_actions",
        actions=[{"tool": "move_to", "args": {"ref": "C4", "x_mm": c4["x"] + 8.0, "y_mm": c4["y"]}}],
        allow_hard_increase=True,
    )
    assert step["applied"] is True and step["txn_state"] == "open" and step["txn"]["state"] == "open"
    out = client.ok("commit")
    assert (
        out["committed"] is False and out["rollback"]["restored_refs"] == ["C4"] and out["rollback"]["exact"]
    )
    assert poses(env) == before


def test_session_step_budget(make_env: MakeEnv) -> None:
    e = make_env(Config(mcp_max_steps_per_session=3))
    c = e.client()
    e.open_board(c)
    act = [{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.001, "dy_mm": 0}}]
    for _ in range(3):
        c.ok("apply_actions", actions=act)
    assert c.ok("get_board_summary")["agent"]["steps_left_session"] == 0
    err = c.err("apply_actions", "budget_exhausted", actions=act)
    assert err["retryable"] is False
    # another MCP session has its own budget
    c2 = e.client()
    c2.ok("apply_actions", actions=act)


def test_flip_and_placer_actions_are_refused(client: McpClient, env: Env) -> None:
    before = poses(env)
    e = client.err("apply_actions", "flip_unsupported", actions=[{"tool": "flip", "args": {"ref": "C3"}}])
    assert e["details"]["per_action"] == [{"index": 0, "tool": "flip", "code": "flip_unsupported"}]
    client.err("apply_actions", "not_implemented", actions=[{"tool": "resize_outline", "args": {"x": 1}}])
    client.err("preview_actions", "not_implemented", actions=[{"tool": "run_placer", "args": {"seed": 1}}])
    assert poses(env) == before and env.board.commits_pushed == 0


def test_apply_fix(client: McpClient, env: Env) -> None:
    soft = first_soft(client)
    hard = client.ok("get_lint_report", tier="HARD")["violations"][0]
    dry = client.ok("apply_fix", violation_id=soft["id"], dry_run=True)
    assert dry["fix"]["tool"] == "place_adjacent" and "applied" not in dry
    assert env.board.commits_pushed == 0
    done = client.ok("apply_fix", violation_id=soft["id"])
    assert done["applied"] is True and done["txn_state"] == "committed" and env.board.commits_pushed == 1
    client.err("apply_fix", "unknown_violation", violation_id=soft["id"])
    client.err("apply_fix", "unknown_violation", violation_id=hard["id"])
    hard2 = client.ok("get_lint_report", tier="SOFT", top=2)["violations"][0]
    client.err("apply_fix", "invalid_arguments", violation_id=hard2["id"], index=5)


def test_fix_entries_pass_the_action_schema_for_every_registered_rule_on_fixtures() -> None:
    from copperlint.mcp.tools import check_actions, refuse_unsupported
    from copperlint.pipeline import lint_board

    root = BOARD.parents[2]
    seen_rules: set[str] = set()
    for board in sorted(root.glob("boards/*/*.kicad_pcb")):
        res = lint_board(board)
        for v in res.report["body"]["violations"]:
            seen_rules.add(v["rule"])
            for fix in v["fix"]:
                action = {"tool": fix["tool"], "args": fix["args"]}
                try:
                    check_actions([action])
                    refuse_unsupported([action])
                except Exception as exc:  # noqa: BLE001
                    if getattr(exc, "code", "") in ("not_implemented", "flip_unsupported"):
                        continue
                    raise AssertionError(f"{v['rule']}: {action}: {exc}") from exc
    assert seen_rules


# ---- pause, escalation, report sessions, overlays, select, jobs --------------------------------------------


def test_pause_and_escalation_stop_writes_not_reads(client: McpClient, env: Env) -> None:
    act = [{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}]
    env.board.paused = True
    e = client.err("apply_actions", "paused", actions=act)
    assert e["retryable"] is True
    client.ok("get_board_summary")
    client.ok("preview_actions", actions=act)
    env.board.resume_agents()
    env.board.escalated = True
    client.err("apply_actions", "escalated", actions=act)
    assert client.ok("get_board_summary")["agent"]["escalated"] is True
    env.board.resume_agents()
    client.ok("apply_actions", actions=act)


def test_report_sessions_are_read_only(client: McpClient, env: Env) -> None:
    env.board.mode = "report"
    act = [{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}]
    for name, args in (
        ("apply_actions", {"actions": act}),
        ("preview_actions", {"actions": act}),
        ("begin", {}),
        ("commit", {}),
        ("render_overlays", {}),
        ("clear_overlays", {}),
    ):
        client.err(name, "read_only", **args)
    client.err("run_drc", "unavailable")
    client.ok("get_lint_report")


def test_overlays(client: McpClient, env: Env) -> None:
    client.err("render_overlays", "overlay_layer_not_set")
    env.board.set_overlay_layer("User.1")
    out = client.ok("render_overlays", tiers=["HARD"], top=5)
    assert out["layer"] == "User.1" and out["created"] == 3
    assert client.ok("get_board_summary")["board"]["overlay_layer"] == "User.1"
    assert client.ok("clear_overlays") == {"session": "s1", "deleted": 0, "missing": 0}


def test_select_export_jobs(client: McpClient, env: Env, tmp_path: Any) -> None:
    client.err("select_in_kicad", "unavailable", refs=["C1"])
    env.board.mode = "live"
    out = client.ok("select_in_kicad", ids=["fp:c1-0000"])
    assert out["selected_refs"] == ["C1"] and out["zoomed"] is False
    client.err("export_copy", "unavailable")
    env.board.mode = "offline"
    client.err("export_copy", "unsafe_path", dest_dir=str(BOARD.parent))
    client.err("export_copy", "bad_path", dest_dir="relative/dir")
    dest = tmp_path / "out"
    assert client.ok("export_copy", dest_dir=str(dest))["path"] == str(dest)
    job = client.ok("run_drc")["job"]
    assert client.ok("get_job", job=job)["status"] == "done"
    assert client.ok("request_human_checkpoint", kind="CP2", message="please look")["job"] == "job-2"


def test_end_of_mcp_session_commits_open_transaction(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    c.ok("begin")
    c.ok("apply_actions", actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.5, "dy_mm": 0}}])
    assert env.board.txn is not None
    assert c.http("DELETE").status == 204
    assert env.board.txn is None


def test_mcp_layer_leaves_idle_transactions_to_the_board_session(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    c.ok("begin")
    env.clock.now += 11 * 60  # past the idle commit time, well inside the MCP session lifetime
    env.client().ok("list_sessions")  # any request triggers the reaper
    assert env.board.txn is not None  # only one place commits idle transactions: the board session


def test_internal_errors_are_reported_and_logged(
    client: McpClient, env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> Any:
        raise RuntimeError("secret board text")

    monkeypatch.setattr(env.board, "facts", boom)
    e = client.err("get_facts", "internal")
    assert "secret" not in e["message"]


def test_compact_violation_cuts_long_hints() -> None:
    v = {
        "id": "A:000000000000",
        "rule": "A",
        "tier": "SOFT",
        "hint": "x" * 500,
        "fix": [{"tool": "nudge", "args": {}}] * 3,
    }
    c = compact_violation(v, hint_limit=200, fix_limit=1)
    assert len(c["hint"]) == 200 and c["hint"].endswith("…") and c["truncated"] is True and len(c["fix"]) == 1


def test_only_propose_intent_writes_intent_and_nothing_approves() -> None:
    """The one tool that writes intent installs an agent's result through ``apply_agent_change`` (tests in
    ``test_planner_tools.py`` show it refuses an approved entry); no tool approves, exempts or locks."""
    words = ("intent", "approve", "approval", "propose", "exempt")
    assert [n for n in schemas.TOOL_NAMES if any(w in n for w in words)] == [
        "propose_intent",
        "propose_assembly",
    ]
    for t in schemas.TOOLS:
        props = t.input.get("properties", {})
        assert [p for p in props if "intent" in p and p not in ("intent_path", "expected_intent_hash")] == []
        assert [
            p for p in props if any(w in p for w in ("approve", "approval", "status", "provenance"))
        ] == []


def test_open_session_project_exclusions_reaches_the_session_spec(env: Env, tmp_path: Any) -> None:
    c = env.client()
    c.err("open_session", "invalid_arguments", mode="offline", board_path=str(BOARD), project_exclusions="no")
    c.ok("open_session", mode="offline", board_path=str(BOARD))
    assert env.boards[-1]._spec.project_exclusions is None  # absent: the daemon config decides (default on)

    sid = env.boards[-1].sid
    env.daemon.close_session(sid)
    c.ok("open_session", mode="offline", board_path=str(BOARD), project_exclusions=False)
    assert env.boards[-1]._spec.project_exclusions is False


def test_get_flow_hides_window_buttons_and_run_placer_starts_a_job(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    flow = c.ok("get_flow")
    assert flow["current"] == "plan"
    assert all(a["kind"] != "ui" for st in flow["stages"] for a in st["actions"])
    place = next(st for st in flow["stages"] if st["id"] == "place")
    assert place["status"] == "todo" and "C3" in place["summary"]
    assert c.ok("run_placer", mode="scratch", seed=3)["job"] == "job-1"
    assert env.board.placer_calls[-1][:2] == ("scratch", 3)
    assert env.board.placer_calls[-1][3] == 120.0
    assert env.board.placer_calls[-1][2].startswith("agent:")
    e = c.err("apply_actions", "not_implemented", actions=[{"tool": "run_placer", "args": {}}])
    assert "tool of its own" in e["message"]


def test_summary_and_run_placer_give_movable_and_warn_when_few_are_movable(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    board = c.ok("get_board_summary")["board"]
    assert board["movable"] == board["footprints"] - board["locked"] - board["held"]
    assert c.ok("get_board_summary")["pending_bulk_change"] is None
    out = c.ok("run_placer", mode="scratch")
    assert out["movable"] == board["movable"] and "warning" not in out
    for ref, p in env.board.parts.items():
        p["held"] = ref != "U1"
    env.board.pending_bulk = {"count": 12, "refs": ["C1"], "at": 1.0}
    assert c.ok("get_board_summary")["pending_bulk_change"]["count"] == 12
    out = c.ok("run_placer", mode="scratch")
    assert out["movable"] == 1 and out["pending_bulk_change"]["count"] == 12
    assert "copperlint window" in out["warning"] and "at once" in out["warning"]
    env.board.pending_bulk = None
    assert "are held" in c.ok("run_placer", mode="scratch")["warning"]
