"""The files shared with the desktop app and the KiCad plugin. The literal documents below are the shared
fixtures: the plugin and the app embed the same ones."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon import desktop, runtime
from copperlint.daemon.runtime import Paths

DESKTOP_JSON = r"""
{
  "exe": "C:\\Users\\me\\AppData\\Local\\copperlint\\copperlint-desktop.exe",
  "schema": "copperlint/desktop@0",
  "sidecar": "C:\\Users\\me\\AppData\\Local\\copperlint\\copperlint\\copperlint.exe",
  "updated_at": "2026-12-13T10:00:00Z",
  "version": "0.2.0"
}
"""
HOST_JSON = """
{"chosen_at": "2026-12-13T10:00:00Z", "chosen_by": "app", "host": "app", "schema": "copperlint/daemon-host@0"}
"""
SETTINGS_JSON = """
{"pending_update": null, "schema": "copperlint/desktop-settings@0", "update_check": true}
"""
DAEMON_JSON = r"""
{"exe": "C:\\...\\copperlint\\copperlint.exe", "host": "app", "instance_id": "7f2a03657e662dc4", "pid": 16004,
 "port": 52311, "schema": "copperlint/daemon@0", "started_at": "2026-12-13T10:00:00Z", "token": "<secret>",
 "url": "http://127.0.0.1:52311", "version": "0.2.0"}
"""
STATUS_JSON = r"""
{"busy": false, "busy_sessions": [], "exe": "C:\\...\\copperlint.exe", "host": "app",
 "instance_id": "7f2a03657e662dc4", "live_sessions": 1, "mcp_chats": 0, "mcp_clients": 2,
 "open_in": "auto", "pid": 16004,
 "port": 52311, "sessions": [{"board": "demo", "connection": "connected", "mode": "live", "session": "s1"}],
 "setting_host": "app", "started_at": "2026-12-13T10:00:00Z", "this_kicad_session": "s1", "version": "0.2.0",
 "window_logins": 1}
"""


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    monkeypatch.setattr(desktop, "supported", lambda: True)
    p = Paths(tmp_path / "run", tmp_path / "data", tmp_path / "config.toml")
    p.run_dir.mkdir()
    p.data_dir.mkdir()
    return p


def install(paths: Paths, **changes: Any) -> dict[str, Any]:
    """The shared ``desktop.json`` with its two programs put under the test folder."""
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    root = paths.data_dir.parent / "app"
    (root / "copperlint").mkdir(parents=True, exist_ok=True)
    exe, sidecar = root / "copperlint-desktop.exe", root / "copperlint" / "copperlint.exe"
    exe.write_bytes(b"")
    sidecar.write_bytes(b"")
    doc = {**json.loads(DESKTOP_JSON), "exe": str(exe), "sidecar": str(sidecar), **changes}
    (paths.data_dir / "desktop.json").write_text(json.dumps(doc), encoding="utf-8")
    return doc


def test_a_registered_app_is_read(paths: Paths) -> None:
    doc = install(paths, extra="ignored")
    app = desktop.read_desktop(paths)
    assert app == desktop.DesktopApp(doc["exe"], doc["sidecar"], "0.2.0")


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": "copperlint/desktop@1"},
        {"exe": "copperlint-desktop.exe"},
        {"exe": 5},
        {"sidecar": None},
        {"version": ""},
        {"version": 2},
        {"exe": "SIDECAR"},  # an existing file with the wrong name
        {"sidecar": "EXE"},
        {"exe": "MISSING"},
    ],
)
def test_each_broken_rule_makes_the_app_file_absent(paths: Paths, changes: dict[str, Any]) -> None:
    good = install(paths)
    swap = {
        "SIDECAR": good["sidecar"],
        "EXE": good["exe"],
        "MISSING": str(paths.data_dir / "no" / "copperlint-desktop.exe"),
    }
    install(paths, **{k: swap.get(v, v) if isinstance(v, str) else v for k, v in changes.items()})
    assert desktop.desktop_state(paths) == (None, "invalid desktop.json")


@pytest.mark.parametrize("key", ["exe", "sidecar"])
def test_a_network_path_is_not_a_program(paths: Paths, key: str) -> None:
    good = install(paths)
    # another spelling of the same existing file that starts like a network path
    unc = ("\\\\?\\" if os.name == "nt" else "/") + good[key]
    assert Path(unc).is_file()
    install(paths, **{key: unc})
    assert desktop.desktop_state(paths) == (None, "invalid desktop.json")


def test_no_file_bad_json_and_other_systems(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    assert desktop.desktop_state(paths) == (None, "no desktop.json")
    (paths.data_dir / "desktop.json").write_text("{", encoding="utf-8")
    assert desktop.desktop_state(paths) == (None, "invalid desktop.json")
    install(paths)
    monkeypatch.setattr(desktop, "supported", lambda: False)
    assert desktop.desktop_state(paths) == (None, "no desktop.json")


def test_the_host_setting(paths: Paths) -> None:
    target = paths.data_dir / "daemon-host.json"
    assert desktop.read_host_setting(paths) is None
    target.write_text(HOST_JSON, encoding="utf-8")
    assert desktop.read_host_setting(paths) == "app"
    for host, want in (("plugin", "plugin"), ("cli", None), (3, None)):
        target.write_text(json.dumps({**json.loads(HOST_JSON), "host": host}), encoding="utf-8")
        assert desktop.read_host_setting(paths) == want
    desktop.write_host_setting(paths, "plugin", "window")
    doc = json.loads(target.read_text(encoding="utf-8"))
    assert doc["host"] == "plugin" and doc["chosen_by"] == "window" and doc["schema"] == desktop.HOST_SCHEMA
    assert list(doc) == sorted(doc) and target.read_bytes().endswith(b"}\n")


def test_daemon_json_with_and_without_the_new_keys(paths: Paths) -> None:
    paths.info_path.write_text(DAEMON_JSON, encoding="utf-8")
    info = runtime.read_info(paths)
    assert info is not None and info.host == "app" and info.exe.endswith("copperlint.exe")
    assert info.to_json() == json.loads(DAEMON_JSON)
    assert "token" not in info.public()
    old = {k: v for k, v in json.loads(DAEMON_JSON).items() if k not in ("host", "exe")}
    paths.info_path.write_text(json.dumps(old), encoding="utf-8")
    info = runtime.read_info(paths)
    assert info is not None and info.host == "unknown" and info.exe == ""


@pytest.mark.parametrize(
    ("setting", "d_host", "d_version", "app_version", "want"),
    [
        ("app", None, "0.2.0", "0.2.0", None),
        ("app", "app", "0.2.0", "0.2.0", None),
        ("app", "plugin", "0.2.0", "0.2.0", "host"),
        ("app", "unknown", "0.1.1", "0.2.0", "host"),
        ("app", "app", "0.1.1", "0.2.0", "version"),
        ("app", "app", "0.1.1", None, None),
        ("plugin", "app", "0.2.0", "0.2.0", "host"),
        ("plugin", "cli", "0.1.1", "0.2.0", None),
        (None, "app", "0.1.1", "0.2.0", None),
    ],
)
def test_mismatch(
    setting: str | None, d_host: str | None, d_version: str, app_version: str | None, want: str | None
) -> None:
    assert desktop.mismatch(setting, d_host, d_version, app_version) == want
