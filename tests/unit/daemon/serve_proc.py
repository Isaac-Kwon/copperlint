"""Start and stop a real ``copperlint serve`` process without timing guesses.

Startup of a fresh interpreter takes seconds on a loaded or virus-scanned machine, so a test must not
poll for a fixed number of seconds. ``serve`` reads the process's own readiness line (printed once the
socket is bound and ``daemon.json`` is written) on a helper thread and ``wait_ready`` returns when that
line arrives, or fails at once when the process exits first. The long limit is only a backstop against a
hang, never the expected path. ``stop`` waits for the process exit, which happens after ``daemon.json``
is removed and the lock released, so no later polling of those files is needed.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from copperlint.daemon import client
from copperlint.daemon.runtime import DaemonInfo, Paths, healthy_info

HANG_BACKSTOP_S = 180.0


def serve_env(root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("COPPERLINT_")}
    env["COPPERLINT_RUN_DIR"] = str(root / "run")
    env["COPPERLINT_DATA_DIR"] = str(root / "data")
    env["COPPERLINT_CONFIG"] = str(root / "config.toml")
    return env


class Served:
    """A running ``copperlint serve`` and the first line it printed."""

    def __init__(self, root: Path, *args: str, stderr: bool = True, console: bool = False) -> None:
        self.paths = Paths(root / "run", root / "data", root / "config.toml")
        self.env = serve_env(root)
        self.proc: subprocess.Popen[str] = subprocess.Popen(
            [sys.executable, "-m", "copperlint", "serve", *args],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if stderr else None,
            text=True,
        )
        self._first: queue.Queue[str] = queue.Queue(maxsize=1)
        threading.Thread(target=self._read_first, daemon=True).start()
        self.console: queue.Queue[str] = queue.Queue()
        """With ``console``: the daemon's stderr lines (``--launch-url-on-console`` prints links there)."""
        if console and stderr:
            threading.Thread(target=self._read_console, daemon=True).start()

    def _read_console(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.console.put(line)

    def console_line(self, needle: str, timeout_s: float = 60.0) -> str:
        """The next stderr line that contains ``needle``."""
        while True:
            try:
                line = self.console.get(timeout=timeout_s)
            except queue.Empty:
                raise AssertionError(f"the daemon printed no line with {needle!r}") from None
            if needle in line:
                return line

    def _read_first(self) -> None:
        assert self.proc.stdout is not None
        self._first.put(self.proc.stdout.readline())  # "" at EOF: the process ended without a line

    def wait_ready(self) -> tuple[DaemonInfo, str]:
        """The daemon's info and its first output line; raises when the process ends without serving."""
        try:
            line = self._first.get(timeout=HANG_BACKSTOP_S)
        except queue.Empty:
            raise AssertionError(f"serve printed nothing in {HANG_BACKSTOP_S:g} s (hung)") from None
        if not line:
            raise AssertionError(f"serve exited with {self.proc.wait(30)} before it was ready")
        info = healthy_info(self.paths)
        assert info is not None, "serve printed its line but daemon.json does not answer"
        return info, line

    def stop(self) -> int:
        """Ask the daemon to shut down and wait for the process (``daemon.json`` is gone by then)."""
        info = healthy_info(self.paths)
        if info is not None:
            try:
                client.call(info, "POST", "/api/v1/shutdown", {})
            except Exception:  # noqa: BLE001
                pass
        try:
            return self.proc.wait(HANG_BACKSTOP_S)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait(30)

    def kill(self) -> None:
        self.proc.kill()
        self.proc.wait(30)
