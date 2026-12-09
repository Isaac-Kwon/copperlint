"""Fixtures for the daemon tests: an in-process server on an ephemeral port and a raw HTTP client."""

from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.server import DaemonServer
from copperlint.daemon.service import Daemon, SessionContext, SessionFactory, SessionSpec
from copperlint.daemon.stub import StubSession

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE_REPORT = ROOT / "schemas" / "examples" / "report.example.json"
BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"
UNSET: Any = object()


@dataclass
class Resp:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)

    def all_headers(self) -> list[tuple[str, str]]:
        return list(self.headers.items())


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeOpener:
    """Stands in for the person's browser: records each launch link the daemon opens (no real browser)."""

    def __init__(self) -> None:
        self.urls: list[str] = []
        self.fail = False

    def __call__(self, url: str) -> str:
        if self.fail:
            raise OSError("no browser here")
        self.urls.append(url)
        return "fake-opener"

    def path(self, i: int = -1) -> str:
        """The link's path and query, to follow it on the test server."""
        return "/" + self.urls[i].split("/", 3)[3]


class FakeSession(StubSession):
    """Report-mode stub that records ``close`` and can pretend to be busy."""

    def __init__(self, spec: SessionSpec, ctx: SessionContext) -> None:
        super().__init__(spec, ctx)
        self.closed = 0
        self.idle = True

    def is_idle(self) -> bool:
        return self.idle

    def close(self) -> None:
        self.closed += 1


@dataclass
class Running:
    server: DaemonServer
    daemon: Daemon
    token: str
    clock: FakeClock
    paths: Paths
    opener: FakeOpener = field(default_factory=FakeOpener)
    sessions: list[FakeSession] = field(default_factory=lambda: [])
    responses: list[Resp] = field(default_factory=lambda: [])
    thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.server.port

    def request(self, method: str, path: str, **kw: Any) -> Resp:
        """One request. A connection refused or reset before an answer arrived (a loaded machine, or a
        server that answered 413 and closed while the body was still being sent) is retried."""
        for attempt in range(4):
            try:
                return self._request_once(method, path, **kw)
            except (ConnectionError, TimeoutError):
                if attempt == 3:
                    raise
                time.sleep(0.2 * (attempt + 1))
        raise AssertionError("unreachable")

    def _request_once(
        self,
        method: str,
        path: str,
        *,
        body: bytes | dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        host: str | None | Any = UNSET,
        origin: str | None = None,
        bearer: str | None | Any = UNSET,
        cookie: str | None = None,
        csrf: str | None = None,
        content_type: str | None | Any = UNSET,
        timeout: float = 10.0,
    ) -> Resp:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            h = f"127.0.0.1:{self.port}" if host is UNSET else host
            if h is not None:
                conn.putheader("Host", h)
            if origin is not None:
                conn.putheader("Origin", origin)
            tok = self.token if bearer is UNSET else bearer
            if tok is not None:
                conn.putheader("Authorization", f"Bearer {tok}")
            if cookie is not None:
                conn.putheader("Cookie", f"cl_ui_{self.port}={cookie}")
            if csrf is not None:
                conn.putheader("X-Copperlint-CSRF", csrf)
            data = b""
            if isinstance(body, dict):
                data = json.dumps(body).encode()
            elif body is not None:
                data = body
            ct = (
                ("application/json" if (data or method == "POST") else None)
                if content_type is UNSET
                else content_type
            )
            if ct is not None:
                conn.putheader("Content-Type", ct)
            for k, v in (headers or {}).items():
                conn.putheader(k, v)
            if data or method in ("POST", "PUT"):
                conn.putheader("Content-Length", str(len(data)))
            conn.endheaders(data if data else None)
            r = conn.getresponse()
            resp = Resp(r.status, {k: v for k, v in r.getheaders()}, r.read())
        finally:
            conn.close()
        assert not any(k.lower().startswith("access-control-") for k in resp.headers), resp.headers
        self.responses.append(resp)
        return resp

    def login(self, session: str | None = None) -> tuple[str, str]:
        """A window login made in-process (no bearer route hands out a code): returns (cookie value, csrf)."""
        code = self.server.auth.new_launch_code(session)
        r = self.request("GET", f"/launch?code={code}", bearer=None)
        assert r.status == 303, r.body
        m = re.match(
            rf"cl_ui_{self.port}=([^;]+); HttpOnly; SameSite=Strict; Path=/", r.headers["Set-Cookie"]
        )
        assert m
        cookie = m.group(1)
        csrf = self.request("GET", "/api/v1/bootstrap", bearer=None, cookie=cookie).json()["csrf"]
        return cookie, csrf

    def open_report_session(self) -> str:
        r = self.request(
            "POST", "/api/v1/sessions", body={"mode": "report", "report_path": str(EXAMPLE_REPORT)}
        )
        assert r.status == 200, r.body
        return r.json()["session"]


MakeServer = Callable[..., Running]


@pytest.fixture
def make_server(tmp_path: Path) -> Iterator[MakeServer]:
    started: list[Running] = []

    def make(
        config: Config | None = None, factory: SessionFactory | None = None, **server_kw: Any
    ) -> Running:
        paths = Paths(tmp_path / f"run{len(started)}", tmp_path / "data", tmp_path / "config.toml")
        cfg = config or Config()
        clock = FakeClock()
        box: list[FakeSession] = []

        def fac(spec: SessionSpec, ctx: SessionContext) -> FakeSession:
            s = FakeSession(spec, ctx)
            box.append(s)
            return s

        daemon = Daemon(
            paths, cfg, instance_id=secrets.token_hex(4), session_factory=factory or fac, clock=clock
        )
        token = secrets.token_urlsafe(32)
        opener = FakeOpener()
        server = DaemonServer(daemon, token, clock=clock, opener=opener, **server_kw)
        run = Running(server, daemon, token, clock, paths, opener, box)
        run.thread = server.start_in_thread()
        started.append(run)
        return run

    yield make
    for run in started:
        run.daemon.request_shutdown()
    for run in started:
        if run.thread is not None:
            run.thread.join(10)


@pytest.fixture
def running(make_server: MakeServer) -> Running:
    return make_server()


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in list(os.environ):
        if k.startswith("COPPERLINT_"):
            monkeypatch.delenv(k)
