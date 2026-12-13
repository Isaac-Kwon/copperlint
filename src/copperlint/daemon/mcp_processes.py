"""``copperlint mcp-connections``: the MCP stdio processes of this installed program, listed or closed.

The Windows installer and the desktop app cannot replace a program that an AI tool keeps running, so after the
person approves they close exactly these: processes whose executable is this ``copperlint.exe`` and whose
first argument is ``mcp-stdio``. Never a process picked by name, never another copy of copperlint.
"""

from __future__ import annotations

import http.client
import ntpath
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from copperlint.daemon import client
from copperlint.daemon.runtime import Paths, is_frozen, read_info

EXIT_NONE = 0
"""Nothing to close, or everything was closed."""
EXIT_ERROR = 2
"""Also what an older program without this command answers."""
EXIT_FOUND = 10
EXIT_BUSY = 11
"""The app's daemon is working on a board: nothing is closed."""
EXIT_LEFT = 12
"""Some connections could not be closed."""


@dataclass(frozen=True)
class Proc:
    pid: int
    exe: str
    """Full path of the executable, as resolved by the caller."""
    argv: tuple[str, ...]
    parent: str | None = None
    """File name of the program that started it, when known."""


def _same_path(a: str, b: str) -> bool:
    return ntpath.normcase(ntpath.normpath(a)) == ntpath.normcase(ntpath.normpath(b))


def select_mcp(processes: Iterable[Proc], program: str, own_pid: int) -> list[Proc]:
    """The MCP stdio connections among ``processes`` that run ``program``, by pid."""
    found = [
        p
        for p in processes
        if p.pid != own_pid and _same_path(p.exe, program) and len(p.argv) > 1 and p.argv[1] == "mcp-stdio"
    ]
    return sorted(found, key=lambda p: p.pid)


def describe(found: Sequence[Proc]) -> str:
    """One line for a dialog; it starts with the number of connections."""
    n = len(found)
    text = f"{n} MCP connection{'' if n == 1 else 's'} (copperlint.exe mcp-stdio)"
    parents = sorted({p.parent for p in found if p.parent})
    return f"{text}, started by {', '.join(parents)}" if parents else text


def _daemon_busy() -> bool:
    info = read_info(Paths.from_env())
    if info is None or info.host != "app" or client.health(info) is None:
        return False
    try:
        return client.call(info, "GET", "/api/v1/status").get("busy") is True
    except (OSError, http.client.HTTPException, client.DaemonHttpError):
        return False  # stopping the daemon asks it again


def cmd_mcp_connections(close: bool) -> int:
    if sys.platform != "win32" or not is_frozen():
        print("error: only the installed Windows program has connections to close", file=sys.stderr)
        return EXIT_ERROR
    from copperlint.daemon import win_processes

    program = os.path.realpath(sys.executable)
    found = select_mcp(win_processes.running(program), program, os.getpid())
    if not found:
        return EXIT_NONE
    if _daemon_busy():
        print("busy")
        return EXIT_BUSY
    if not close:
        print(describe(found))
        return EXIT_FOUND
    for proc in found:
        win_processes.terminate(proc.pid, program)
    left = select_mcp(win_processes.running(program), program, os.getpid())
    if left:
        print(describe(left))
        return EXIT_LEFT
    print(f"closed {describe(found)}")
    return EXIT_NONE
