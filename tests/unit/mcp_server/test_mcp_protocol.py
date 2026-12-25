"""Transport conformance: initialize, sessions, versions, framing, errors, security."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest
from conftest import LATEST, Env, MakeEnv, McpClient

from copperlint.daemon.runtime import Config
from copperlint.mcp import protocol, schemas
from copperlint.mcp.protocol import INSTRUCTIONS, SUPPORTED_VERSIONS


def test_initialize(env: Env) -> None:
    c = env.client(initialize=False)
    r = c.initialize()
    sid = r.headers["mcp-session-id"]
    assert len(sid) >= 32 and sid.isascii() and sid.isprintable()
    result = r.json()["result"]
    assert result["protocolVersion"] == LATEST
    assert result["capabilities"] == {"tools": {"listChanged": False}, "prompts": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "copperlint"
    assert result["instructions"] == INSTRUCTIONS and len(INSTRUCTIONS) <= 2000
    assert r.headers["content-type"].startswith("application/json")


def test_older_supported_and_unsupported_versions(env: Env) -> None:
    assert SUPPORTED_VERSIONS == ("2025-11-25", "2025-06-18")
    c = env.client(initialize=False)
    assert c.initialize("2025-06-18").json()["result"]["protocolVersion"] == "2025-06-18"
    c2 = env.client(initialize=False)
    assert c2.initialize("2024-11-05").json()["result"]["protocolVersion"] == LATEST


def test_session_header_rules(env: Env) -> None:
    c = env.client()
    no_header = c.rpc("ping", use_session=False)
    assert no_header.status == 400 and no_header.json()["error"]["code"] == -32600
    bogus = c.rpc("ping", use_session=False, headers={"Mcp-Session-Id": "nope"})
    assert bogus.status == 404
    assert c.rpc("ping").json()["result"] == {}
    good, c.version = c.version, "1999-01-01"
    assert c.rpc("ping").status == 400
    c.version = good
    # no version header: the negotiated one is assumed
    c.version = None
    assert c.rpc("ping").status == 200
    assert c.http("DELETE").status == 204
    assert c.rpc("ping").status == 404
    assert c.http("DELETE").status == 404


def test_framing_and_methods(env: Env) -> None:
    c = env.client()
    g = c.http("GET")
    assert g.status == 405 and g.headers["allow"] == "POST, DELETE"
    batch = c.http("POST", [{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
    assert batch.status == 400 and batch.json()["error"]["code"] == -32600
    bad = c.http("POST", b"{nope")
    assert bad.status == 400 and bad.json()["error"]["code"] == -32700
    note = c.http("POST", {"jsonrpc": "2.0", "method": "notifications/whatever"})
    assert note.status == 202 and note.body == b""
    resp = c.http("POST", {"jsonrpc": "2.0", "id": 5, "result": {}})
    assert resp.status == 202
    unknown = c.rpc("resources/list").json()
    assert unknown["error"]["code"] == -32601
    tool = c.rpc("tools/call", {"name": "nope", "arguments": {}}).json()
    assert tool["error"]["code"] == -32602
    args = c.rpc("tools/call", {"name": "list_sessions", "arguments": [1]}).json()
    assert args["error"]["code"] == -32602
    assert c.rpc("tools/call", {"name": "list_sessions"}).json()["result"]["isError"] is False
    not_json = c.http("POST", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Accept": "text/html"})
    assert not_json.status == 406


def test_tools_list_matches_catalogue(env: Env) -> None:
    c = env.client()
    tools = c.rpc("tools/list").json()["result"]["tools"]
    # 27 since similar tools were merged (begin/commit/rollback/revert_to -> transaction, render/clear
    # overlays -> overlays, preview_actions -> apply_actions dry_run, get_violation -> get_lint_report
    # violation); the old names are hidden aliases
    assert [t["name"] for t in tools] == list(schemas.TOOL_NAMES) and len(tools) == 28
    assert tools == json.loads(json.dumps(schemas.tool_list()))
    for t in tools:
        assert t["inputSchema"]["type"] == "object" and "outputSchema" not in t
    # the list is a fixed per-session cost: keep it small (it was 56 kB with output schemas)
    # raised from 29 500 for get_netgraph, the planner's netlist graph and plan check (planning harness);
    # the merges above (and an inline session schema) brought it from 30 866 to about 27 000 bytes
    assert len(json.dumps(tools, separators=(",", ":"))) < 31_000


def test_structured_content_flag_drops_structured_results(make_env: MakeEnv) -> None:
    e = make_env(Config(mcp_structured_content=False))
    c = e.client()
    res = c.rpc("tools/call", {"name": "list_sessions", "arguments": {}}).json()["result"]
    assert "structuredContent" not in res and json.loads(res["content"][0]["text"]) == {"sessions": []}


def test_cookie_never_authenticates_mcp(env: Env) -> None:
    redeemed = env.server.auth.redeem(env.server.auth.new_launch_code())
    assert redeemed is not None
    login = redeemed[0]
    c = McpClient(env.server.port, env.token)
    cookie = f"cl_ui_{env.server.port}={login.cookie}"
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    r = c.http("POST", ping, bearer=None, cookie=cookie)
    assert r.status == 401 and r.headers["www-authenticate"] == "Bearer"
    r = c.http("POST", ping, bearer=None, cookie=cookie, headers={"X-Copperlint-CSRF": login.csrf})
    assert r.status == 401


def test_bearer_origin_and_host(env: Env) -> None:
    c = env.client()
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert c.http("POST", ping, bearer=None).status == 401
    assert c.http("POST", ping, bearer="wrong").status == 401
    assert c.http("POST", ping, origin="http://evil.com").status == 403
    assert c.http("POST", ping, origin=f"http://127.0.0.1:{env.server.port}").status == 200
    assert c.http("POST", ping, host="evil.com").status == 421


def test_session_idle_expiry_and_cap(make_env: MakeEnv) -> None:
    # the daemon shares the clock: with its own idle exit on, its idle thread can see the 3 h jump first and
    # shut the daemon down (503) before the expired session answers 404
    e = make_env(Config(idle_exit_minutes=0))
    clients = []
    for _ in range(8):
        clients.append(e.client())
        e.clock.now += 1
    newest = e.client()  # ninth: evicts the longest idle (the first)
    assert clients[0].rpc("ping").status == 404
    assert newest.rpc("ping").status == 200
    e.clock.now += 3 * 3600
    assert newest.rpc("ping").status == 404  # idle expiry (2 h)


def test_cap_without_evictable_session(make_env: MakeEnv) -> None:
    e = make_env()
    for _ in range(8):
        e.client()
    for ms in e.server.mcp_handler._sessions.values():  # type: ignore[attr-defined]
        ms.explicit_txn = True
    r = McpClient(e.server.port, e.token).rpc("initialize", {"protocolVersion": LATEST}, use_session=False)
    assert r.status == 503


def test_parallel_calls_run_in_submission_order_and_sixth_is_rate_limited(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = env.client()
    env.open_board(c)
    gate = env.server.mcp_handler._gates[c.session_id]  # type: ignore[attr-defined]
    ran: list[int] = []
    started = threading.Event()
    release = threading.Event()
    real = protocol.call_tool

    def slow(env_: Any, ms: Any, name: str, args: dict[str, Any]) -> Any:
        ran.append(args["top"])
        started.set()
        release.wait(10)
        return real(env_, ms, name, args)

    monkeypatch.setattr(protocol, "call_tool", slow)
    threads = []
    for i in range(1, 6):
        cc = McpClient(env.server.port, env.token, c.session_id, c.version)
        t = threading.Thread(target=cc.call, args=("get_lint_report",), kwargs={"top": i})
        threads.append(t)
        t.start()
        if i == 1:
            assert started.wait(5)
        deadline = time.monotonic() + 5
        while len(gate.queue) < i and time.monotonic() < deadline:
            time.sleep(0.01)
    sixth = McpClient(env.server.port, env.token, c.session_id, c.version)
    out, err = sixth.call("get_board_summary")
    assert err and out["error"]["code"] == "rate_limited" and out["error"]["retryable"] is True
    release.set()
    for t in threads:
        t.join(10)
    assert ran == [1, 2, 3, 4, 5]


def test_waiting_call_can_be_cancelled(env: Env) -> None:
    c = env.client()
    env.open_board(c)
    ep = env.server.mcp_handler
    gate = ep._gates[c.session_id]  # type: ignore[attr-defined]
    real = ep.env.daemon.resolve_session  # type: ignore[attr-defined]
    release = threading.Event()
    started = threading.Event()

    def slow(sid: str | None):  # noqa: ANN202
        started.set()
        release.wait(5)
        return real(sid)

    ep.env.daemon.resolve_session = slow  # type: ignore[attr-defined,method-assign]
    box: dict[str, object] = {}

    def first() -> None:
        McpClient(env.server.port, env.token, c.session_id, c.version).call("get_board_summary")

    def second() -> None:
        cc = McpClient(env.server.port, env.token, c.session_id, c.version, next_id=77)
        box["r"] = cc.rpc("tools/call", {"name": "get_board_summary", "arguments": {}}).json()

    try:
        t1 = threading.Thread(target=first)
        t1.start()
        assert started.wait(5)
        t2 = threading.Thread(target=second)
        t2.start()
        deadline = time.monotonic() + 5
        while len(gate.queue) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        n = c.http(
            "POST", {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 77}}
        )
        assert n.status == 202
        t2.join(5)
        assert box["r"]["error"]["code"] == -32800  # type: ignore[index]
    finally:
        release.set()
        t1.join(10)
        ep.env.daemon.resolve_session = real  # type: ignore[attr-defined,method-assign]
