"""Connect a coding agent from the copperlint window: register copperlint's MCP server with Claude Code and
copy the agent skills, the two steps ``claude mcp add`` and ``copperlint install-skills`` do in a terminal.

Registration runs Claude Code's own command (``claude mcp add --scope user``), so Claude Code keeps its
configuration the way it wants it; copperlint never edits Claude Code's files itself. The skills go to
Claude Code's skills folder (``~/.claude/skills``). Both are a person's action: the routes accept only the
window's login. Nothing is sent anywhere.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from copperlint.daemon.errors import ServiceError
from copperlint.daemon.runtime import is_frozen
from copperlint.mcp.schemas import PROFILE_NAMES

SERVER_NAME: Final = "copperlint"
HOST_NOTE: Final = "MCP clients set up earlier keep working: copperlint starts the daemon of the chosen host."
CLAUDE_TIMEOUT_S: Final = 60.0

Which = Callable[[str], str | None]
Runner = Callable[[list[str], float], tuple[int, str]]


def _run(cmd: list[str], timeout: float) -> tuple[int, str]:
    """Run ``cmd`` without a shell; exit code and combined output."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        p = subprocess.run(  # noqa: S603  (fixed argument list, no shell)
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags,
        )
    except subprocess.TimeoutExpired:
        return 124, f"{Path(cmd[0]).name} did not answer within {timeout:g} seconds"
    except OSError as exc:
        return 127, str(exc)
    return p.returncode, (p.stdout + p.stderr).strip()


def stdio_command(executable: str | None = None) -> list[str]:
    """What an MCP client runs to reach copperlint: the program running the daemon (the desktop app's bundled
    ``copperlint.exe``, or this Python), by its full path, so it works whatever the
    client's ``PATH`` is. A windowless ``pythonw`` (KiCad starts the daemon that way on Windows) is replaced
    by the console ``python`` next to it, which stdio needs."""
    if is_frozen():
        return [executable or sys.executable, "mcp-stdio"]
    exe = Path(executable or sys.executable)
    if exe.stem.lower() == "pythonw":
        console = exe.with_name("python" + exe.suffix)
        if console.is_file():
            exe = console
    return [str(exe), "-m", "copperlint", "mcp-stdio"]


def _quoted(word: str) -> str:
    return f'"{word}"' if any(c in word for c in " \t&()^'") else word


def status(
    *, which: Which = shutil.which, run: Runner = _run, check: bool = True, host: str = "cli"
) -> dict[str, Any]:
    """Whether Claude Code is installed and has copperlint registered, which skills are installed, and the
    configuration for other MCP clients (to copy)."""
    from copperlint.tools.skills_cli import available, default_dest

    cmd = stdio_command()
    claude = which("claude")
    registered: bool | None = None
    if claude and check:
        code, _ = run([claude, "mcp", "get", SERVER_NAME], CLAUDE_TIMEOUT_S)
        registered = code == 0
    dest = default_dest()
    try:
        skills = [{"name": d.name, "installed": (dest / d.name / "SKILL.md").is_file()} for d in available()]
    except FileNotFoundError:
        skills = []
    return {
        "claude": claude,
        "registered": registered,
        "host": host,
        "note": HOST_NOTE,
        "command": cmd,
        "claude_command": f"claude mcp add --scope user {SERVER_NAME} -- "
        + " ".join(_quoted(w) for w in cmd),
        "json": {"mcpServers": {SERVER_NAME: {"command": cmd[0], "args": cmd[1:]}}},
        "profiles": list(PROFILE_NAMES),
        "skills_dir": str(dest),
        "skills": skills,
    }


def register_claude(*, which: Which = shutil.which, run: Runner = _run) -> dict[str, Any]:
    """``claude mcp add --scope user copperlint -- <python> -m copperlint mcp-stdio``. An existing entry of
    that name is left alone (it may be the user's own) and reported."""
    claude = which("claude")
    if not claude:
        raise ServiceError(
            "unavailable",
            "Claude Code was not found on this computer (no `claude` program on PATH). Install Claude Code, "
            "or copy the configuration below into your MCP client.",
        )
    code, _ = run([claude, "mcp", "get", SERVER_NAME], CLAUDE_TIMEOUT_S)
    if code == 0:
        return {"registered": True, "already": True, "message": "Claude Code already has copperlint."}
    code, out = run(
        [claude, "mcp", "add", "--scope", "user", SERVER_NAME, "--", *stdio_command()], CLAUDE_TIMEOUT_S
    )
    if code != 0:
        raise ServiceError("unavailable", f"Claude Code refused: {out or f'exit code {code}'}")
    return {
        "registered": True,
        "already": False,
        "message": "Added copperlint to Claude Code. Restart Claude Code (or open a new session) to use it.",
    }


def install_skills(force: bool) -> dict[str, Any]:
    """Copy the copperlint skills into Claude Code's skills folder; existing ones only with ``force``."""
    from copperlint.tools.skills_cli import available, default_dest, install

    dest = default_dest()
    try:
        done = install(dest, available(), force=force)
    except FileNotFoundError as exc:
        raise ServiceError("unavailable", str(exc)) from exc
    except OSError as exc:
        raise ServiceError("internal", f"cannot write {dest}: {exc}") from exc
    return {"dir": str(dest), "skills": [{"name": n, "result": what} for n, what, _ in done]}
