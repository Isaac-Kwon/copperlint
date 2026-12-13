"""Stopping only an idle daemon: the shutdown route's conditions and ``copperlint stop``."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from copperlint.daemon import cli, client
from copperlint.daemon.runtime import DaemonInfo, write_info

from .conftest import Running


def stop(running: Running, body: dict[str, Any]) -> Any:
    return running.request("POST", "/api/v1/shutdown", body=body)


def test_a_busy_daemon_refuses(running: Running) -> None:
    sid = running.open_report_session()
    running.sessions[0].idle = False
    r = stop(running, {"if_idle": True})
    assert r.status == 409
    err = r.json()["error"]
    assert err["code"] == "daemon_busy" and err["retryable"] is True
    assert err["details"] == {"busy_sessions": [sid], "live_sessions": 0}
    assert not running.daemon.shutting_down
    assert f"shutdown: refused, busy (sessions {sid})" in running.paths.log_path.read_text("utf-8")
    assert stop(running, {"if_idle": "yes"}).status == 400


def test_a_live_session_refuses_if_no_live(running: Running, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(running.daemon, "session_infos", lambda: [{"session": "s1", "mode": "live"}])
    r = stop(running, {"if_no_live": True})
    assert r.status == 409 and r.json()["error"]["details"] == {"busy_sessions": [], "live_sessions": 1}


def test_an_idle_daemon_stops(running: Running) -> None:
    running.open_report_session()
    assert stop(running, {"if_idle": True, "if_no_live": True}).status == 200
    assert running.thread is not None
    running.thread.join(10)
    assert "shutdown: requested (if_idle=1, if_no_live=1)" in running.paths.log_path.read_text("utf-8")


@pytest.mark.parametrize(
    ("host", "argv", "code", "sent", "says"),
    [
        ("plugin", ["--if-host", "app"], 0, None, "not stopped: the running daemon is hosted by plugin"),
        ("unknown", ["--if-idle"], cli.EXIT_ERROR, None, "cannot tell whether it is busy"),
        ("app", ["--if-idle", "--if-host", "app"], cli.EXIT_ERROR, {"if_idle": True}, "daemon_busy"),
    ],
)
def test_copperlint_stop_conditions(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    host: str,
    argv: list[str],
    code: int,
    sent: dict[str, Any] | None,
    says: str,
) -> None:
    import argparse

    monkeypatch.setenv("COPPERLINT_RUN_DIR", str(tmp_path))
    info = DaemonInfo.new(1, host=host)
    write_info(cli.Paths.from_env(), info)
    monkeypatch.setattr(client, "health", lambda i: {})
    calls: list[Any] = []

    def call(i: Any, method: str, path: str, body: Any = None) -> Any:
        calls.append(body)
        raise client.DaemonHttpError(409, {"error": {"code": "daemon_busy"}})

    monkeypatch.setattr(client, "call", call)
    parser = argparse.ArgumentParser()
    cli.add_parsers(parser.add_subparsers(dest="command"))
    assert cli.run(parser.parse_args(["stop", *argv])) == code
    assert calls == ([] if sent is None else [sent])
    out = capsys.readouterr()
    assert says in out.out + out.err


def test_stop_waits_for_the_daemon_process_to_exit() -> None:
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        wait = cli._exit_waiter(child.pid)
        if sys.platform == "win32":
            assert not wait(0.05)
            wait = cli._exit_waiter(child.pid)
    finally:
        child.communicate(b"\n", timeout=10)
    assert wait(10)


def test_a_failed_connection_is_not_written_to_stderr(
    running: Running, capsys: pytest.CaptureFixture[str]
) -> None:
    server = running.server
    for error in (ConnectionResetError(), ValueError("boom")):
        try:
            raise error
        except (ConnectionResetError, ValueError):
            server.handle_error(None, ("127.0.0.1", 1))
    assert capsys.readouterr().err == ""
    log = running.paths.log_path.read_text("utf-8")
    assert "ValueError: boom" in log and "ConnectionResetError" not in log
