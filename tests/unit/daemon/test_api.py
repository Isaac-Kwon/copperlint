"""UI API routes with the stub session (route table, paging, svg, sessions)."""

from __future__ import annotations

import json
import re

import pytest

from copperlint.daemon import api
from copperlint.daemon.wire import dumps
from copperlint.rules.report import page

from .conftest import BOARD, EXAMPLE_REPORT, Running

PARAMS = {"sid": "s1", "job": "job-1", "n": "1", "cid": "c1", "vid": "va-0123456789", "lid": "0123abcd"}


def _concrete(pattern: str) -> str:
    p = pattern.removesuffix(r"\Z")
    p = re.sub(r"\(\?P<(\w+)>[^)]*\)", lambda m: PARAMS[m.group(1)], p)
    return p.replace("\\", "")


def test_h1_every_route_exists_with_its_method_and_others_405(running: Running) -> None:
    running.open_report_session()
    by_path: dict[str, set[str]] = {}
    for r in api.ROUTES:
        by_path.setdefault(_concrete(r.pattern.pattern), set()).add(r.method)
    assert len(api.ROUTES) >= 35
    # the session delete goes last: it removes the session the other routes use
    for path, methods in sorted(by_path.items(), key=lambda kv: kv[0] == "/api/v1/sessions/s1"):
        for m in methods:
            if path.endswith("/shutdown"):
                continue
            resp = running.request(m, path, body={} if m == "POST" else None)
            code = resp.json().get("error", {}).get("code") if resp.body[:1] == b"{" else None
            assert resp.status != 405 and code not in ("not_found", "method_not_allowed"), (
                m,
                path,
                resp.status,
            )
        for other in {"GET", "POST", "DELETE", "PUT", "PATCH"} - methods:
            resp = running.request(other, path, body={} if other in ("POST", "PUT", "PATCH") else None)
            assert resp.status == 405, (other, path, resp.status)
    assert running.request("GET", "/api/v1/nothing").status == 404
    assert running.request("GET", "/api/v1/sessions/s1/nothing").status == 404
    assert (
        running.request("GET", "/other").status == 404
        or running.request("GET", "/other", bearer=None).status == 404
    )


def test_health_bootstrap_launch(running: Running) -> None:
    h = running.request("GET", "/api/v1/health").json()
    assert h["instance_id"] == running.daemon.instance_id and h["sessions"] == 0 and "version" in h
    cookie, csrf = running.login()
    b = running.request("GET", "/api/v1/bootstrap", bearer=None, cookie=cookie).json()
    assert b["csrf"] == csrf and b["limits"]["page_limit_max"] == 500 and b["active"] is None
    bearer = running.request("GET", "/api/v1/bootstrap").json()
    assert bearer["csrf"] is None and bearer["login"] is None  # bearer: no login, no login id
    assert b["login"] and b["launch"] == "browser" and h["launch"] == "browser"


def test_the_daemon_opens_the_window_on_the_report_session(running: Running) -> None:
    sid = running.open_report_session()
    r = running.request("POST", "/api/v1/window", body={"session": sid})
    assert r.status == 200 and r.json() == {"opened": True, "in": "browser"}
    assert len(running.opener.urls) == 1
    r = running.request("GET", running.opener.path(), bearer=None)
    assert r.status == 303 and r.headers["Location"] == f"/?session={sid}"
    running.clock.now += 3
    assert running.request("POST", "/api/v1/window", body={"session": "s99"}).status == 404
    assert len(running.opener.urls) == 1


def test_h2_same_board_same_sid(running: Running) -> None:
    a = running.open_report_session()
    b = running.open_report_session()
    assert a == b == "s1"
    assert len(running.sessions) == 1
    assert running.request("GET", "/api/v1/sessions").json()["sessions"][0]["session"] == "s1"
    assert running.request("DELETE", f"/api/v1/sessions/{a}").status == 200
    assert running.sessions[0].closed == 1
    assert running.request("GET", f"/api/v1/sessions/{a}/state").status == 404


