"""The person's choice of which program runs the daemon: how a daemon is started, the command lines inside
the desktop app's bundled program, the window's route and the Settings view."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon import agent_setup, cli, desktop, plugin, runtime
from copperlint.daemon.runtime import Paths

from .conftest import Running
from .test_desktop_files import install, paths  # noqa: F401 - fixture


def freeze(monkeypatch: pytest.MonkeyPatch, executable: str) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", executable)


def serve(program: list[str], host: str) -> list[str]:
    return [*program, "serve", "--hosted-by", host]


def test_start_command_from_python(paths: Paths) -> None:  # noqa: F811
    me = [sys.executable, "-m", "copperlint"]
    assert runtime.start_command(paths, None) == serve(me, "cli")
    assert runtime.start_command(paths, "plugin") == serve(me, "plugin")
    desktop.write_host_setting(paths, "app", "app")
    assert runtime.start_command(paths, "plugin") == serve(me, "plugin")  # the app is not registered
    app = install(paths)
    assert runtime.start_command(paths, "plugin") == serve([app["sidecar"]], "app")
    desktop.write_host_setting(paths, "plugin", "plugin")
    assert runtime.start_command(paths, "plugin") == serve(me, "plugin")


def test_start_command_inside_the_bundled_program(
    paths: Paths,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app = install(paths)
    freeze(monkeypatch, app["sidecar"])
    assert runtime.start_command(paths, None) == serve([app["sidecar"]], "app")
    assert runtime.start_command(paths, "plugin") == serve([app["sidecar"]], "app")
    desktop.write_host_setting(paths, "app", "app")
    assert runtime.start_command(paths, None) == serve([app["sidecar"]], "app")  # itself, not a loop
    other = str(tmp_path / "other" / "copperlint.exe")
    freeze(monkeypatch, other)
    assert runtime.start_command(paths, None) == serve([app["sidecar"]], "app")
    desktop.write_host_setting(paths, "plugin", "plugin")
    with pytest.raises(RuntimeError, match="Start it from KiCad"):
        runtime.start_command(paths, None)


def test_a_refusal_reaches_the_caller(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    freeze(monkeypatch, "copperlint.exe")
    desktop.write_host_setting(paths, "plugin", "plugin")
    with pytest.raises(RuntimeError, match="KiCad plugin"):
        runtime.ensure_daemon(paths)


def test_spawn_adds_the_extra_arguments(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    seen: list[list[str]] = []
    monkeypatch.setattr(runtime.subprocess, "Popen", lambda args, **kw: seen.append(args))
    runtime.spawn_daemon(paths, ["--port", "0"], hosted_by="plugin")
    assert seen == [[sys.executable, "-m", "copperlint", "serve", "--hosted-by", "plugin", "--port", "0"]]


def test_command_lines_of_the_bundled_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = str(tmp_path / "copperlint.exe")
    freeze(monkeypatch, exe)
    assert runtime.self_command() == [exe]
    assert agent_setup.stdio_command() == [exe, "mcp-stdio"]
    assert cli.mcp_stdio_command(lambda _: "somewhere", "placer") == [exe, "mcp-stdio", "--profile", "placer"]
    assert plugin.install_plugin(tmp_path / "plugins", out=lambda _: None) == 0
    launcher = json.loads((tmp_path / "plugins" / "copperlint" / "launcher.json").read_text(encoding="utf-8"))
    assert launcher["command"] == [exe]


def test_the_plugin_action_starts_a_daemon_as_the_plugin(
    paths: Paths,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str | None] = []

    def fake(p: Paths, *, hosted_by: str | None = None) -> Any:
        seen.append(hosted_by)
        raise RuntimeError("no")

    monkeypatch.setattr(plugin, "ensure_daemon", fake)
    assert plugin.run_action("show", {}, paths, notify=lambda _: None) == plugin.EXIT_ERROR
    assert seen == ["plugin"]


# ---- the window's route ------------------------------------------------------------------------------


def post(running: Running, login: tuple[str, str], body: dict[str, Any]) -> Any:
    cookie, csrf = login
    return running.request(
        "POST",
        "/api/v1/daemon-host",
        body=body,
        bearer=None,
        cookie=cookie,
        csrf=csrf,
        origin=f"http://127.0.0.1:{running.port}",
    )


def test_only_the_window_may_choose(running: Running) -> None:
    r = running.request("POST", "/api/v1/daemon-host", body={"host": "app"})
    assert r.status == 403
    assert desktop.read_host_setting(running.paths) is None


def test_choosing_and_the_settings_view(running: Running, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "supported", lambda: True)
    login = running.login()
    assert post(running, login, {"host": "cli"}).status == 400
    assert post(running, login, {"host": "app", "stop_now": "yes"}).status == 400

    def settings() -> Any:
        return running.request("GET", "/api/v1/settings", bearer=None, cookie=login[0]).json()["daemon"]

    assert settings() == {
        "host": "cli",
        "setting_host": None,
        "app_installed": False,
        "app_version": None,
        "mismatch": None,
    }
    install(running.paths, version="9.9.9")
    r = post(running, login, {"host": "app"})
    assert r.json() == {
        "setting_host": "app",
        "daemon_host": "cli",
        "mismatch": "host",
        "stopped": False,
        "busy": False,
    }
    doc = json.loads((running.paths.data_dir / "daemon-host.json").read_text(encoding="utf-8"))
    assert doc["chosen_by"] == "window"
    assert settings()["app_version"] == "9.9.9" and settings()["mismatch"] == "host"
    assert "host: setting changed to app by window login" in running.paths.log_path.read_text("utf-8")


def test_switching_waits_for_a_busy_daemon(running: Running) -> None:
    running.open_report_session()
    running.sessions[0].idle = False
    running.daemon.host = "app"
    r = post(running, running.login(), {"host": "plugin", "stop_now": True})
    assert r.status == 200 and r.json()["busy"] is True and r.json()["stopped"] is False
    assert not running.daemon.shutting_down


def test_switching_to_the_app_stops_and_starts_it(running: Running, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "supported", lambda: True)
    started: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(desktop, "start_app", lambda exe, args: started.append((exe, args)))
    app = install(running.paths)
    r = post(running, running.login(), {"host": "app", "stop_now": True})
    assert r.json()["stopped"] is True
    assert running.thread is not None
    running.thread.join(10)
    assert started == [(app["exe"], ["--after-switch"])]
    deadline = time.monotonic() + 5
    text = ""
    while "host: started the desktop app" not in text and time.monotonic() < deadline:
        text = running.paths.log_path.read_text("utf-8")
    assert "host: started the desktop app after the switch" in text


def test_agent_setup_names_the_host() -> None:
    st = agent_setup.status(which=lambda _: None, host="app")
    assert st["host"] == "app" and "keep working" in st["note"]
