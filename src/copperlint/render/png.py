"""Optional PNG of an SVG through a locally installed Edge or Chrome in headless mode.

Never required: ``find_browser`` returns ``None`` when there is none, and callers fall back to SVG.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_NAMES = ("msedge", "microsoft-edge", "google-chrome", "chrome", "chromium", "chromium-browser")
_WINDOWS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)
_POLL_STEP_S = 0.1
_SIZE = re.compile(r'<svg\b[^>]*?\bwidth="(\d+)"[^>]*?\bheight="(\d+)"')


def find_browser() -> Path | None:
    for name in _NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)
    if os.name == "nt":
        for cand in _WINDOWS:
            if Path(cand).is_file():
                return Path(cand)
    return None


def svg_to_png(svg_text: str, out: Path, browser: Path | None = None, timeout_s: float = 60.0) -> bool:
    """Screenshot ``svg_text`` to ``out``. Returns ``False`` when no browser is available or it fails."""
    exe = browser or find_browser()
    m = _SIZE.search(svg_text)
    if exe is None or m is None:
        return False
    width, height = int(m.group(1)), int(m.group(2))
    # A browser that handed the job to a running instance may still hold its profile files open
    # when we leave; that must not turn a finished screenshot into an error.
    with tempfile.TemporaryDirectory(prefix="copperlint-png-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        src = work / "board.svg"
        src.write_text(svg_text, encoding="utf-8")
        shot = work / "shot.png"
        cmd = [
            str(exe),
            "--headless",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--user-data-dir={work / 'profile'}",
            f"--screenshot={shot}",
            f"--window-size={width},{height}",
            src.as_uri(),
        ]
        if not _run_browser(cmd, shot, timeout_s):
            # Some Linux hosts (e.g. Ubuntu 24.04 with restricted user namespaces) cannot start the
            # browser sandbox. The page is our own escaped SVG with no scripts, so retry without it.
            if not sys.platform.startswith("linux") or not _run_browser(
                [*cmd[:1], "--no-sandbox", *cmd[1:]], shot, timeout_s
            ):
                return False
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(shot, out)
    return True


def _run_browser(cmd: list[str], shot: Path, timeout_s: float) -> bool:
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=timeout_s, stdin=subprocess.DEVNULL, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if proc.returncode != 0:
        return _has_shot(shot)
    # Exit 0 does not mean the PNG is written: a browser that is already running takes the job over
    # and its launcher exits at once while the screenshot lands a few seconds later. Poll for it.
    deadline = time.monotonic() + timeout_s
    while not _has_shot(shot):
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_STEP_S)
    return True


def _has_shot(shot: Path) -> bool:
    return shot.is_file() and shot.stat().st_size > 0
