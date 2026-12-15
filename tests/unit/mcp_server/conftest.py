"""Fixtures for the MCP tests: an in-process daemon server on a loopback port with a fake board session."""

from __future__ import annotations

import http.client
import json
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from mcp_fakes import BOARD, FakeBoard

from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.server import DaemonServer
from copperlint.daemon.service import Daemon, SessionContext, SessionSpec
from copperlint.mcp import schemas

PAGE_BUDGET = 6000
LATEST = "2025-11-25"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Http:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        """The JSON-RPC answer; of a short event stream (a notification first), its last message."""
        if self.headers.get("content-type", "").startswith("text/event-stream"):
            from copperlint.mcp.stdio import sse_messages

            return json.loads(sse_messages(self.body.decode("utf-8"))[-1])
        return json.loads(self.body)


@dataclass
class McpClient:
    port: int
    token: str
    session_id: str | None = None
    version: str | None = None
    next_id: int = 1
    results: list[dict[str, Any]] = field(default_factory=lambda: [])
    path: str = "/mcp"
    """The endpoint with its query (``/mcp?profile=planner``)."""

    def http(self, *args: Any, **kw: Any) -> Http:
        """One request; a connection refused or reset before any answer (a loaded machine) is retried."""
        for attempt in range(4):
            try:
                return self._http_once(*args, **kw)
            except (ConnectionError, TimeoutError):
                if attempt == 3:
                    raise
                time.sleep(0.2 * (attempt + 1))
        raise AssertionError("unreachable")

    def _http_once(
        self,
        method: str,
        body: bytes | dict[str, Any] | list[Any] | None = None,
        *,
        headers: dict[str, str] | None = None,
        bearer: str | None = "default",
        use_session: bool = True,
        origin: str | None = None,
        host: str | None = None,
        cookie: str | None = None,
    ) -> Http:
        # a tool may wait up to 55 s (``wait_s``) for its job; a shorter socket timeout resends a write that
        # already ran (an auto run then finds its step budget used)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
        try:
            conn.putrequest(method, self.path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host or f"127.0.0.1:{self.port}")
            tok = self.token if bearer == "default" else bearer
            if tok is not None:
                conn.putheader("Authorization", f"Bearer {tok}")
            if origin:
                conn.putheader("Origin", origin)
            if cookie:
                conn.putheader("Cookie", cookie)
            data = b""
            if isinstance(body, bytes):
                data = body
            elif body is not None:
                data = json.dumps(body).encode()
            if method == "POST":
                conn.putheader("Content-Type", "application/json")
                if "Accept" not in (headers or {}):
                    conn.putheader("Accept", "application/json, text/event-stream")
                conn.putheader("Content-Length", str(len(data)))
            if use_session and self.session_id:
                conn.putheader("Mcp-Session-Id", self.session_id)
            if use_session and self.version:
                conn.putheader("MCP-Protocol-Version", self.version)
            for k, v in (headers or {}).items():
                conn.putheader(k, v)
            conn.endheaders(data if data else None)
            r = conn.getresponse()
            return Http(r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
        finally:
            conn.close()

    def rpc(self, method: str, params: dict[str, Any] | None = None, **kw: Any) -> Http:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        self.next_id += 1
        if params is not None:
            msg["params"] = params
        return self.http("POST", msg, **kw)

    def initialize(self, version: str = LATEST) -> Http:
        r = self.rpc(
            "initialize",
            {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
            use_session=False,
        )
        assert r.status == 200, r.body
        self.session_id = r.headers["mcp-session-id"]
        self.version = r.json()["result"]["protocolVersion"]
        n = self.http("POST", {"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert n.status == 202
        return r

    def call(self, name: str, **arguments: Any) -> tuple[dict[str, Any], bool]:
        """tools/call; checks the result shape, the size budget and the output schema."""
        r = self.rpc("tools/call", {"name": name, "arguments": arguments})
        assert r.status == 200, r.body
        doc = r.json()
        assert "result" in doc, doc
        res = doc["result"]
        text = res["content"][0]["text"]
        assert len(text) <= PAGE_BUDGET, (name, len(text))
        out = res["structuredContent"]
        assert text == json.dumps(out, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        jsonschema.Draft202012Validator(schemas.output_schema(name)).validate(out)
        self.results.append(res)
        return out, bool(res["isError"])

    def ok(self, name: str, **arguments: Any) -> dict[str, Any]:
        out, err = self.call(name, **arguments)
        assert not err, out
        return out

    def err(self, name: str, code: str | None = None, **arguments: Any) -> dict[str, Any]:
        out, err = self.call(name, **arguments)
        assert err, out
        if code is not None:
            assert out["error"]["code"] == code, out
        return out["error"]


@dataclass
class Env:
    server: DaemonServer
    daemon: Daemon
    token: str
    clock: Clock
    boards: list[FakeBoard]

    def client(self, initialize: bool = True) -> McpClient:
        c = McpClient(self.server.port, self.token)
        if initialize:
            c.initialize()
        return c

    @property
    def board(self) -> FakeBoard:
        return self.boards[0]

    def open_board(self, client: McpClient) -> str:
        out = client.ok("open_session", mode="offline", board_path=str(BOARD))
        return out["session"]


MakeEnv = Callable[..., Env]


@pytest.fixture
def make_env(tmp_path: Path) -> Iterator[MakeEnv]:
    started: list[tuple[Env, Any]] = []

    def make(config: Config | None = None, parts: Callable[[], dict[str, Any]] | None = None) -> Env:
        paths = Paths(tmp_path / f"run{len(started)}", tmp_path / "data", tmp_path / "config.toml")
        clock = Clock()
        boards: list[FakeBoard] = []

        def factory(spec: SessionSpec, ctx: SessionContext) -> FakeBoard:
            b = FakeBoard(spec, ctx, parts() if parts else None)
            boards.append(b)
            return b

        daemon = Daemon(
            paths, config or Config(), instance_id=secrets.token_hex(4), session_factory=factory, clock=clock
        )
        token = secrets.token_urlsafe(32)
        server = DaemonServer(daemon, token, clock=clock)
        thread = server.start_in_thread()
        env = Env(server, daemon, token, clock, boards)
        started.append((env, thread))
        return env

    yield make
    for env, _ in started:
        env.daemon.request_shutdown()
    for _, thread in started:
        thread.join(10)


@pytest.fixture
def env(make_env: MakeEnv) -> Env:
    return make_env()


@pytest.fixture
def client(env: Env) -> McpClient:
    c = env.client()
    env.open_board(c)
    return c
