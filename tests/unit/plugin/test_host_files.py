"""The contract files as the plugin reads and writes them."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from .fakes import C2_DESKTOP, C3_HOST, C4_SETTINGS, C5_DAEMON, load, put, register_app

hosts: Any = load("hosts")


def test_registered_app_is_read(env: dict[str, str], tmp_path: Path) -> None:
    assert hosts.read_desktop() is None
    doc = register_app(tmp_path)
    assert hosts.read_desktop() == doc
    Path(doc["sidecar"]).unlink()  # uninstalled: seen at once
    assert hosts.read_desktop() is None


def test_no_app_outside_windows(env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    register_app(tmp_path)
    monkeypatch.setattr(sys, "platform", "linux")
    assert hosts.read_desktop() is None


@pytest.mark.parametrize("key", ["exe", "sidecar"])
@pytest.mark.parametrize("start", ["\\\\", "//", "\\/"])
def test_a_program_on_a_network_share_is_refused(
    env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, start: str
) -> None:
    doc = register_app(tmp_path)
    doc[key] = f"{start}server/share/{Path(doc[key]).name}"
    put(tmp_path / "data" / "desktop.json", doc)
    monkeypatch.setattr(Path, "is_file", lambda self: True)  # even a share that answers
    monkeypatch.setattr(Path, "is_absolute", lambda self: True)
    assert hosts.read_desktop() is None


@pytest.mark.parametrize(
    "change",
    [
        {"schema": "copperlint/desktop@1"},
        {"exe": "copperlint-desktop.exe"},
        {"exe": None},
        {"sidecar": "{dir}/other.exe"},
        {"exe": "{dir}/missing/copperlint-desktop.exe"},
        {"version": ""},
        {"version": 2},
    ],
)
def test_each_broken_rule_makes_the_registration_absent(
    env: dict[str, str], tmp_path: Path, change: dict[str, Any]
) -> None:
    doc = register_app(tmp_path)
    put(tmp_path / "app" / "other.exe", "x")
    for key, value in change.items():
        doc[key] = value.replace("{dir}", str(tmp_path / "app")) if isinstance(value, str) else value
    put(tmp_path / "data" / "desktop.json", doc)
    assert hosts.read_desktop() is None


def test_the_verbatim_examples(env: dict[str, str], tmp_path: Path) -> None:
    put(tmp_path / "data" / "desktop.json", C2_DESKTOP)
    assert hosts.read_desktop() is None  # its files do not exist here
    put(tmp_path / "data" / "desktop-settings.json", C4_SETTINGS)
    put(tmp_path / "data" / "daemon-host.json", C3_HOST)
    assert hosts.read_setting() == "app"
    put(tmp_path / "run" / "daemon.json", C5_DAEMON)
    info = hosts.read_daemon()
    assert info["host"] == "app" and info["port"] == 52311 and info["exe"].endswith("copperlint.exe")
    old = json.loads(C5_DAEMON)
    del old["host"], old["exe"]
    put(tmp_path / "run" / "daemon.json", old)
    info = hosts.read_daemon()
    assert info["host"] == "unknown" and info["exe"] == ""


def test_setting_values(env: dict[str, str], tmp_path: Path) -> None:
    path = tmp_path / "data" / "daemon-host.json"
    assert hosts.read_setting() is None
    for text in (C3_HOST.replace('"app", "schema"', '"cloud", "schema"'), "{not json", "[1]"):
        put(path, text)
        assert hosts.read_setting() is None
    for host in ("plugin", "app"):
        hosts.write_setting(host)
        assert hosts.read_setting() == host
    text = path.read_bytes().decode()
    doc = json.loads(text)
    assert doc["chosen_by"] == "plugin" and doc["schema"] == "copperlint/daemon-host@0"
    assert text == json.dumps(doc, indent=2, sort_keys=True) + "\n"
    assert [p.name for p in path.parent.iterdir()] == ["daemon-host.json"]
    with pytest.raises(ValueError):
        hosts.write_setting("cloud")


@pytest.mark.parametrize(
    ("setting", "host", "version", "app", "expected"),
    [
        ("app", None, None, "0.2.0", None),
        ("app", "app", "0.2.0", "0.2.0", None),
        ("app", "plugin", "0.2.0", "0.2.0", "host"),
        ("app", "app", "0.1.0", "0.2.0", "version"),
        ("plugin", "app", "0.2.0", "0.2.0", "host"),
        ("plugin", "cli", "0.1.0", "0.2.0", None),
        (None, "app", "0.2.0", "0.2.0", None),
    ],
)
def test_mismatch(
    setting: str | None, host: str | None, version: str | None, app: str, expected: str | None
) -> None:
    assert hosts.mismatch(setting, host, version, app) == expected
