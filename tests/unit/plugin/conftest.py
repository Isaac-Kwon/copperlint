from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from .fakes import HOSTS_SYS, FakeDaemon, isolate


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Contract folders inside tmp_path, so that nothing of the machine's own copperlint is read."""
    values = isolate(tmp_path)
    monkeypatch.setattr(HOSTS_SYS, "platform", "win32")  # the desktop app exists on Windows only
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    for key in ("KICAD_API_SOCKET", "KICAD_API_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    return values


@pytest.fixture
def daemons(tmp_path: Path) -> Iterator[Any]:
    started: list[FakeDaemon] = []

    def start(**kw: Any) -> FakeDaemon:
        started.append(FakeDaemon(tmp_path, **kw))
        return started[-1]

    yield start
    for daemon in started:
        daemon.close()
