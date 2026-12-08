"""The actor of an MCP connection: a readable prefix from ``clientInfo.name``, a random suffix, and no way
to pose as the daemon's own chat sessions or as a person."""

from __future__ import annotations

import re

import pytest
from conftest import Env, McpClient

from copperlint.mcp.protocol import ACTOR_PREFIX_MAX, agent_actor

ACTOR_RE = re.compile(r"^agent:([a-z0-9]+(-[a-z0-9]+)*-)?[0-9a-f]{8}$")


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("claude-code", "agent:claude-code-1a2b3c4d"),
        ("Claude Code", "agent:claude-code-1a2b3c4d"),
        ("  Cursor__IDE v1.2 ", "agent:cursor-ide-v1-2-1a2b3c4d"),
        ("planner", "agent:planner-1a2b3c4d"),
        ("chatgpt", "agent:chatgpt-1a2b3c4d"),  # not the reserved chat- prefix
        (None, "agent:1a2b3c4d"),
        ("", "agent:1a2b3c4d"),
        (42, "agent:1a2b3c4d"),
        ("클로드", "agent:1a2b3c4d"),  # nothing usable is left
    ],
)
def test_the_client_name_gives_a_readable_prefix(name: object, want: str) -> None:
    assert agent_actor(name, "1a2b3c4d") == want


@pytest.mark.parametrize(
    "name",
    [
        "chat",
        "Chat",
        "chat-c1",
        "CHAT c1",
        "chat:c1",
        "--chat--c1",
        "chat\u0000c1",
        "chat/../c1",
        "human:ui",
        "human",
        "agent:chat-c1",
        "x" * 500,
        "K" * 30,  # the Kelvin sign lowers to an ASCII k
    ],
)
def test_a_name_cannot_pose_as_a_chat_session_or_a_person(name: str) -> None:
    for _ in range(20):
        actor = agent_actor(name)
        assert actor.startswith("agent:") and not actor.startswith(("agent:chat-", "human:"))
        assert ACTOR_RE.match(actor), actor
        prefix = actor[len("agent:") : -9]
        assert len(prefix) <= ACTOR_PREFIX_MAX + 1  # the dash before the suffix
    assert agent_actor(name) != agent_actor(name)  # each connection gets its own suffix


def _initialize(c: McpClient, client_info: object) -> None:
    params: dict[str, object] = {"protocolVersion": "2025-06-18", "capabilities": {}}
    if client_info is not None:
        params["clientInfo"] = client_info
    r = c.rpc("initialize", params, use_session=False)
    assert r.status == 200, r.body
    c.session_id = r.headers["mcp-session-id"]
    c.version = r.json()["result"]["protocolVersion"]
    assert c.http("POST", {"jsonrpc": "2.0", "method": "notifications/initialized"}).status == 202


@pytest.mark.parametrize(
    ("info", "prefix"),
    [
        ({"name": "Claude Code", "version": "2"}, "agent:claude-code-"),
        ({"name": "chat-c1"}, None),
        ({"name": "human:ui"}, "agent:human-ui-"),
        ("not an object", None),
        (None, None),
    ],
)
def test_the_actor_reaches_the_board_session(env: Env, info: object, prefix: str | None) -> None:
    c = env.client(initialize=False)
    _initialize(c, info)
    sid = env.open_board(c)
    c.ok("begin", session=sid, label="t")
    owner = env.board.txn["owner"] if env.board.txn else None
    assert isinstance(owner, str) and ACTOR_RE.match(owner), owner
    assert not owner.startswith("agent:chat-") and c.session_id is not None and c.session_id not in owner
    if prefix is not None:
        assert owner.startswith(prefix)
    else:
        assert re.match(r"^agent:[0-9a-f]{8}$", owner)


def test_a_suffix_already_live_is_drawn_again(env: Env) -> None:
    from copperlint.mcp.protocol import McpEndpoint

    ep = McpEndpoint(env.daemon)
    draws = iter(["aaaaaaaa", "aaaaaaaa", "aaaaaaaa", "bbbbbbbb"])
    ep.actor_suffix = lambda: next(draws)
    params = {"protocolVersion": "2025-06-18", "clientInfo": {"name": "t"}}
    for i in range(2):
        assert ep._initialize(i, params).status == 200  # pyright: ignore[reportPrivateUsage]
    actors = sorted(m.actor_name or "" for m in ep._sessions.values())  # pyright: ignore[reportPrivateUsage]
    assert actors == ["agent:t-aaaaaaaa", "agent:t-bbbbbbbb"]
    ep.actor_suffix = lambda: "aaaaaaaa"  # every draw collides: a longer random suffix
    assert ep._initialize(3, params).status == 200  # pyright: ignore[reportPrivateUsage]
    third = {m.actor_name for m in ep._sessions.values()} - set(actors)  # pyright: ignore[reportPrivateUsage]
    (name,) = third
    assert name is not None and re.match(r"^agent:t-[0-9a-f]{16}$", name)
