"""Finding running KiCad instances for live sessions.

kicad-python (kipy) connects to ``KICAD_API_SOCKET`` when set (KiCad sets it for plugins it launches),
else to a fixed default: ``ipc://<tempdir>\\kicad\\api.sock`` on Windows, ``ipc:///tmp/kicad/api.sock``
elsewhere (or the flatpak cache path when it exists). KiCad's first instance listens there; later
instances add their process id (``api-<pid>.sock``). NNG serves ``ipc://`` URLs as Unix sockets on
Linux / macOS and as named pipes (``\\\\.\\pipe\\<path>``) on Windows, so on Windows the pipe list is
read instead of the folder.

``candidates`` only lists endpoints; ``probe`` connects (kipy, imported lazily) with a short timeout and
reports the open board. ``discover`` does both, at most every few seconds.
"""

from __future__ import annotations

import glob
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

__all__ = ["candidates", "default_socket", "discover", "normalise_socket", "probe"]

PROBE_TIMEOUT_MS = 2_000
CACHE_S = 5.0
_SOCK_NAME = re.compile(r"^api(-\d+)?\.sock$")
_PIPE_NAME = re.compile(r"kicad[\\/]api(-\d+)?\.sock$", re.IGNORECASE)


def _windows_pipes() -> list[str]:
    try:
        return os.listdir("\\\\.\\pipe\\")
    except OSError:
        return []


def candidates(
    env: Mapping[str, str] | None = None,
    *,
    windows: bool | None = None,
    tempdir: str | None = None,
    pipes: Callable[[], Iterable[str]] = _windows_pipes,
    home: str | None = None,
) -> list[str]:
    """``ipc://`` URLs worth probing, the kipy default first, without duplicates."""
    e = os.environ if env is None else env
    win = os.name == "nt" if windows is None else windows
    out: list[str] = []

    def add(url: str) -> None:
        if url not in out:
            out.append(url)

    if e.get("KICAD_API_SOCKET"):
        add(e["KICAD_API_SOCKET"])
    if win:
        tmp = tempdir or tempfile.gettempdir()
        add(f"ipc://{tmp}\\kicad\\api.sock")
        for name in sorted(pipes()):
            if _PIPE_NAME.search(name):
                add(f"ipc://{name}")
        return out
    roots = ["/tmp/kicad"]
    h = home if home is not None else e.get("HOME", "")
    if h:
        roots.append(f"{h}/.var/app/org.kicad.KiCad/cache/tmp/kicad")
    for root in roots:
        for path in sorted(glob.glob(f"{root}/api*.sock")):
            if _SOCK_NAME.match(Path(path).name):
                add(f"ipc://{path}")
    if not out:
        add("ipc:///tmp/kicad/api.sock")
    return out


def default_socket(
    env: Mapping[str, str] | None = None,
    *,
    windows: bool | None = None,
    tempdir: str | None = None,
    home: str | None = None,
    exists: Callable[[str], bool] = os.path.exists,
) -> str:
    """The endpoint kicad-python connects to when no socket is given: ``KICAD_API_SOCKET``, else
    ``ipc://<tempdir>/kicad/api.sock`` (backslashes) on Windows, the flatpak cache socket when it exists, else
    ``ipc:///tmp/kicad/api.sock``. Same rule as kipy 0.9.3 (``_default_socket_path``), repeated here so
    that two sessions on one KiCad get one identity whether or not the socket was spelled out."""
    e = os.environ if env is None else env
    if e.get("KICAD_API_SOCKET"):
        return normalise_socket(e["KICAD_API_SOCKET"])
    win = os.name == "nt" if windows is None else windows
    if win:
        return normalise_socket(f"ipc://{tempdir or tempfile.gettempdir()}\\kicad\\api.sock")
    h = home if home is not None else e.get("HOME", "")
    flatpak = f"{h}/.var/app/org.kicad.KiCad/cache/tmp/kicad/api.sock"
    if h and exists(flatpak):
        return f"ipc://{flatpak}"
    return "ipc:///tmp/kicad/api.sock"


def normalise_socket(url: str) -> str:
    """Comparable form of an ``ipc://`` URL: trimmed, scheme in lower case, the path in the platform's
    case and separator convention (``os.path.normcase``: lower case with backslashes on Windows, unchanged
    elsewhere)."""
    u = url.strip()
    if u[:6].lower() == "ipc://":
        return "ipc://" + os.path.normcase(u[6:])
    return u


def probe(url: str, token: str | None = None, timeout_ms: int = PROBE_TIMEOUT_MS) -> dict[str, Any] | None:
    """``{"socket", "board"}`` when a KiCad answers at ``url``; ``board`` is None without an open board."""
    try:
        from copperlint.bridge.kicad_ipc.kipy_adapter import KipyBackend
    except ImportError:
        return None
    try:
        backend = KipyBackend(url, token, timeout_ms=timeout_ms)
        backend.ping()
    except Exception:  # noqa: BLE001 - nothing listening, wrong peer, timeout: not an instance
        return None
    board: str | None = None
    try:
        if backend.has_board():
            board = backend.board_path() or None
    except Exception:  # noqa: BLE001
        board = None
    return {"socket": url, "board": board}


_cache_lock = threading.Lock()
_cache: tuple[float, list[dict[str, Any]]] | None = None


def discover(
    *,
    clock: Callable[[], float] = time.monotonic,
    find: Callable[[], list[str]] = candidates,
    check: Callable[[str], dict[str, Any] | None] = probe,
) -> list[dict[str, Any]]:
    """Answering KiCad instances (cached for ``CACHE_S`` seconds)."""
    global _cache
    now = clock()
    with _cache_lock:
        if _cache is not None and now - _cache[0] < CACHE_S:
            return [dict(x) for x in _cache[1]]
    found = [hit for url in find() if (hit := check(url)) is not None]
    with _cache_lock:
        _cache = (now, found)
    return [dict(x) for x in found]
