"""Process level acceptance: daemon.json, single instance, stale files, token, permissions, config."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from copperlint.daemon import client
from copperlint.daemon.runtime import (
    DaemonInfo,
    InstanceLock,
    Paths,
    ensure_daemon,
    healthy_info,
    load_config,
    read_info,
    write_info,
)

from .serve_proc import Served


def _env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("COPPERLINT_")}
    env["COPPERLINT_RUN_DIR"] = str(tmp_path / "run")
    env["COPPERLINT_DATA_DIR"] = str(tmp_path / "data")
    env["COPPERLINT_CONFIG"] = str(tmp_path / "config.toml")
    return env


def _serve(tmp_path: Path, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "copperlint", "serve", *args],
        env=_env(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_info(paths: Paths, timeout: float = 45.0) -> DaemonInfo:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        info = healthy_info(paths)
        if info:
            return info
        time.sleep(0.05)
    raise AssertionError(f"daemon.json never became healthy within {timeout:g} s")


def _stop(info: DaemonInfo, *procs: subprocess.Popen[str]) -> None:
    try:
        client.call(info, "POST", "/api/v1/shutdown", {})
    except Exception:  # noqa: BLE001
        pass
    for p in procs:
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()


def _stop_or_kill(info: DaemonInfo | None, *procs: subprocess.Popen[str]) -> None:
    """Stop through the API when the daemon came up; otherwise (it never did) kill the processes."""
    if info is not None:
        _stop(info, *procs)
        return
    for p in procs:
        p.kill()
        p.wait(15)


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return Paths(tmp_path / "run", tmp_path / "data", tmp_path / "config.toml")


def test_d1_serve_writes_daemon_json_and_answers_health(tmp_path: Path, paths: Paths) -> None:
    srv = Served(tmp_path)
    try:
        info, first_line = srv.wait_ready()
        doc = json.loads(paths.info_path.read_text(encoding="utf-8"))
        assert set(doc) == {
            "schema",
            "instance_id",
            "pid",
            "port",
            "url",
            "token",
            "version",
            "started_at",
            "host",
            "exe",
        }
        assert doc["schema"] == "copperlint/daemon@0"
        assert doc["url"] == f"http://127.0.0.1:{doc['port']}"
        if os.name != "nt":  # on Windows the venv launcher is a separate parent process
            assert doc["pid"] == srv.proc.pid
        h = client.call(info, "GET", "/api/v1/health")
        assert h == {
            "host": "cli",
            "instance_id": doc["instance_id"],
            "sessions": 0,
            "version": doc["version"],
            "launch": "browser",
        }
        printed = json.loads(first_line)
        assert printed == {"url": doc["url"], "pid": doc["pid"], "instance_id": doc["instance_id"]}
        assert "token" not in first_line
    finally:
        srv.stop()


def test_d2_two_serves_exactly_one_binds(tmp_path: Path, paths: Paths) -> None:
    a, b = _serve(tmp_path), _serve(tmp_path)
    info = None
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and (a.poll() is None) == (b.poll() is None):
            time.sleep(0.05)
        info = _wait_info(paths)
        loser, winner = (a, b) if a.poll() is not None else (b, a)
        assert loser.wait(30) == 0 and winner.poll() is None
        printed = json.loads(loser.stdout.readline())  # type: ignore[union-attr]
        assert printed["instance_id"] == info.instance_id and printed["url"] == info.url
        if os.name != "nt":
            assert info.pid == winner.pid
    finally:
        if info:
            _stop(info, a, b)
        else:
            a.kill()
            b.kill()


def test_d3_stale_daemon_json_replaced_and_foreign_instance_ignored(tmp_path: Path, paths: Paths) -> None:
    paths.ensure_run_dir()
    stale = DaemonInfo.new(1)
    stale.pid = 999999
    write_info(paths, stale)
    assert healthy_info(paths) is None
    srv = Served(tmp_path)
    try:
        info, _ = srv.wait_ready()
        assert info.instance_id != stale.instance_id
        # a file naming another instance id for a live port is not trusted
        spoof = DaemonInfo.new(info.port, token=info.token)
        write_info(paths, spoof)
        assert healthy_info(paths) is None
        write_info(paths, info)
        assert healthy_info(paths) is not None
    finally:
        srv.stop()


def test_ensure_daemon_without_start_raises(paths: Paths) -> None:
    paths.ensure_run_dir()
    with pytest.raises(RuntimeError):
        ensure_daemon(paths, start=False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_d4_modes(tmp_path: Path, paths: Paths) -> None:
    p = _serve(tmp_path)
    info = None
    try:
        info = _wait_info(paths)
        assert paths.run_dir.stat().st_mode & 0o777 == 0o700
        assert paths.info_path.stat().st_mode & 0o777 == 0o600
    finally:
        _stop_or_kill(info, p)


def test_d8_token_is_random_urlsafe_and_changes(tmp_path: Path, paths: Paths) -> None:
    tokens = []
    for _ in range(2):
        srv = Served(tmp_path)
        info, _ = srv.wait_ready()
        tokens.append(info.token)
        assert len(info.token) >= 43 and re.fullmatch(r"[A-Za-z0-9_-]+", info.token)
        assert srv.stop() == 0
        assert not paths.info_path.exists()  # removed before the process exits: no polling needed
    assert tokens[0] != tokens[1]


def test_instance_lock_is_exclusive(tmp_path: Path) -> None:
    a, b = InstanceLock(tmp_path / "l"), InstanceLock(tmp_path / "l")
    assert a.acquire()
    assert not b.acquire()
    a.release()
    assert b.acquire()
    b.release()


def test_info_roundtrip_and_garbage(paths: Paths) -> None:
    paths.ensure_run_dir()
    assert read_info(paths) is None
    paths.info_path.write_text("{not json")
    assert read_info(paths) is None
    info = DaemonInfo.new(1234)
    write_info(paths, info)
    assert read_info(paths) == info


def test_config_defaults_and_unknown_keys(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "missing.toml")
    assert (cfg.port, cfg.idle_exit_minutes, cfg.mcp_calls_per_minute, cfg.mcp_structured_content) == (
        0,
        60.0,
        240,
        True,
    )
    f = tmp_path / "c.toml"
    f.write_text(
        "port = 5000\nidle_exit_minutes = 0.5\nbogus = 1\n"
        "[mcp]\ncalls_per_minute = 10\nstructured_content = false\n"
        "[poll]\nplacements_min_s = 1.5\n"
    )
    cfg = load_config(f)
    assert cfg.port == 5000 and cfg.idle_exit_minutes == 0.5 and cfg.mcp_calls_per_minute == 10
    assert cfg.mcp_structured_content is False and cfg.poll_placements_min_s == 1.5
    assert any("bogus" in w for w in cfg.warnings)
    f.write_text("port = [")
    assert load_config(f).warnings


def test_paths_from_env(tmp_path: Path) -> None:
    p = Paths.from_env(
        {
            "COPPERLINT_RUN_DIR": str(tmp_path / "r"),
            "COPPERLINT_DATA_DIR": str(tmp_path / "d"),
            "COPPERLINT_CONFIG": str(tmp_path / "c.toml"),
        }
    )
    assert (p.run_dir, p.data_dir, p.config_path) == (tmp_path / "r", tmp_path / "d", tmp_path / "c.toml")
    assert (
        p.info_path.name == "daemon.json"
        and p.lock_path.name == "daemon.lock"
        and p.log_path.name == "daemon.log"
    )


def test_serve_refuses_bad_host_in_config(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text('host = "0.0.0.0"\n')
    p = _serve(tmp_path)
    assert p.wait(45) == 2
    assert "host" in p.stderr.read()  # type: ignore[union-attr]
