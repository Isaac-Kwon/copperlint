"""What the status page shows, and what its buttons do, against a fake daemon."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .fakes import C5_DAEMON, C7_STATUS, TOKEN, choose, load, register_app

page: Any = load("status_window")
INFO = json.loads(C5_DAEMON)
STATUS = json.loads(C7_STATUS)
APP = {"version": "0.2.0"}
HEALTH = {"instance_id": INFO["instance_id"], "host": "app", "version": "0.2.0"}


def model(**kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "setting": "app",
        "desktop": APP,
        "daemon_info": INFO,
        "health": HEALTH,
        "status": STATUS,
        "plugin_version": "0.2.0",
        "kicad_socket": "ipc://k",
    }
    args.update(kw)
    return page.status_model(**args)


def test_no_daemon() -> None:
    m = model(daemon_info=None, health=None, status=None)
    assert not m["running"] and m["view"] == "status" and m["host_label"] is None
    assert not m["can_stop"] and m["mismatch"] is None and m["this_kicad"] is None


def test_app_hosted() -> None:
    m = model()
    assert m["host_label"] == "desktop app" and m["view"] == "status" and m["this_kicad"] is True
    assert m["counts"] == {"board_sessions": 1, "mcp_clients": 2, "window_logins": 1}
    assert m["port"] == 52311 and m["busy"] is False and m["can_stop"]
    assert INFO["token"] not in json.dumps(m)
    assert "(version 0.2.0)" in m["app_text"]


def test_plugin_hosted_and_not_connected() -> None:
    m = model(
        setting="plugin",
        status={**STATUS, "host": "plugin", "this_kicad_session": None},
        plugin_version=None,
    )
    assert m["host_label"] == "KiCad plugin" and m["view"] == "status" and m["this_kicad"] is False
    assert "as installed in KiCad" in m["plugin_text"]
    assert model(kicad_socket=None)["this_kicad"] is None


def test_mismatch_and_choice_views() -> None:
    m = model(status={**STATUS, "version": "0.1.0"})
    assert (m["view"], m["mismatch"]) == ("mismatch", "version")
    assert model(setting="plugin")["mismatch"] == "host"
    assert model(setting=None)["view"] == "first_run"
    assert model(setting="app", desktop=None)["view"] == "no_app"


def test_mismatch_text_names_versions_only_where_they_differ() -> None:
    same = model(setting="plugin")["mismatch_text"]
    assert same == "The running copperlint comes from the desktop app, but you chose the KiCad plugin."
    host = {**STATUS, "host": "plugin"}
    assert "0.2.0" not in model(status=host)["mismatch_text"]
    both = model(status={**host, "version": "0.1.0"})["mismatch_text"]
    assert both.endswith("It is version 0.1.0; the desktop app is version 0.2.0.")
    version = model(status={**STATUS, "version": "0.1.0"})["mismatch_text"]
    assert version.startswith("The running copperlint (desktop app) is version 0.1.0;")
    assert version.endswith("the desktop app is version 0.2.0.")
    assert model()["mismatch_text"] is None


def test_older_daemon_has_no_stop() -> None:
    m = model(
        status=None, health={"instance_id": "x", "version": "0.1.0"}, daemon_info={**INFO, "host": "unknown"}
    )
    assert m["older"] and m["host_label"] == "older copperlint" and not m["can_stop"]
    assert m["counts"] is None and m["mismatch"] == "host"


def make_window(env: dict[str, str], pending: str | None = None) -> tuple[Any, list[str]]:
    ran: list[str] = []

    def run(action: str) -> int:
        ran.append(action)
        return 0

    return page.Window(pending, env={**env, "KICAD_API_SOCKET": "ipc://k"}, run=run), ran


def test_choosing_runs_the_waiting_press(env: dict[str, str], tmp_path: Path) -> None:
    register_app(tmp_path)
    window, ran = make_window(env, "lint")
    window.act({"do": "choose", "host": "app"})
    assert ran == ["lint"] and window.pending is None
    assert window.snapshot()["setting"] == "app"


def test_choosing_the_app_without_an_app_is_refused(env: dict[str, str]) -> None:
    window, ran = make_window(env, "lint")
    window.act({"do": "choose", "host": "app"})
    assert not ran and window.snapshot()["setting"] is None
    window.act({"do": "choose", "host": "plugin"})
    assert ran == ["lint"]


def test_switch_stops_an_idle_daemon_then_starts(env: dict[str, str], tmp_path: Path, daemons: Any) -> None:
    register_app(tmp_path)
    daemon = daemons(host="plugin")
    window, ran = make_window(env)
    window.act({"do": "switch", "host": "app"})
    assert daemon.posts == [("/api/v1/shutdown", {"if_idle": True})] and ran == ["start"]


def test_switch_runs_the_waiting_press(env: dict[str, str], tmp_path: Path, daemons: Any) -> None:
    register_app(tmp_path)
    daemons(host="plugin")
    window, ran = make_window(env, "lint")
    window.act({"do": "switch", "host": "app"})
    assert ran == ["lint"] and window.pending is None


def test_switch_and_stop_are_refused_while_busy(env: dict[str, str], tmp_path: Path, daemons: Any) -> None:
    register_app(tmp_path)
    daemons(host="plugin", busy=True)
    window, ran = make_window(env)
    for doc in ({"do": "switch", "host": "app"}, {"do": "stop"}):
        window.act(doc)
        assert "busy (1 board session(s)" in window.notice and not ran
    assert window.snapshot()["running"]


def test_an_older_daemon_is_never_sent_a_shutdown(env: dict[str, str], tmp_path: Path, daemons: Any) -> None:
    register_app(tmp_path)
    daemon = daemons(host=None, status_route=False, version="0.1.0")
    window, ran = make_window(env)
    for doc in ({"do": "stop"}, {"do": "switch", "host": "app"}):
        window.act(doc)
        assert "update copperlint in KiCad" in window.notice
    assert daemon.posts == [] and not ran
    window.act({"do": "open"})
    assert daemon.posts[0][0] == "/api/v1/window"


def test_open_asks_for_this_kicads_session(env: dict[str, str], tmp_path: Path, daemons: Any) -> None:
    register_app(tmp_path)
    choose(tmp_path, "app")
    daemon = daemons()
    window, _ = make_window(env)
    window.act({"do": "open"})
    assert daemon.posts == [("/api/v1/window", {"open_in": "app", "session": "s1"})]
    assert TOKEN not in json.dumps(window.snapshot())
