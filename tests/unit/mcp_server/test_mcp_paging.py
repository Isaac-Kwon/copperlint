"""Summary-first paging, cursors, diffs against an earlier state, determinism, limits and accounting."""

from __future__ import annotations

import json
from typing import Any

from conftest import PAGE_BUDGET, Env, MakeEnv, McpClient
from mcp_fakes import default_parts

from copperlint.daemon.runtime import Config
from copperlint.mcp import paging


def many(n: int = 70) -> Any:
    return lambda: default_parts(n_caps=n)


def all_pages(c: McpClient, **args: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pages = [c.ok("get_lint_report", **args)]
    while pages[-1]["page"]["next_cursor"]:
        pages.append(c.ok("get_lint_report", cursor=pages[-1]["page"]["next_cursor"]))
    return pages, [v for p in pages for v in p["violations"]]


def test_first_page_has_summary_later_pages_do_not(make_env: MakeEnv) -> None:
    e = make_env(parts=many())
    c = e.client()
    e.open_board(c)
    pages, rows = all_pages(c, top=50)
    assert len(pages) > 1
    assert "summary" in pages[0] and all("summary" not in p for p in pages[1:])
    s = pages[0]["summary"]
    assert (
        s["hard"] == 2
        and s["by_rule"]["HARD-OVERLAP"]["count"] == 2
        and "magnitude_mm" in s["by_rule"]["HARD-OVERLAP"]
    )
    assert s["excluded_nets"] == ["+3V3", "GND"] and s["unknowns"] == 1 and s["coverage"]["checked"] == 14
    assert pages[0]["page"]["total"] == len(rows) == 72
    ids = [v["id"] for v in rows]
    assert len(ids) == len(set(ids))
    body = e.board.report()["body"]
    assert ids == [v["id"] for v in body["violations"]]  # report order, each once
    assert all(
        len(json.dumps(p, separators=(",", ":"), sort_keys=True, ensure_ascii=False)) <= PAGE_BUDGET
        for p in pages
    )
    assert pages[0]["violations"][0]["tier"] == "HARD"
    assert all("ids" not in v for v in rows)


def test_cursor_repeat_is_byte_identical_and_expires(make_env: MakeEnv) -> None:
    e = make_env(parts=many())
    c = e.client()
    e.open_board(c)
    first = c.ok("get_lint_report", top=50)
    cur = first["page"]["next_cursor"]
    a = c.rpc("tools/call", {"name": "get_lint_report", "arguments": {"cursor": cur}}).body
    b = c.rpc("tools/call", {"name": "get_lint_report", "arguments": {"cursor": cur}}).body
    ra, rb = json.loads(a), json.loads(b)
    assert ra.pop("id") != rb.pop("id") and ra == rb  # only the JSON-RPC ids differ
    # the board changes between pages: the cursor still serves the state it started on
    c.ok("apply_actions", actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.3, "dy_mm": 0}}])
    c.ok("get_lint_report", top=1)
    assert c.ok("get_lint_report", cursor=cur)["state_hash"] == first["state_hash"]
    for i in range(9):
        c.ok(
            "apply_actions",
            actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.01 * (i + 1), "dy_mm": 0}}],
        )
        c.ok("get_lint_report", top=1)
    assert c.err("get_lint_report", "cursor_expired", cursor=cur)["retryable"] is True


def test_filters_travel_with_the_cursor(make_env: MakeEnv) -> None:
    e = make_env(parts=many())
    c = e.client()
    e.open_board(c)
    pages, rows = all_pages(c, tier="SOFT", top=20, refs=["U1"])
    assert all(v["tier"] == "SOFT" and "U1" in v["refs"] for v in rows) and len(rows) == 70
    cur = pages[0]["page"]["next_cursor"]
    e1 = c.err("get_lint_report", "invalid_arguments", cursor=cur, tier="HARD", top=3)
    assert "start again without the cursor" in e1["message"] and "tier, top" in e1["message"]
    nxt = c.ok("get_lint_report", cursor=cur)
    assert "ignored_args" not in nxt and all(v["tier"] == "SOFT" for v in nxt["violations"])
    by_rule = c.ok("get_lint_report", rule=["HARD-OVERLAP"])
    assert by_rule["page"]["total"] == 2
    assert c.ok("get_lint_report", priority="P1", top=1)["page"]["total"] == 70
    inc = c.ok("get_lint_report", tier="HARD", include_ids=True)
    assert inc["violations"][0]["ids"]


