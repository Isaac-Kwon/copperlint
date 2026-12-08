"""Shutdown sequence, idle exit, stop command."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from copperlint.daemon import client
from copperlint.daemon.runtime import Config, InstanceLock

from .conftest import MakeServer, Running
from .serve_proc import HANG_BACKSTOP_S, Served


def test_d5_stop_removes_files_releases_lock_and_new_serve_binds(tmp_path: Path) -> None:
    first = Served(tmp_path, stderr=False)
    old, _ = first.wait_ready()
    stop = subprocess.run(
        [sys.executable, "-m", "copperlint", "stop"],
        env=first.env,
        capture_output=True,
        text=True,
        timeout=HANG_BACKSTOP_S,
    )
    assert stop.returncode == 0, stop.stderr
    assert first.proc.wait(HANG_BACKSTOP_S) == 0
    paths = first.paths
    assert not paths.info_path.exists()
    lock = InstanceLock(paths.lock_path)
    assert lock.acquire()
    lock.release()
    second = Served(tmp_path, stderr=False)
    try:
        new, _ = second.wait_ready()
        assert new.instance_id != old.instance_id
    finally:
        second.stop()
    stopped = subprocess.run(
        [sys.executable, "-m", "copperlint", "stop"], env=first.env, capture_output=True, text=True
    )
    assert stopped.returncode == 0


def test_shutdown_closes_every_session_before_the_loop_stops(running: Running) -> None:
    running.open_report_session()
    r = running.request("POST", "/api/v1/shutdown", body={})
    assert r.json() == {"ok": True}
    assert running.thread is not None
    running.thread.join(10)
    assert not running.thread.is_alive()
    assert [s.closed for s in running.sessions] == [1]
    assert running.daemon.shutting_down


def test_new_requests_get_503_while_shutting_down(running: Running) -> None:
    running.daemon.shutting_down = True
    r = running.request("GET", "/api/v1/health")
    assert r.status == 503 and r.json()["error"]["code"] == "shutting_down" and r.json()["error"]["retryable"]
    running.daemon.shutting_down = False


def test_d7_idle_exit_waits_for_subscribers_and_busy_sessions(make_server: MakeServer) -> None:
    run = make_server(Config(idle_exit_minutes=0.02))  # 1.2 s
    assert run.thread is not None
    # the fake clock is frozen, so advance it by hand
    sid = run.open_report_session()
    sub = run.daemon.bus.subscribe()
    run.clock.now += 100
    time.sleep(1.3)
    assert run.thread.is_alive()  # an SSE subscriber keeps it up
    sub.close()
    run.sessions[0].idle = False  # an open transaction or a running job keeps it up
    time.sleep(1.3)
    assert run.thread.is_alive()
    run.sessions[0].idle = True
    run.thread.join(10)
    assert not run.thread.is_alive()
    assert run.sessions[0].closed == 1 and sid == "s1"


def test_idle_exit_never_when_zero(make_server: MakeServer) -> None:
    run = make_server(Config(idle_exit_minutes=0))
    run.clock.now += 10**6
    time.sleep(0.5)
    assert run.thread is not None and run.thread.is_alive()
    assert client is not None
