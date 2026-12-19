"""PNG screenshot wait: a browser that hands off to a running instance exits 0 before the file exists."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import pytest

from copperlint.render import png

PNG_HEADER = b"\x89PNG\r\n\x1a\n"


def test_run_browser_waits_for_screenshot_after_zero_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shot = tmp_path / "shot.png"

    def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        threading.Timer(0.3, shot.write_bytes, args=(PNG_HEADER + b"data",)).start()
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(png.subprocess, "run", fake_run)
    assert png._run_browser(["browser"], shot, 5.0) is True
    assert shot.read_bytes().startswith(PNG_HEADER)


def test_run_browser_gives_up_when_screenshot_never_appears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shot = tmp_path / "shot.png"

    def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(png.subprocess, "run", fake_run)
    started = time.monotonic()
    assert png._run_browser(["browser"], shot, 0.5) is False
    assert time.monotonic() - started < 5.0