def test_since_hash_diff_matches_set_difference(make_env: MakeEnv) -> None:
    e = make_env(parts=many(20))
    c = e.client()
    e.open_board(c)
    _, before_rows = all_pages(c, top=50)
    base = c.ok("get_lint_report", top=1)["state_hash"]
    # fix two decaps, break one overlap pair, and change one violation's cost
    c.ok(
        "apply_actions",
        actions=[
            {"tool": "move_to", "args": {"ref": "C11", "x_mm": 46.0, "y_mm": 50.0}},
            {"tool": "move_to", "args": {"ref": "C12", "x_mm": 46.0, "y_mm": 52.0}},
            {"tool": "nudge", "args": {"ref": "C5", "dx_mm": 1.0, "dy_mm": 0}},
        ],
    )
    _, after_rows = all_pages(c, top=50)
    out = c.ok("get_lint_report", since_hash=base, top=50)
    old = {v["id"]: v for v in before_rows}
    new = {v["id"]: v for v in after_rows}
    since = out["since"]
    assert since["available"] is True and since["base"] == base
    assert since["new"] == [i for i in new if i not in old]
    assert since["resolved"] == [i for i in old if i not in new]

    def value(v: dict[str, Any]) -> Any:
        return v.get("cost", v.get("magnitude_mm"))

    expected_changed = [i for i in new if i in old and value(old[i]) != value(new[i])]
    assert [x["id"] for x in since["changed"]] == expected_changed
    assert since["counts"] == {
        "new": len(since["new"]),
        "resolved": len(since["resolved"]),
        "changed": len(since["changed"]),
    }
    unknown = c.ok("get_lint_report", since_hash="sha256:" + "0" * 64)
    assert unknown["since"] == {"base": "sha256:" + "0" * 64, "available": False}
    again = c.ok("get_lint_report", cursor=out["page"]["next_cursor"]) if out["page"]["next_cursor"] else {}
    assert "since" not in again


