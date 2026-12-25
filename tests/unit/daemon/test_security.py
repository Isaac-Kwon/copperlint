"""Security acceptance: Host, Origin, bearer, launch code, CSRF, traversal, paths, headers, body limits."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.runtime import Config, ConfigError
from copperlint.daemon.security import HTML_CSP, validate_client_path, validate_export_dest

from .boards import wait_for
from .conftest import BOARD, EXAMPLE_REPORT, Running

FIXED = (
    "Cache-Control",
    "X-Content-Type-Options",
    "Referrer-Policy",
    "Cross-Origin-Resource-Policy",
    "Cross-Origin-Opener-Policy",
    "X-Frame-Options",
)


def test_s1_host_config_refused() -> None:
    Config(host="127.0.0.1").validate()
    Config(host="localhost").validate()
    for bad in ("0.0.0.0", "192.168.1.5", "::1", ""):
        with pytest.raises(ConfigError):
            Config(host=bad).validate()


def test_s1_socket_bound_to_loopback(running: Running) -> None:
    assert running.server.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize("path", ["/", "/launch?code=x", "/api/v1/health", "/events", "/mcp"])
@pytest.mark.parametrize(
    "host",
    [
        "evil.com",
        "127.0.0.1.evil.com:{p}",
        "localhost:{other}",
        "[::1]:{p}",
        "127.0.0.1",
        "127.0.0.1:{other}",
        None,
    ],
)
def test_s2_bad_host_is_421(running: Running, path: str, host: str | None) -> None:
    h = host.format(p=running.port, other=running.port + 1) if host else None
    r = running.request("GET", path, host=h)
    assert r.status == 421


def test_s2_good_hosts_pass(running: Running) -> None:
    for h in (f"127.0.0.1:{running.port}", f"localhost:{running.port}"):
        assert running.request("GET", "/api/v1/health", host=h).status == 200


def _bad_origins(port: int) -> list[str]:
    return [
        "http://evil.com",
        "null",
        f"http://127.0.0.1:{port + 1}",
        f"https://127.0.0.1:{port}",
        "http://localhost",
    ]


def test_s3_origin_spoof(running: Running) -> None:
    cookie, csrf = running.login()
    sid = running.open_report_session()
    for origin in _bad_origins(running.port):
        assert (
            running.request("GET", "/api/v1/health", bearer=None, cookie=cookie, origin=origin).status == 403
        )
        r = running.request(
            "POST",
            f"/api/v1/sessions/{sid}/lint",
            body={},
            bearer=None,
            cookie=cookie,
            csrf=csrf,
            origin=origin,
        )
        assert r.status == 403
        assert running.request("GET", "/events", bearer=None, cookie=cookie, origin=origin).status == 403
        assert running.request("POST", "/mcp", body={}, origin=origin).status == 403


def test_s3_allowed_origins_pass(running: Running) -> None:
    for o in (f"http://127.0.0.1:{running.port}", f"http://localhost:{running.port}"):
        assert running.request("GET", "/api/v1/health", origin=o).status == 200


def test_s4_missing_or_wrong_token_is_401(running: Running) -> None:
    for path, method in [
        ("/api/v1/health", "GET"),
        ("/api/v1/sessions", "GET"),
        ("/mcp", "POST"),
        ("/api/v1/bootstrap", "GET"),
    ]:
        for bearer in (None, "wrong", running.token[:-1] + "x", ""):
            r = running.request(method, path, bearer=bearer, body={} if method == "POST" else None)
            assert r.status == 401, (path, bearer)
            assert r.headers["WWW-Authenticate"] == "Bearer"
    r = running.request("GET", f"/api/v1/health?token={running.token}", bearer=None)
    assert r.status == 401
    r = running.request("POST", f"/mcp?token={running.token}", bearer=None, body={})
    assert r.status == 401


def test_s4_bearer_scheme_case_insensitive(running: Running) -> None:
    r = running.request(
        "GET", "/api/v1/health", bearer=None, headers={"Authorization": f"bearer {running.token}"}
    )
    assert r.status == 200


def test_s5_launch_code_single_use_and_expiry(running: Running) -> None:
    code = running.server.auth.new_launch_code()
    assert running.request("GET", f"/launch?code={code}", bearer=None).status == 303
    again = running.request("GET", f"/launch?code={code}", bearer=None)
    assert again.status == 403 and b"already used" in again.body and b"Active logins" in again.body
    code = running.server.auth.new_launch_code()
    running.clock.now += 21  # a code the daemon put in a browser lives about 20 s
    assert running.request("GET", f"/launch?code={code}", bearer=None).status == 403
    assert running.request("GET", "/launch", bearer=None).status == 403
    assert running.request("GET", "/launch?code=zzz", bearer=None).status == 403


def test_s5_window_opening_only_with_bearer(running: Running) -> None:
    assert running.request("POST", "/api/v1/window", body={}, bearer=None).status == 401
    cookie, csrf = running.login()
    r = running.request("POST", "/api/v1/window", body={}, bearer=None, cookie=cookie, csrf=csrf)
    assert r.status == 401
    assert running.request("POST", "/api/v1/launch-code", body={}).status == 404  # the old route is gone


def test_s5_cookie_is_per_port(make_server) -> None:  # noqa: ANN001
    a, b = make_server(), make_server()
    cookie, _ = a.login()
    assert a.request("GET", "/api/v1/sessions", bearer=None, cookie=cookie).status == 200
    assert b.request("GET", "/api/v1/sessions", bearer=None, cookie=cookie).status == 401
    # the cookie name carries the port, so a cookie jar keeps both apart
    assert a.server.auth.cookie_name != b.server.auth.cookie_name


def test_s5_launch_sets_strict_httponly_cookie(running: Running) -> None:
    code = running.server.auth.new_launch_code()
    r = running.request("GET", f"/launch?code={code}", bearer=None)
    c = r.headers["Set-Cookie"]
    assert "HttpOnly" in c and "SameSite=Strict" in c and "Path=/" in c and "Secure" not in c
    assert r.headers["Location"] == "/"
    assert "token" not in r.headers["Location"]


def test_s6_csrf(running: Running) -> None:
    cookie, csrf = running.login()
    sid = running.open_report_session()
    url = f"/api/v1/sessions/{sid}/lint"
    origin = f"http://127.0.0.1:{running.port}"
    base = {"bearer": None, "cookie": cookie, "origin": origin, "body": {}}
    assert running.request("POST", url, **base).status == 403  # no header
    assert running.request("POST", url, csrf="wrong", **base).status == 403
    assert running.request("POST", url, csrf=csrf, **{**base, "origin": None}).status == 403  # no Origin
    ok = running.request("POST", url, csrf=csrf, **base)
    assert ok.status != 403  # passes the gate (the stub refuses report sessions with read_only)
    assert ok.json()["error"]["code"] == "read_only"
    # bearer clients need no CSRF header and no Origin
    assert running.request("POST", url, body={}).json()["error"]["code"] == "read_only"
    # the CSRF value of another login is no good
    _, other_csrf = running.login()
    assert running.request("POST", url, csrf=other_csrf, **base).status == 403


def test_s6_content_type_and_options(running: Running) -> None:
    sid = running.open_report_session()
    url = f"/api/v1/sessions/{sid}/lint"
    for ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", None):
        assert running.request("POST", url, body=b"{}", content_type=ct).status == 415
    assert (
        running.request("POST", url, body=b"{}", content_type="application/json; charset=utf-8").status != 415
    )
    for p in ("/", "/api/v1/health", "/mcp", f"/api/v1/sessions/{sid}/lint"):
        assert running.request("OPTIONS", p, headers={"Access-Control-Request-Method": "POST"}).status == 405


@pytest.mark.parametrize(
    "path",
    [
        "/../pyproject.toml",
        "/%2e%2e/%2e%2e/pyproject.toml",
        "/..%5c..%5cpyproject.toml",
        "//etc/passwd",
        "/index.html%00.js",
        "/C:/Windows/win.ini",
        "/static/../cli.py",
        "/app.js/../../cli.py",
        "/./app.js",
        "/app.js?x=1/../",
    ],
)
def test_s7_static_traversal(running: Running, path: str) -> None:
    r = running.request("GET", path, bearer=None)
    manifest = {b for b, _ in running.server.static.values()}
    if path == "/app.js?x=1/../":
        assert r.status == 200 and r.body in manifest
        return
    assert r.status == 404
    assert r.body not in manifest


def test_s7_static_served_from_manifest(running: Running) -> None:
    for p, ctype in [
        ("/", "text/html"),
        ("/index.html", "text/html"),
        ("/app.js", "text/javascript"),
        ("/style.css", "text/css"),
    ]:
        r = running.request("GET", p, bearer=None)
        assert r.status == 200 and r.headers["Content-Type"].startswith(ctype)
    assert running.request("POST", "/app.js", bearer=None, body={}).status == 405


def test_s8_client_paths(tmp_path: Path) -> None:
    good = validate_client_path(str(BOARD), (".kicad_pcb",))
    assert good.is_file()
    (tmp_path / "d.kicad_pcb").mkdir()
    (tmp_path / "x.txt").write_text("x")
    bad = [
        "board.kicad_pcb",
        "./board.kicad_pcb",
        str(tmp_path / ".." / tmp_path.name / "x.kicad_pcb"),
        "\\\\server\\share\\a.kicad_pcb",
        "//server/share/a.kicad_pcb",
        "\\\\?\\C:\\a.kicad_pcb",
        "\\\\.\\pipe\\x.kicad_pcb",
        str(tmp_path),
        str(tmp_path / "d.kicad_pcb"),
        str(tmp_path / "x.txt"),
        str(tmp_path / "missing.kicad_pcb"),
        str(BOARD) + "\x00.txt",
        "",
        None,
        5,
    ]
    for raw in bad:
        with pytest.raises(ServiceError) as ei:
            validate_client_path(raw, (".kicad_pcb",))
        assert ei.value.code == "bad_path" and ei.value.http_status == 400, raw


def test_s8_size_limit(tmp_path: Path) -> None:
    f = tmp_path / "a.kicad_pcb"
    f.write_bytes(b"x" * 100)
    with pytest.raises(ServiceError):
        validate_client_path(str(f), (".kicad_pcb",), max_bytes=50)


def test_s8_export_dest(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    board.write_text("x")
    for dest in (str(tmp_path), str(tmp_path / ".")):
        with pytest.raises(ServiceError) as ei:
            validate_export_dest(dest, board)
        assert ei.value.code == "unsafe_path"
    out = tmp_path / "out"
    out.mkdir()
    (out / "f").write_text("x")
    with pytest.raises(ServiceError) as ei:
        validate_export_dest(str(out), board)
    assert ei.value.code == "unsafe_path"
    with pytest.raises(ServiceError) as ei:
        validate_export_dest("relative/out", board)
    assert ei.value.code == "bad_path"
    assert validate_export_dest(str(tmp_path / "new"), board) == tmp_path / "new"


def test_s8_session_create_rejects_bad_paths_over_http(running: Running, tmp_path: Path) -> None:
    for body in (
        {"mode": "offline", "board_path": "rel.kicad_pcb"},
        {"mode": "offline", "board_path": str(tmp_path)},
        {"mode": "offline", "board_path": str(EXAMPLE_REPORT)},
        {"mode": "report", "report_path": str(tmp_path / "nope.json")},
        {"mode": "report", "report_path": "\\\\host\\share\\r.json"},
    ):
        r = running.request("POST", "/api/v1/sessions", body=body)
        assert r.status == 400 and r.json()["error"]["code"] == "bad_path", body
    assert running.request("POST", "/api/v1/sessions", body={"mode": "weird"}).status == 400


def test_s9_logs_hold_no_secrets(running: Running, tmp_path: Path) -> None:
    assert running.request("POST", "/api/v1/window", body={}).status == 200
    code = running.opener.urls[-1].split("code=", 1)[1]
    r = running.request("GET", running.opener.path(), bearer=None)
    assert running.request("GET", running.opener.path(), bearer=None).status == 403  # presented twice
    cookie = re.match(r"cl_ui_\d+=([^;]+)", r.headers["Set-Cookie"]).group(1)  # type: ignore[union-attr]
    csrf = running.request("GET", "/api/v1/bootstrap", bearer=None, cookie=cookie).json()["csrf"]
    secret_token = "kicad-api-token-0123456789"
    running.request(
        "POST",
        "/api/v1/sessions",
        body={"mode": "live", "kicad_socket": "ipc:///x", "kicad_token": secret_token},
    )
    sid = running.open_report_session()
    running.request(
        "POST",
        f"/api/v1/sessions/{sid}/lint",
        body={},
        bearer=None,
        cookie=cookie,
        csrf=csrf,
        origin=f"http://127.0.0.1:{running.port}",
    )
    running.request("GET", f"/api/v1/health?token={running.token}", bearer=None)

    def logged() -> str:
        """The log once it holds the health request, else ''. The handler logs a request after it wrote
        the answer (the line holds the time taken), so the client can read the log before the line."""
        for h in running.server.logger.handlers:
            h.flush()
        text = "\n".join(p.read_text(encoding="utf-8") for p in running.paths.run_dir.glob("daemon.log*"))
        return text if "GET /api/v1/health" in text else ""

    logs = wait_for(logged)
    assert (
        "launch: opened a browser window with fake-opener" in logs and "launch code presented twice" in logs
    )
    for secret in (running.token, cookie, csrf, code, secret_token):
        assert secret not in logs


def test_s10_headers(running: Running) -> None:
    sid = running.open_report_session()
    cookie, _ = running.login()
    samples = [
        running.request("GET", "/", bearer=None),
        running.request("GET", "/index.html", bearer=None),
        running.request("GET", "/api/v1/health"),
        running.request("GET", "/api/v1/health", bearer=None),
        running.request("GET", "/nope", bearer=None),
        running.request("GET", f"/api/v1/sessions/{sid}/report.json", bearer=None, cookie=cookie),
        running.request("GET", "/", host="evil.com"),
        running.request("OPTIONS", "/"),
    ]
    for r in samples:
        for h in FIXED:
            assert h in r.headers, (r.status, h)
        assert r.headers["Cache-Control"] == "no-store"
        assert r.headers["X-Content-Type-Options"] == "nosniff"
        assert r.headers["X-Frame-Options"] == "DENY"
    for r in samples[:2]:
        assert r.headers["Content-Security-Policy"] == HTML_CSP
    assert "Content-Security-Policy" not in samples[2].headers


def test_s11_body_limits(running: Running) -> None:
    sid = running.open_report_session()
    url = f"/api/v1/sessions/{sid}/lint"
    r = running.request("POST", url, body=b" " * (2 * 1024 * 1024))
    assert r.status == 413
    assert running.request("POST", url, body=b"x" * (1024 * 1024)).status != 413
    r = running.request("POST", "/api/v1/window", body=b"{not json")
    assert r.status == 400 and r.json()["error"]["code"] == "invalid_arguments"
    r = running.request("POST", "/api/v1/window", body=b"[1]")
    assert r.status == 400
    assert running.opener.urls == []
    # a 413 does not poison the next request on a new connection
    assert running.request("GET", "/api/v1/health").status == 200


def test_s11_body_over_limit_on_unauthenticated_request_is_401_first(running: Running) -> None:
    # The server answers before it reads the body; without a graceful close the client can lose
    # the answer to a connection reset (ConnectionAbortedError on Windows), so repeat it.
    for _ in range(25):
        r = running.request("POST", "/api/v1/window", body=b" " * (2 * 1024 * 1024), bearer=None)
        assert r.status == 401


def test_s12_human_only_endpoints_are_ui_only(running: Running) -> None:
    # The MCP endpoint is not installed here; the golden tool list is checked with the MCP package.
    # What can be checked now: human-only endpoints refuse bearer-less and cookie-less callers.
    sid = running.open_report_session()
    for p in ("agents/resume", "holds/release", "overlays/layer", "checkpoints/job-1"):
        assert running.request("POST", f"/api/v1/sessions/{sid}/{p}", body={}, bearer=None).status == 401
    assert running.request("POST", "/api/v1/shutdown", body={}, bearer=None).status == 401


def test_shutdown_needs_cookie_csrf_or_bearer(running: Running) -> None:
    cookie, _ = running.login()
    r = running.request(
        "POST",
        "/api/v1/shutdown",
        body={},
        bearer=None,
        cookie=cookie,
        origin=f"http://127.0.0.1:{running.port}",
    )
    assert r.status == 403  # cookie without CSRF