def test_h3_report_pages_concatenate_and_filters(running: Running) -> None:
    sid = running.open_report_session()
    full = json.loads(EXAMPLE_REPORT.read_text(encoding="utf-8"))
    total = len(full["body"]["violations"])
    got: list[dict] = []  # type: ignore[type-arg]
    offset = 0
    while True:
        p = running.request("GET", f"/api/v1/sessions/{sid}/report?offset={offset}&limit=1").json()
        got += p["body"]["violations"]
        assert p["body"]["page"]["total"] == total
        if p["body"]["page"]["next_offset"] is None:
            break
        offset = p["body"]["page"]["next_offset"]
    assert got == full["body"]["violations"]
    p = running.request("GET", f"/api/v1/sessions/{sid}/report?tier=HARD").json()
    assert all(v["tier"] == "HARD" for v in p["body"]["violations"])
    assert p["body"]["page"]["total"] == len(p["body"]["violations"])
    p = running.request("GET", f"/api/v1/sessions/{sid}/report?rule=NO-SUCH").json()
    assert p["body"]["violations"] == [] and p["body"]["page"]["total"] == 0
    assert running.request("GET", f"/api/v1/sessions/{sid}/report?limit=501").status == 400
    assert running.request("GET", f"/api/v1/sessions/{sid}/report?limit=abc").status == 400
    assert running.request("GET", f"/api/v1/sessions/{sid}/report?offset=-1").status == 400
    assert running.request("GET", f"/api/v1/sessions/{sid}/report.json").json() == full
    assert page(full, 0, 500)["body"]["page"]["total"] == total


def test_report_json_has_session_envelope_for_board(running: Running) -> None:
    r = running.request("POST", "/api/v1/sessions", body={"mode": "offline", "board_path": str(BOARD)})
    assert r.status == 200, r.body
    info = r.json()
    assert info["mode"] == "offline" and info["board"]["footprints"] > 0
    rep = running.request("GET", f"/api/v1/sessions/{info['session']}/report.json").json()
    assert rep["envelope"]["session"] == info["session"]
    svg1 = running.request("GET", f"/api/v1/sessions/{info['session']}/board.svg?width=400")
    svg2 = running.request("GET", f"/api/v1/sessions/{info['session']}/board.svg?width=400")
    assert svg1.status == 200 and svg1.body == svg2.body and b"<svg" in svg1.body[:200]
    from copperlint.io.kicad_file.reader import load_board
    from copperlint.render.report import marks_from_report
    from copperlint.render.svg import RenderOptions, render_svg

    read = load_board(BOARD)
    direct = render_svg(
        read.static, read.placement, read.routing, marks_from_report(rep), RenderOptions(width_px=400)
    )
    assert svg1.body == direct.encode("utf-8")
    assert svg1.headers["Content-Type"].startswith("image/svg+xml")
    assert svg1.headers["Content-Security-Policy"] == "default-src 'none'; style-src 'unsafe-inline'"
    assert (
        running.request("GET", f"/api/v1/sessions/{info['session']}/board.svg?focus=NOPE:000000000000").status
        == 404
    )
    assert running.request("GET", f"/api/v1/sessions/{info['session']}/board.svg?width=100").status == 400
    assert running.request("GET", f"/api/v1/sessions/{info['session']}/board.svg?side=left").status == 400
    base = f"/api/v1/sessions/{info['session']}/board.svg"
    assert running.request("GET", f"{base}?omit={'x' * 201}").status == 400  # too long


def test_stub_writes_are_not_implemented_or_read_only(running: Running) -> None:
    sid = running.open_report_session()
    r = running.request("POST", f"/api/v1/sessions/{sid}/export", body={})
    assert r.status == 501 and r.json()["error"]["code"] == "not_implemented"
    assert running.request("POST", f"/api/v1/sessions/{sid}/select", body={"ids": 5}).status == 400
    assert running.request("POST", f"/api/v1/sessions/{sid}/revert", body={"checkpoint": -1}).status == 400
    assert running.request("POST", "/api/v1/ui/visibility", body={"visible": "yes"}).status == 400
    assert running.request("POST", "/api/v1/ui/visibility", body={"visible": True}).json() == {"ok": True}
    bad = {"visible": True, "window": "x" * 65}
    assert running.request("POST", "/api/v1/ui/visibility", body=bad).status == 400
    ok = {"visible": False, "window": "w1"}
    assert running.request("POST", "/api/v1/ui/visibility", body=ok).json() == {"ok": True}


def test_error_envelope_shape(running: Running) -> None:
    r = running.request("GET", "/api/v1/sessions/s9/state")
    assert r.json() == {
        "error": {"code": "unknown_session", "message": "no session 's9'", "retryable": False}
    }
    assert dumps(r.json()) == r.body  # sorted, compact


def test_mcp_route_speaks_json_rpc(running: Running) -> None:
    r = running.request("POST", "/mcp", body={})
    assert r.status == 400
    assert r.json()["error"]["code"] == -32600
    assert running.request("PUT", "/mcp", body={}).status == 405


@pytest.mark.parametrize(
    "path", ["/api/v1/sessions/s1/state", "/api/v1/mcp-sessions", "/api/v1/kicad/instances"]
)
def test_reads_with_cookie(running: Running, path: str) -> None:
    running.open_report_session()
    cookie, _ = running.login()
    assert running.request("GET", path, bearer=None, cookie=cookie).status == 200
