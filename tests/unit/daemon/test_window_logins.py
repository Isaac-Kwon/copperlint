"""The daemon opens the window itself; windows list, announce and revoke the active logins.

No route a bearer client can call hands out a launch code, a launch link or a login id: a coding agent that
reads the bearer token can ask for a window, but the link goes to the person's browser (or the daemon's own
console), never back to the caller.
"""

from __future__ import annotations

import io
import json
import re
import threading
from pathlib import Path

import pytest

from copperlint.daemon import api
from copperlint.daemon.security import ORIGIN_CONSOLE, ORIGIN_DAEMON, ORIGIN_LINK

from .conftest import MakeServer, Running
from .test_events import Stream
from .ui_fake import create_live_fake

ORIGIN = "http://127.0.0.1:{port}"
PARAMS = {"sid": "s1", "job": "j1", "n": "1", "cid": "c1", "lid": "0123abcd", "vid": "va-0123456789"}
# reaching out from the test machine is not what this test is about: the model list asks an LLM server, the
# instance list probes running KiCad windows
NO_NETWORK = {"/api/v1/chat/models", "/api/v1/kicad/instances"}


def _path(route: api.Route) -> str:
    raw = route.pattern.pattern.removesuffix(r"\Z")
    return re.sub(r"\(\?P<(\w+)>[^)]*\)", lambda m: PARAMS[m.group(1)], raw)


def _post(run: Running, path: str, cookie: str, csrf: str, body: dict[str, object] | None = None):  # noqa: ANN202
    return run.request(
        "POST",
        path,
        body=body or {},
        bearer=None,
        cookie=cookie,
        csrf=csrf,
        origin=ORIGIN.format(port=run.port),
    )


def test_no_bearer_route_answers_with_a_launch_code_link_or_login_id(running: Running) -> None:
    sid = running.open_report_session()
    assert sid == "s1"
    cookie, _ = running.login()  # a login exists, so a leaked id would show
    login_ids = [v["id"] for v in running.server.auth.logins()]
    assert running.request("POST", "/api/v1/window", body={"session": sid}).json() == {
        "opened": True,
        "in": "browser",
    }
    seen: list[str] = []
    # closing the session last keeps the session routes reachable
    routes = sorted(
        (r for r in api.ROUTES if r.auth in ("api", "bearer")), key=lambda r: r.method == "DELETE"
    )
    assert any(r.handler is api._window for r in routes)  # pyright: ignore[reportPrivateUsage]
    for route in routes:
        path = _path(route)
        if path in NO_NETWORK or path == "/api/v1/shutdown":
            continue
        running.clock.now += 11  # past the window rate limit
        body = {"session": sid} if route.method == "POST" else None
        r = running.request(route.method, path, body=body)
        seen.append(f"{route.method} {path} {r.status}")
        text = r.body.decode("utf-8", "replace") + json.dumps(r.headers)
        assert "/launch" not in text and "code=" not in text, (path, text[:300])
        for url in running.opener.urls:
            assert url.split("code=")[1] not in text, path
        for lid in login_ids:
            assert lid not in text, (path, "login id")
        assert cookie not in text
    assert len(seen) > 40
    # every window the scan asked for went to the (fake) browser, never to the caller
    assert len(running.opener.urls) >= 2


def test_window_opening_is_rate_limited(running: Running) -> None:
    w = lambda: running.request("POST", "/api/v1/window", body={})  # noqa: E731
    assert w().status == 200
    r = w()
    assert (
        r.status == 429
        and r.json()["error"]["code"] == "rate_limited"
        and "wait" in r.json()["error"]["message"]
    )
    for _ in range(5):
        running.clock.now += 2.5
        assert w().status == 200
    running.clock.now += 2.5
    r = w()  # the seventh within a minute
    assert r.status == 429 and "per minute" in r.json()["error"]["message"]
    assert len(running.opener.urls) == 6
    running.clock.now += 60
    assert w().status == 200


def test_a_browser_that_cannot_open_gives_no_link(running: Running) -> None:
    running.opener.fail = True
    r = running.request("POST", "/api/v1/window", body={})
    assert r.status == 503 and "/launch" not in r.body.decode()
    assert "Link for another browser" in r.json()["error"]["message"]
    assert running.server.auth._codes == {}  # pyright: ignore[reportPrivateUsage]


