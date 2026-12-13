"""What a toolbar press starts, by the chosen host, the registered app and the running daemon."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from .fakes import PLUGIN, choose, load, register_app

launcher: Any = load("launcher")
COMMAND = ["py", "-m", "copperlint"]
WINDOW = [sys.executable, str(PLUGIN / "status_window.py")]
PROGRESS = [sys.executable, "PROGRESS"]


def press(tmp_path: Path, action: str) -> list[str]:
    (tmp_path / "launcher.json").write_text(json.dumps({"command": COMMAND}))
    calls: list[tuple[list[str], dict[str, Any]]] = []
    assert launcher.run(action, here=tmp_path, popen=lambda a, **k: calls.append((a, k))) == 0
    (args, kw), *rest = calls
    assert not rest and kw["stdin"] is not None
    return args


def usual(tmp_path: Path, action: str) -> list[str]:
    if action in ("start", "show"):
        return [sys.executable, str(tmp_path / "progress.py"), action]
    return [*COMMAND, "plugin-action", action]


# setting, app registered, running daemon (host, version) or None, what is started
ROWS: list[tuple[str | None, bool, tuple[str | None, str] | None, str]] = [
    (None, False, None, "usual"),
    (None, False, ("app", "0.2.0"), "usual"),
    (None, True, None, "window"),
    (None, True, ("plugin", "0.2.0"), "window"),
    ("app", True, None, "sidecar"),
    ("app", True, ("app", "0.2.0"), "sidecar"),
    ("app", True, ("plugin", "0.2.0"), "window"),
    ("app", True, ("app", "0.1.0"), "window"),
    ("app", True, (None, "0.2.0"), "window"),
    ("app", False, None, "window"),
    ("plugin", True, ("app", "0.2.0"), "window"),
    ("plugin", True, ("plugin", "0.1.0"), "usual"),
    ("plugin", True, ("cli", "0.2.0"), "usual"),
    ("plugin", True, None, "usual"),
    ("plugin", False, ("app", "0.2.0"), "usual"),
]


@pytest.mark.parametrize("action", ["start", "show", "lint", "clear"])
@pytest.mark.parametrize(("setting", "registered", "running", "expected"), ROWS)
def test_decision_table(
    env: dict[str, str],
    tmp_path: Path,
    daemons: Any,
    action: str,
    setting: str | None,
    registered: bool,
    running: tuple[str | None, str] | None,
    expected: str,
) -> None:
    app = register_app(tmp_path) if registered else None
    if setting:
        choose(tmp_path, setting)
    if running:
        daemons(host=running[0], version=running[1])
    args = press(tmp_path, action)
    if expected == "usual":
        assert args == usual(tmp_path, action)
    elif expected == "window":
        assert args == [*WINDOW, action]
    else:
        assert app is not None
        assert args == [app["sidecar"], "plugin-action", action]


def test_status_action_opens_the_status_window(env: dict[str, str], tmp_path: Path) -> None:
    assert press(tmp_path, "status") == WINDOW


def test_no_probe_without_an_app_and_with_the_plugin_chosen(
    env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts: Any = load("hosts")
    monkeypatch.setattr(hosts, "probe", lambda *a: pytest.fail("probed"))
    choose(tmp_path, "plugin")
    assert hosts.route("lint") is None


def test_a_failure_while_deciding_keeps_the_usual_path(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts: Any = load("hosts")

    def boom(*a: Any) -> None:
        raise RuntimeError("no home directory")

    monkeypatch.setattr(hosts, "read_setting", boom)
    assert hosts.route("start") is None