def test_big_diff_degrades_to_counts_and_still_fits(make_env: MakeEnv) -> None:
    def parts() -> dict[str, Any]:
        p = default_parts(200)
        for r, v in p.items():
            if r.startswith("C"):
                v["w"] = v["h"] = 0.01
        return p

    e = make_env(parts=parts)
    c = e.client()
    e.open_board(c)
    base = c.ok("get_lint_report", top=1)["state_hash"]
    for i in range(1, 201):
        p = e.board.parts[f"C{i}"]
        p["x"], p["y"] = 46.5 + (i % 20) * 0.03, 50.0 + (i // 20) * 0.03
    out = c.ok("get_lint_report", since_hash=base, top=5)
    assert out["since"]["available"] is True and "new" not in out["since"]
    assert out["since"]["counts"]["resolved"] == 200 and out["violations"]


def test_long_hints_are_cut(make_env: MakeEnv) -> None:
    e = make_env()
    c = e.client()
    e.open_board(c)
    v = c.ok("get_lint_report", tier="SOFT", top=1)["violations"][0]
    assert len(v["hint"]) <= 200 and v["hint"].endswith("…") and v["truncated"] is True


def test_one_row_always_fits_even_with_huge_rows() -> None:
    rows = [{"x": "y" * 7000}, {"x": "z"}]
    n, out, fits = paging.fit_rows(lambda ch: {"rows": list(ch)}, rows, 10)
    assert n == 1 and not fits and out["rows"] == [rows[0]]
    n, out, fits = paging.fit_rows(lambda ch: {"rows": list(ch)}, [{"x": "a"}] * 3, 10)
    assert n == 3 and fits


def test_cursor_codec() -> None:
    cur = paging.encode_cursor("get_lint_report", "sha256:" + "ab" * 32, "deadbeef", 7, "s1")
    assert "=" not in cur
    d = paging.decode_cursor(cur, "get_lint_report", "s1")
    assert d == {"v": 1, "k": "get_lint_report", "s": "ab" * 8, "f": "deadbeef", "o": 7, "b": "s1"}
    import pytest

    from copperlint.daemon.errors import ServiceError

    for bad in ("", "!!", "e30", cur[:-3]):
        with pytest.raises(ServiceError) as ei:
            paging.decode_cursor(bad, "get_lint_report", "s1")
        assert ei.value.code == "cursor_invalid"
    with pytest.raises(ServiceError):
        paging.decode_cursor(cur, "get_components", "s1")
    with pytest.raises(ServiceError):
        paging.decode_cursor(cur, "get_lint_report", "s2")


# ---- determinism, limits, accounting --------------------------------------------------------------------


def transcript(e: Env) -> list[str]:
    c = e.client()
    e.open_board(c)
    out: list[str] = []

    def rec(name: str, **args: Any) -> dict[str, Any]:
        o, _ = c.call(name, **args)
        out.append(c.results[-1]["content"][0]["text"])
        return o

    rec("get_board_summary")
    rec("begin", label="x")
    state = rec("get_lint_report", top=3)
    for dx in (0.1, 0.2, 0.3):
        rec(
            "apply_actions",
            actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": dx, "dy_mm": 0}}],
            expected_state_hash=rec("get_board_summary")["state_hash"],
        )
    rec("commit")
    page = rec("get_lint_report", top=2, since_hash=state["state_hash"])
    rec("get_lint_report", cursor=page["page"]["next_cursor"])
    rec("get_components", refs=["C3"])
    return out


def test_two_fresh_daemons_give_identical_tool_texts(make_env: MakeEnv) -> None:
    a = transcript(make_env(parts=many(30)))
    b = transcript(make_env(parts=many(30)))
    assert a == b and len(a) > 10


def test_rate_limit_per_minute(make_env: MakeEnv) -> None:
    e = make_env(Config(mcp_calls_per_minute=5))
    c = e.client()
    for _ in range(5):
        c.ok("list_sessions")
    err = c.err("list_sessions", "rate_limited")
    assert err["retryable"] is True and err["details"]["retry_after_s"] >= 1
    other = e.client()
    other.ok("list_sessions")  # the limit is per MCP session
    e.clock.now += 61
    c.ok("list_sessions")


def test_default_limits_are_the_documented_ones() -> None:
    cfg = Config()
    assert (cfg.mcp_calls_per_minute, cfg.mcp_max_steps_per_txn, cfg.mcp_max_steps_per_session) == (
        240,
        50,
        1000,
    )


def test_accounting_per_mcp_session(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    c.ok("get_board_summary")
    c.ok("get_board_summary")
    c.ok("apply_actions", actions=[{"tool": "nudge", "args": {"ref": "C3", "dx_mm": 0.3, "dy_mm": 0}}])
    snap = env.daemon.mcp_sessions.snapshot()
    assert len(snap) == 1
    row = snap[0]
    assert row["mcp_session"] == c.session_id and row["board_sessions"] == ["s1"]
    assert row["calls_by_tool"]["get_board_summary"] == 2 and row["steps"] == 1
    assert row["chars_out"]["get_board_summary"] > 0 and row["chars_in"]["apply_actions"] > 0
    c.http("DELETE")
    assert env.daemon.mcp_sessions.snapshot() == []


def test_first_page_reports_override_counts(make_env: MakeEnv) -> None:
    e = make_env(parts=many())
    c = e.client()
    e.open_board(c)
    first = c.ok("get_lint_report", top=50)
    assert "overrides" in first["summary"]


def test_compact_violation_carries_limit_layer() -> None:
    from copperlint.mcp.tools import compact_violation

    v = {
        "id": "PROX-DECAP:x",
        "rule": "PROX-DECAP",
        "tier": "SOFT",
        "measured": 5.0,
        "limit": 4.0,
        "limit_source": {"layer": "board", "entry": "limits/1"},
    }
    out = compact_violation(v)
    assert out["limit_layer"] == "board" and out["limit_entry"] == "limits/1"
    assert "limit_source" not in out
    assert compact_violation(v, full=True)["limit_source"]["layer"] == "board"


def sim_row(i: int, link: bool = False) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": f"MS-CLK-ADC:sim:{i:012d}",
        "rule": "MS-CLK-ADC",
        "victim": f"AIN{i}",
        "aggressor": "CLK",
        "layers": ["F.Cu"],
        "coupled_mm": 9.0,
        "allow_mm": 10.0,
        "gap_mm": 0.3,
        "widths_mm": [0.2, 0.2],
        "at_mm": [0.0, 0.0],
        "reasons": ["near_allowance", "sensitive_victim"],
        "records": ["REC1"],
    }
    if link:
        row["link"] = "clocks/CLK1|U2.1"
    return row


def sim_id(i: int) -> str:
    return f"MS-CLK-ADC:sim:{i:012d}"


def sim_ids(c: McpClient, cursor: str) -> list[str]:
    """The ids of every needs-simulation row from ``cursor`` on, following ``needs_sim_next``."""
    out: list[str] = []
    nxt: str | None = cursor
    while nxt:
        page = c.ok("get_lint_report", cursor=nxt)
        assert page["violations"] == [] and page["page"]["next_cursor"] == page.get("needs_sim_next")
        out += [r["id"] for r in page["needs_sim"]]
        nxt = page.get("needs_sim_next")
    return out


def with_sims(n: int, monkeypatch: Any) -> None:
    from mcp_fakes import FakeBoard

    build = FakeBoard._build_report  # pyright: ignore[reportPrivateUsage]

    def patched(self: Any) -> dict[str, Any]:
        rep = build(self)
        rep["body"]["needs_sim"] = [sim_row(i, link=i == 0) for i in range(n)]
        return rep

    monkeypatch.setattr(FakeBoard, "_build_report", patched)


def test_needs_sim_first_page_rows_total_and_pointer(make_env: MakeEnv, monkeypatch: Any) -> None:
    e = make_env()
    with_sims(25, monkeypatch)
    c = e.client()
    e.open_board(c)
    out = c.ok("get_lint_report")
    assert out["needs_sim_total"] == 25 and len(out["needs_sim"]) == 10
    assert out["needs_sim"][0]["id"] == "MS-CLK-ADC:sim:000000000000"
    assert out["needs_sim"][0]["link"] == "clocks/CLK1|U2.1" and "link" not in out["needs_sim"][1]
    assert "needs_sim_next" in out["needs_sim_more"]
    rest = c.ok("get_lint_report", cursor=out["needs_sim_next"])
    assert [r["id"] for r in rest["needs_sim"]] == [sim_id(i) for i in range(10, 25)]
    assert rest["violations"] == [] and rest["needs_sim_total"] == 25
    assert rest["page"] == {"total": 25, "returned": 15, "next_cursor": None} and "needs_sim_next" not in rest
    summary = c.ok("get_lint_report", view="summary")
    assert "needs_sim" not in summary and summary["needs_sim_total"] == 25
    assert sim_ids(c, summary["needs_sim_next"]) == [sim_id(i) for i in range(25)]
    few = c.ok("get_lint_report", top=1)
    assert few["needs_sim_total"] == 25


def test_needs_sim_count_survives_a_busy_first_page(make_env: MakeEnv, monkeypatch: Any) -> None:
    e = make_env(parts=many())
    with_sims(25, monkeypatch)
    c = e.client()
    e.open_board(c)
    out = c.ok("get_lint_report", top=50)
    shown = out.get("needs_sim", [])
    assert out["needs_sim_total"] == 25 and len(shown) <= 10
    assert "needs_sim_more" in out  # 25 items never fit the first page
    assert all("id" in r for r in shown)
    # the rows the first page left out come through needs_sim_next, each once and in report order
    got = [r["id"] for r in shown] + sim_ids(c, out["needs_sim_next"])
    assert got == [sim_id(i) for i in range(25)]


def test_needs_sim_without_runs_writes_nothing(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    out = c.ok("get_lint_report")
    assert not any(k.startswith("needs_sim") for k in out)
    assert not any(k.startswith("needs_sim") for k in c.ok("get_lint_report", view="summary"))


def test_needs_sim_trimming_keeps_the_count_and_the_ids() -> None:
    from copperlint.mcp import tools

    body = {"needs_sim": [sim_row(i, link=True) for i in range(25)]}
    rows, total = tools._needs_sim(body)  # pyright: ignore[reportPrivateUsage]
    assert total == 25 and len(rows) == tools.SIM_ROWS
    short = tools._short_sim_rows(rows)  # pyright: ignore[reportPrivateUsage]
    assert all(set(r) == {"id", "rule", "victim", "aggressor", "link"} for r in short)
    assert [r["id"] for r in short] == [r["id"] for r in rows]