def test_logins_are_listed_for_windows_only(running: Running) -> None:
    sid = running.open_report_session()
    running.request("POST", "/api/v1/window", body={"session": sid})
    first = running.request("GET", running.opener.path(), bearer=None)
    cookie = re.match(r"cl_ui_\d+=([^;]+)", first.headers["Set-Cookie"]).group(1)  # type: ignore[union-attr]
    csrf = running.request("GET", "/api/v1/bootstrap", bearer=None, cookie=cookie).json()["csrf"]
    assert running.request("GET", "/api/v1/logins").status == 403  # bearer: never the login ids
    doc = running.request("GET", "/api/v1/logins", bearer=None, cookie=cookie).json()
    [mine] = doc["logins"]
    assert doc["this"] == mine["id"] and re.fullmatch(r"[0-9a-f]{8}", mine["id"])
    assert mine["origin"] == ORIGIN_DAEMON and mine["session"] == sid and mine["actions"] == 0
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", mine["started"])
    assert doc["launch"] == "browser"
    # a link for another browser: window only, its login says where it came from
    assert running.request("POST", "/api/v1/launch-link", body={}).status == 403
    link = _post(running, "/api/v1/launch-link", cookie, csrf, {"session": sid}).json()
    assert (
        link["url"].startswith(f"http://127.0.0.1:{running.port}/launch?code=") and link["expires_s"] == 120
    )
    running.request("GET", "/" + link["url"].split("/", 3)[3], bearer=None)
    origins = {
        v["origin"]
        for v in running.request("GET", "/api/v1/logins", bearer=None, cookie=cookie).json()["logins"]
    }
    assert origins == {ORIGIN_DAEMON, ORIGIN_LINK}


def test_each_person_action_is_counted_on_its_login(make_server: MakeServer) -> None:
    run = make_server(factory=create_live_fake)
    sid = run.request("POST", "/api/v1/sessions", body={"mode": "live", "kicad_socket": "ipc://k"}).json()[
        "session"
    ]
    cookie, csrf = run.login(sid)
    other, _ = run.login(sid)
    assert _post(run, f"/api/v1/sessions/{sid}/holds/release-all", cookie, csrf).status == 200
    assert _post(run, f"/api/v1/sessions/{sid}/holds/release-all", cookie, csrf).status == 200
    assert _post(run, "/api/v1/launch-link", cookie, csrf).status == 200  # managing logins is not counted
    assert _post(run, f"/api/v1/sessions/{sid}/lint", cookie, csrf).status in (200, 202)  # not window only
    doc = run.request("GET", "/api/v1/logins", bearer=None, cookie=other).json()
    counts = {v["id"]: v["actions"] for v in doc["logins"]}
    me = run.request("GET", "/api/v1/bootstrap", bearer=None, cookie=cookie).json()["login"]
    assert counts[me] == 2 and counts[doc["this"]] == 0


def test_a_used_code_is_logged_and_kept_until_it_expires(running: Running) -> None:
    running.request("POST", "/api/v1/window", body={})
    assert running.request("GET", running.opener.path(), bearer=None).status == 303
    second = running.request("GET", running.opener.path(), bearer=None)
    assert second.status == 403 and b"This link was already used" in second.body
    [login] = running.server.auth.logins()  # not revoked
    for h in running.server.logger.handlers:
        h.flush()
    log = running.paths.log_path.read_text(encoding="utf-8")
    assert f"launch code presented twice (login {login['id']})" in log
    running.clock.now += 25
    late = running.request("GET", running.opener.path(), bearer=None)
    assert late.status == 403 and b"not valid or has expired" in late.body


