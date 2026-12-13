"""Opening the copperlint window: the daemon hands a fresh launch link to an opener itself, the person's
browser or the registered desktop app.

The link carries a one-time code, so no bearer client ever gets it back. The OS opener is used directly
(Windows ``os.startfile``, macOS ``/usr/bin/open``, Linux ``xdg-open``) and never Python's ``webbrowser``,
which follows an inherited ``BROWSER`` variable that another program could have set.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from copperlint.daemon import desktop

if TYPE_CHECKING:
    from copperlint.daemon.runtime import Paths

Opener = Callable[[str], str]
"""Opens a URL in the person's browser and returns the name of the opener used; raises ``OSError`` when it
could not."""

OPEN_TIMEOUT_S = 10.0
_LINUX_OPENERS = ("/usr/bin/xdg-open", "/usr/local/bin/xdg-open")


def _reap(proc: subprocess.Popen[bytes]) -> None:
    threading.Thread(target=proc.wait, name="copperlint-opener-reap", daemon=True).start()


def open_in_browser(url: str) -> str:
    """Open ``url`` with the operating system's handler for http links."""
    if os.name == "nt":
        os.startfile(url)  # noqa: S606 # pyright: ignore[reportAttributeAccessIssue]  (ShellExecute "open")
        return "os.startfile"
    devnull = subprocess.DEVNULL
    if sys.platform == "darwin":
        try:
            subprocess.run(  # noqa: S603
                ["/usr/bin/open", url], stdin=devnull, stdout=devnull, stderr=devnull,
                timeout=OPEN_TIMEOUT_S, check=True,
            )  # fmt: skip
        except subprocess.SubprocessError as exc:
            raise OSError(f"/usr/bin/open failed: {exc}") from None
        return "/usr/bin/open"
    xdg = next((p for p in _LINUX_OPENERS if os.path.isfile(p)), None) or shutil.which("xdg-open")
    if xdg is None:
        raise OSError("xdg-open was not found")
    proc = subprocess.Popen(  # noqa: S603
        [xdg, url], stdin=devnull, stdout=devnull, stderr=devnull, start_new_session=True
    )
    try:
        code = proc.wait(timeout=OPEN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _reap(proc)  # some desktops keep xdg-open running while the browser starts
        return xdg
    if code != 0:
        raise OSError(f"xdg-open exited with code {code}")
    return xdg


def open_link(
    url: str, paths: Paths, open_in: str, *, browser: Opener | None = None
) -> tuple[str, str, str | None]:
    """Hand ``url`` to the desktop app or the browser, as ``open_in`` (``auto``, ``app``, ``browser``) says.
    Returns where it went (``app`` or ``browser``), the opener's name, and why the app was not used when it
    should have been. Raises ``OSError`` when the browser was needed and could not be opened."""
    app, reason = desktop.desktop_state(paths)
    wanted = open_in == "app"
    if open_in == "auto" and desktop.read_host_setting(paths) != "plugin":
        wanted = app is not None or reason == desktop.INVALID_FILE
    if wanted and app is not None:
        try:
            desktop.start_app(app.exe, ["--open", url])
            return "app", "the desktop app", None
        except OSError as exc:
            reason = type(exc).__name__
    used = (browser or open_in_browser)(url)
    return "browser", used, reason if wanted else None
