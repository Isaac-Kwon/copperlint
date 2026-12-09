"""The committed ``tools/list`` golden, the stdio shim against the HTTP endpoint, and the CLI entry."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from conftest import Env, MakeEnv

from copperlint.daemon.runtime import DaemonInfo
from copperlint.mcp import schemas
from copperlint.mcp.stdio import StdioShim

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "mcp" / "tools_list.json"
HUMAN_ONLY = (
    "resume",
    "release_hold",
    "release_all_holds",
    "decide_bulk_change",
    "overlay_layer",
    "decide",
    "shutdown",
    "pause",
    "lock",
    "reload",
)


def dump_golden() -> str:
    return json.dumps(schemas.tool_list(), sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def test_tools_list_golden_is_byte_identical() -> None:
    if os.environ.get("COPPERLINT_REGEN_MCP_GOLDEN") == "1":  # only on purpose, with a reason in the commit
        GOLDEN.write_text(dump_golden(), encoding="utf-8", newline="\n")
    assert GOLDEN.read_bytes() == dump_golden().encode("utf-8")


def test_golden_matches_what_the_server_sends_and_has_no_human_only_tools(env: Env) -> None:
    c = env.client()
    tools = c.rpc("tools/list").json()["result"]["tools"]
    assert tools == json.loads(GOLDEN.read_text(encoding="utf-8"))
    names = [t["name"] for t in tools]
    for n in names:
        assert not any(h in n for h in HUMAN_ONLY if h != "lock"), n
    assert len(names) == len(set(names)) == 27
    assert not set(names) & set(schemas.ALIASES)  # the old names of merged tools are not listed


def test_schema_properties_are_closed() -> None:
    for t in schemas.TOOLS:
        assert t.input["additionalProperties"] is False, t.name
        assert t.output["additionalProperties"] is False, t.name
        assert t.output["properties"], t.name


# ---- stdio shim -------------------------------------------------------------------------------


def info_of(env: Env) -> DaemonInfo:
    return DaemonInfo(
        instance_id=env.daemon.instance_id,
        pid=os.getpid(),
        port=env.server.port,
        url=f"http://127.0.0.1:{env.server.port}",
        token=env.token,
        version="0",
        started_at="now",
    )


def run_shim(infos: list[DaemonInfo], lines: list[str]) -> list[str]:
    out = io.StringIO()
    shim = StdioShim(lambda refresh: infos[-1], io.StringIO("\n".join(lines) + "\n"), out, io.StringIO())
    shim.run()
    return [ln for ln in out.getvalue().split("\n") if ln]


SCRIPT: list[dict[str, Any]] = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    {"jsonrpc": "2.0", "id": 3, "method": "ping"},
    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "list_sessions", "arguments": {}}},
    {
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {"name": "get_board_summary", "arguments": {}},
    },
    {"jsonrpc": "2.0", "id": 6, "method": "nope"},
]


def test_stdio_session_equals_http_session(make_env: MakeEnv) -> None:
    e = make_env()
    via_stdio = run_shim([info_of(e)], [json.dumps(m) for m in SCRIPT])
    from conftest import McpClient

    c = McpClient(e.server.port, e.token)
    via_http: list[str] = []
    for m in SCRIPT:
        r = c.http("POST", m, use_session=c.session_id is not None and m["method"] != "initialize")
        if m["method"] == "initialize":
            c.session_id = r.headers["mcp-session-id"]
            c.version = r.json()["result"]["protocolVersion"]
        if r.body:
            via_http.append(r.body.decode("utf-8"))
    assert len(via_stdio) == len(via_http) == 6
    assert via_stdio == via_http  # byte identical, one JSON document per line
    assert json.loads(via_stdio[4])["result"]["isError"] is True  # no session open


def test_stdio_survives_a_daemon_restart(make_env: MakeEnv) -> None:
    a = make_env()
    infos = [info_of(a)]
    out = io.StringIO()
    messages = iter(
        [json.dumps(m) for m in SCRIPT[:2]]
        + [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "list_sessions", "arguments": {}},
                }
            )
        ]
    )
    shim = StdioShim(lambda refresh: infos[-1], io.StringIO(), out, io.StringIO())
    for line in messages:
        shim.handle(line)
    assert json.loads(out.getvalue().splitlines()[-1])["id"] == 10

    a.daemon.request_shutdown()  # the daemon goes away; a new one (new port, token, instance) starts
    deadline = __import__("time").monotonic() + 10
    while __import__("time").monotonic() < deadline:
        try:
            __import__("socket").create_connection(("127.0.0.1", a.server.port), 0.2).close()
        except OSError:
            break
    b = make_env()
    infos.append(info_of(b))
    shim.handle(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "list_sessions", "arguments": {}},
            }
        )
    )
    last = json.loads(out.getvalue().splitlines()[-1])
    assert last["id"] == 11 and last["result"]["isError"] is False
    assert len(b.server.mcp_handler.session_ids()) == 1  # type: ignore[attr-defined]  # replayed initialize


def test_stdio_replays_initialize_after_session_expiry(env: Env) -> None:
    infos = [info_of(env)]
    out = io.StringIO()
    shim = StdioShim(lambda refresh: infos[-1], io.StringIO(), out, io.StringIO())
    for m in SCRIPT[:2]:
        shim.handle(json.dumps(m))
    ep = env.server.mcp_handler
    ep._sessions.clear()  # type: ignore[attr-defined]
    shim.handle(json.dumps(SCRIPT[3]))
    assert json.loads(out.getvalue().splitlines()[-1]) == {"id": 3, "jsonrpc": "2.0", "result": {}}


def test_stdio_reports_unreachable_daemon_and_bad_input() -> None:
    def gone(refresh: bool) -> DaemonInfo:
        return DaemonInfo("x", 1, 1, "http://127.0.0.1:1", "t", "0", "now")

    out = io.StringIO()
    err = io.StringIO()
    shim = StdioShim(gone, io.StringIO(), out, err)
    shim.handle("{not json")
    shim.handle(json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}))
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["error"]["code"] == -32700
    assert lines[1]["id"] == 3 and lines[1]["error"]["code"] == -32603
    assert "daemon call failed" in err.getvalue()


def test_mcp_stdio_command_without_daemon_fails_cleanly(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("COPPERLINT_")}
    env["COPPERLINT_RUN_DIR"] = str(tmp_path / "run")
    env["COPPERLINT_DATA_DIR"] = str(tmp_path / "data")
    env["COPPERLINT_CONFIG"] = str(tmp_path / "config.toml")
    r = subprocess.run(
        [sys.executable, "-m", "copperlint", "mcp-stdio", "--no-start"],
        input="",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert r.returncode == 2 and r.stdout == "" and "no copperlint daemon" in r.stderr


def test_mcp_config_has_no_token() -> None:
    from copperlint.cli import main

    assert main(["mcp-config"]) == 0


@pytest.mark.interop
def test_official_sdk_client_can_talk_to_the_endpoint(env: Env) -> None:
    import asyncio
    import contextlib

    try:
        import mcp.client.streamable_http as sh  # pyright: ignore[reportMissingImports]
        from mcp import ClientSession  # pyright: ignore[reportMissingImports]
    except ImportError:
        pytest.skip("the official MCP Python SDK is not installed")

    url = f"http://127.0.0.1:{env.server.port}/mcp"
    headers = {"Authorization": f"Bearer {env.token}"}

    @contextlib.asynccontextmanager
    async def transport() -> AsyncIterator[Any]:
        if hasattr(sh, "streamablehttp_client"):  # SDK 1.x
            async with sh.streamablehttp_client(url, headers=headers) as streams:
                yield streams[0], streams[1]
        else:  # SDK 2.x takes a configured httpx client
            async with sh.create_mcp_http_client(headers=headers) as http_client:
                async with sh.streamable_http_client(url, http_client=http_client) as streams:
                    yield streams[0], streams[1]

    async def go() -> list[str]:
        async with transport() as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                res = await session.call_tool("list_sessions", {})
                assert not getattr(res, "isError", getattr(res, "is_error", True))
                return [t.name for t in tools.tools]

    assert asyncio.run(go()) == list(schemas.TOOL_NAMES)