def test_a_revoked_login_gets_401_everywhere_and_its_stream_ends(running: Running) -> None:
    sid = running.open_report_session()
    mine, csrf = running.login(sid)
    other, other_csrf = running.login(sid)
    other_id = running.request("GET", "/api/v1/bootstrap", bearer=None, cookie=other).json()["login"]
    stream = Stream(running, cookie=other)
    assert stream.events(1)[0][1] == "hello"
    done = threading.Event()
    got: list[tuple[str | None, str, str]] = []

    def read() -> None:
        got.extend(stream.events(5))
        done.set()

    threading.Thread(target=read, daemon=True).start()
    r = _post(running, f"/api/v1/logins/{other_id}/revoke", mine, csrf)
    assert r.status == 200 and r.json() == {"ok": True, "login": other_id, "this": False}
    assert done.wait(10), "the revoked login's event stream did not end"
    assert [g[1] for g in got] == ["login_revoked"] and json.loads(got[0][2])["login"] == other_id
    stream.close()
    for method, path in (
        ("GET", "/api/v1/bootstrap"),
        ("GET", "/api/v1/sessions"),
        ("GET", "/api/v1/logins"),
        ("GET", f"/api/v1/sessions/{sid}/state"),
        ("GET", "/events"),
    ):
        assert running.request(method, path, bearer=None, cookie=other).status == 401, path
    r = _post(running, f"/api/v1/sessions/{sid}/holds/release-all", other, other_csrf)
    assert r.status == 401
    assert _post(running, f"/api/v1/logins/{other_id}/revoke", mine, csrf).status == 404
    # signing out this window
    me = running.request("GET", "/api/v1/bootstrap", bearer=None, cookie=mine).json()["login"]
    assert _post(running, f"/api/v1/logins/{me}/revoke", mine, csrf).json()["this"] is True
    assert running.request("GET", "/api/v1/bootstrap", bearer=None, cookie=mine).status == 401
    # a bearer client cannot revoke (window only)
    assert running.request("POST", f"/api/v1/logins/{me}/revoke", body={}).status == 403


def test_a_new_login_is_announced_to_windows_and_not_to_bearer_streams(running: Running) -> None:
    cookie, _ = running.login()
    window = Stream(running, cookie=cookie)
    bearer = Stream(running)
    assert window.events(1)[0][1] == "hello" and bearer.events(1)[0][1] == "hello"
    running.request("POST", "/api/v1/window", body={})
    running.request("GET", running.opener.path(), bearer=None)
    running.daemon.bus.publish("state", {"marker": 1})
    ev = window.events(1)[0]
    assert ev[1] == "login"
    data = json.loads(ev[2])
    assert data["origin"] == ORIGIN_DAEMON and re.fullmatch(r"[0-9a-f]{8}", data["id"])
    assert "cookie" not in data and "csrf" not in data
    assert bearer.events(1)[0][1] == "state"  # the login event was skipped for the bearer stream
    window.close()
    bearer.close()


def test_console_mode_prints_the_link_on_the_daemon_console(make_server: MakeServer) -> None:
    console = io.StringIO()
    run = make_server(launch_url_on_console=True, console=console)
    r = run.request("POST", "/api/v1/window", body={})
    assert r.json() == {"opened": False, "printed": "daemon console"}
    assert run.opener.urls == []
    url = re.search(r"http://127\.0\.0\.1:\d+/launch\?code=\S+", console.getvalue())
    assert url is not None
    assert run.request("GET", "/" + url.group(0).split("/", 3)[3], bearer=None).status == 303
    [login] = run.server.auth.logins()
    assert login["origin"] == ORIGIN_CONSOLE
    assert run.request("GET", "/api/v1/health").json()["launch"] == "console"
    for h in run.server.logger.handlers:
        h.flush()
    log = run.paths.log_path.read_text(encoding="utf-8")
    assert "launch links go to the daemon console" in log and url.group(0) not in log


def test_console_mode_is_refused_for_a_daemon_in_the_background(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from copperlint.daemon import cli, runtime

    monkeypatch.setenv("COPPERLINT_RUN_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("COPPERLINT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("COPPERLINT_CONFIG", str(tmp_path / "c.toml"))
    assert cli.cmd_serve(None, True, None, True) == cli.EXIT_ERROR
    assert "--launch-url-on-console needs a daemon in the foreground" in capsys.readouterr().err
    monkeypatch.setenv(cli.DETACHED_ENV, "1")  # what spawn_daemon gives the background daemon
    assert cli.cmd_serve(None, False, None, True) == cli.EXIT_ERROR
    assert not (tmp_path / "run" / "daemon.json").exists()
    with pytest.raises(ValueError, match="foreground"):
        runtime.spawn_daemon(runtime.Paths.from_env(), ["--launch-url-on-console"])
