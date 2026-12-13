"""What the daemon and the desktop app share through files: the app's registration (``desktop.json``, written
by the app), the person's choice of which program runs the daemon (``daemon-host.json``), the rule that says
when the running daemon does not match that choice, and how the app is started.

The plugin and the app read the same two files with their own code, so their shape is a fixed contract:
unknown keys are ignored; a wrong schema, a wrong type or bad JSON means the file is absent.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from copperlint.daemon.runtime import Paths

DESKTOP_SCHEMA: Final = "copperlint/desktop@0"
HOST_SCHEMA: Final = "copperlint/daemon-host@0"
DESKTOP_FILE: Final = "desktop.json"
HOST_FILE: Final = "daemon-host.json"
APP_EXE: Final = "copperlint-desktop.exe"
SIDECAR_EXE: Final = "copperlint.exe"
HOST_CHOICES: Final = ("plugin", "app")
"""What a person can choose."""
NO_FILE: Final = "no desktop.json"
INVALID_FILE: Final = "invalid desktop.json"


@dataclass(frozen=True)
class DesktopApp:
    exe: str
    sidecar: str
    version: str


def supported() -> bool:
    """The desktop app exists for Windows only; elsewhere ``desktop.json`` is ignored."""
    return os.name == "nt"


def _read(path: Path, schema: str) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != schema:  # pyright: ignore[reportUnknownMemberType]
        return None
    return doc  # pyright: ignore[reportUnknownVariableType]


def _program(value: Any, name: str) -> str | None:
    if not isinstance(value, str) or "\x00" in value:
        return None
    if value.replace("/", "\\").startswith("\\\\"):  # no program from a network (UNC) or device path
        return None
    path = Path(value)
    if not path.is_absolute() or path.name.lower() != name or not path.is_file():
        return None
    return value


def desktop_state(paths: Paths) -> tuple[DesktopApp | None, str | None]:
    """The registered desktop app, or why there is none. Read on every use: an uninstall is seen at once."""
    path = paths.data_dir / DESKTOP_FILE
    if not supported() or not path.is_file():
        return None, NO_FILE
    doc = _read(path, DESKTOP_SCHEMA)
    if doc is None:
        return None, INVALID_FILE
    exe = _program(doc.get("exe"), APP_EXE)
    sidecar = _program(doc.get("sidecar"), SIDECAR_EXE)
    version = doc.get("version")
    if exe is None or sidecar is None or not isinstance(version, str) or not version:
        return None, INVALID_FILE
    return DesktopApp(exe, sidecar, version), None


def read_desktop(paths: Paths) -> DesktopApp | None:
    return desktop_state(paths)[0]


def read_host_setting(paths: Paths) -> str | None:
    """``plugin``, ``app``, or None when nobody has chosen."""
    doc = _read(paths.data_dir / HOST_FILE, HOST_SCHEMA)
    host = doc.get("host") if doc else None
    return host if isinstance(host, str) and host in HOST_CHOICES else None


def write_host_setting(paths: Paths, host: str, chosen_by: str) -> None:
    doc = {
        "chosen_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "chosen_by": chosen_by,
        "host": host,
        "schema": HOST_SCHEMA,
    }
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    target = paths.data_dir / HOST_FILE
    tmp = target.with_name(f"{HOST_FILE}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, target)


def mismatch(setting: str | None, d_host: str | None, d_version: str, app_version: str | None) -> str | None:
    """``host`` or ``version`` when the running daemon (``d_host`` None: none runs) does not fit the chosen
    host, else None. ``app_version`` None (app not registered) compares no version."""
    if d_host is None:
        return None
    if setting == "app":
        if d_host != "app":
            return "host"
        if app_version is not None and d_version != app_version:
            return "version"
    if setting == "plugin" and d_host == "app":
        return "host"
    return None


def view(paths: Paths, host: str, version: str) -> dict[str, Any]:
    """The ``daemon`` block of the window's Settings."""
    app = read_desktop(paths)
    setting = read_host_setting(paths)
    app_version = app.version if app else None
    return {
        "host": host,
        "setting_host": setting,
        "app_installed": app is not None,
        "app_version": app_version,
        "mismatch": mismatch(setting, host, version, app_version),
    }


def _app_env(env: Mapping[str, str]) -> dict[str, str]:
    """The app gets no KiCad API credentials and none of the daemon's own markers."""
    return {
        k: v
        for k, v in env.items()
        if not k.upper().startswith("KICAD_API_") and k.upper() != "COPPERLINT_DETACHED"
    }


def start_app(exe: str, args: list[str]) -> None:
    """Start the desktop app, detached and without a shell. Raises ``OSError`` when it cannot be started."""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(  # noqa: S603
        [exe, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
        env=_app_env(os.environ),
    )
    threading.Thread(target=proc.wait, name="copperlint-app-reap", daemon=True).start()
