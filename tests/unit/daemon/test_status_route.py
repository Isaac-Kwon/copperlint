"""``GET /api/v1/status``: counts and states only."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from copperlint.daemon import desktop
from copperlint.daemon.service import SessionContext, SessionSpec

from .conftest import EXAMPLE_REPORT, FakeSession, MakeServer, Running
from .test_desktop_files import STATUS_JSON


class LiveStub(FakeSession):
    """A report stub that says it is a live session (the stub cannot attach to a KiCad)."""

    def __init__(self, spec: SessionSpec, ctx: SessionContext) -> None:
        super().__init__(SessionSpec("report", report_path=EXAMPLE_REPORT), ctx)

    def info(self) -> dict[str, Any]:
        return {**super().info(), "mode": "live", "connection": "connected", "board": {"name": "demo"}}


def test_status_has_the_contract_shape_and_counts(make_server: MakeServer) -> None:
    running: Running = make_server(factory=LiveStub)
    r = running.request("GET", "/api/v1/status")
    empty = r.json()
    assert r.status == 200 and set(empty) == set(json.loads(STATUS_JSON))
    assert empty["sessions"] == [] and empty["live_sessions"] == 0 and empty["window_logins"] == 0
    assert empty["setting_host"] is None and empty["this_kicad_session"] is None and empty["host"] == "cli"

    sock = "ipc:///tmp/kicad/api.sock"
    opened = running.request("POST", "/api/v1/sessions", body={"mode": "live", "kicad_socket": sock}).json()
    sid = opened["session"]
    desktop.write_host_setting(running.paths, "app", "app")
    running.daemon.mcp_sessions.update("secret-mcp-id", {})
    cookie, csrf = running.login()
    running.daemon.get_session(sid).idle = False  # type: ignore[attr-defined]  # pyright: ignore
    r = running.request("GET", f"/api/v1/status?kicad_socket={quote(sock, safe='')}")
    doc = r.json()
    assert doc["sessions"] == [{"board": "demo", "connection": "connected", "mode": "live", "session": sid}]
    assert doc["live_sessions"] == 1 and doc["mcp_clients"] == 1 and doc["window_logins"] == 1
    assert doc["busy"] is True and doc["busy_sessions"] == [sid]
    assert doc["this_kicad_session"] == sid and doc["setting_host"] == "app"
    assert doc["port"] == running.port
    for secret in (b"secret-mcp-id", cookie.encode(), csrf.encode(), running.token.encode()):
        assert secret not in r.body
    other = running.request("GET", "/api/v1/status?kicad_socket=ipc%3A%2F%2Fother").json()
    assert other["this_kicad_session"] is None


def test_status_needs_auth_and_checks_the_socket(running: Running) -> None:
    assert running.request("GET", "/api/v1/status", bearer=None).status == 401
    assert running.request("GET", "/api/v1/status?kicad_socket=a%00b").status == 400
    assert running.request("GET", "/api/v1/status?kicad_socket=" + "a" * 1025).status == 400


def test_health_names_the_host(running: Running) -> None:
    assert running.request("GET", "/api/v1/health").json()["host"] == "cli"
