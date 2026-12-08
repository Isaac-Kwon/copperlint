"""One KiCad, one live session: an agent's open_session without a socket meets the plugin's session."""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon.kicad_discovery import default_socket, normalise_socket
from copperlint.daemon.runtime import Config, Paths
from copperlint.daemon.service import Daemon, SessionContext, SessionSpec


class _Live:
    def __init__(self, spec: SessionSpec, ctx: SessionContext) -> None:
        self.sid = ctx.sid
        self.spec = spec

    def info(self) -> dict[str, Any]:
        return {"session": self.sid}

    def close(self) -> None:
        pass

    def is_idle(self) -> bool:
        return True


@pytest.fixture
def daemon(tmp_path: Path) -> Daemon:
    return Daemon(
        Paths(tmp_path / "run", tmp_path / "data", tmp_path / "config.toml"),
        Config(),
        instance_id=secrets.token_hex(4),
        session_factory=_Live,  # type: ignore[arg-type]
    )


def test_default_socket_follows_the_environment_first() -> None:
    env = {"KICAD_API_SOCKET": "ipc:///tmp/kicad/api-77.sock"}
    assert default_socket(env, windows=False) == normalise_socket("ipc:///tmp/kicad/api-77.sock")
    assert default_socket({}, windows=False, home="/nonexistent", exists=lambda _p: False) == (
        "ipc:///tmp/kicad/api.sock"
    )
    flat = "ipc:///home/u/.var/app/org.kicad.KiCad/cache/tmp/kicad/api.sock"
    assert default_socket({}, windows=False, home="/home/u", exists=lambda _p: True) == flat


def test_socket_spelling_does_not_split_a_session() -> None:
    assert normalise_socket("  IPC:///tmp/kicad/api.sock ") == normalise_socket("ipc:///tmp/kicad/api.sock")
    a = SessionSpec("live", kicad_socket=None).key()
    b = SessionSpec("live", kicad_socket=default_socket()).key()
    assert a == b


def test_open_without_socket_after_the_plugin_gives_the_same_session(daemon: Daemon) -> None:
    plugin = daemon.open_session(SessionSpec("live", kicad_socket="ipc:///tmp/kicad/api-4242.sock"))
    agent = daemon.open_session(SessionSpec("live"))
    assert agent["session"] == plugin["session"]
    assert daemon.session_ids() == [plugin["session"]]


def test_open_with_the_default_socket_spelled_out_is_the_same_as_without(daemon: Daemon) -> None:
    first = daemon.open_session(SessionSpec("live"))
    second = daemon.open_session(SessionSpec("live", kicad_socket=default_socket()))
    assert first["session"] == second["session"]


def test_with_two_live_sessions_an_unspecified_one_opens_the_default_kicad(daemon: Daemon) -> None:
    a = daemon.open_session(SessionSpec("live", kicad_socket="ipc:///tmp/kicad/api-1.sock"))
    b = daemon.open_session(SessionSpec("live", kicad_socket="ipc:///tmp/kicad/api-2.sock"))
    assert a["session"] != b["session"]
    c = daemon.open_session(SessionSpec("live"))  # ambiguous: its own key, the default endpoint
    assert c["session"] not in (a["session"], b["session"])
    assert daemon.open_session(SessionSpec("live"))["session"] == c["session"]


def test_a_different_explicit_socket_is_a_different_session(daemon: Daemon) -> None:
    a = daemon.open_session(SessionSpec("live", kicad_socket="ipc:///tmp/kicad/api-1.sock"))
    b = daemon.open_session(SessionSpec("live", kicad_socket="ipc:///tmp/kicad/api-2.sock"))
    assert a["session"] != b["session"]
