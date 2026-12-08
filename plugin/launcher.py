"""Shared part of the copperlint KiCad actions. Standard library only.

KiCad runs an action script with KICAD_API_SOCKET and KICAD_API_TOKEN in its environment. This starts
`copperlint plugin-action <action>` detached, inheriting that environment (never argv), and returns at once.
The command comes from launcher.json next to this file: `copperlint install-plugin` writes an absolute
interpreter; the Plugin and Content Manager package ships "{python}", this script's own interpreter
(KiCad's plugin venv).
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def message(text):
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "copperlint", 0x10)
            return
        except Exception:  # any failure falls back to stderr
            pass
    print(text, file=sys.stderr)


def run(action, here=HERE, popen=subprocess.Popen):
    try:
        command = json.loads((here / "launcher.json").read_text(encoding="utf-8"))["command"]
    except (OSError, ValueError, KeyError):
        message("copperlint is not set up for this plugin. Run: copperlint install-plugin")
        return 2
    if "{python}" in command:
        if importlib.util.find_spec("copperlint") is None:
            message(
                "copperlint is not installed in KiCad's plugin environment yet, or its install failed. "
                "Wait a minute, or recreate the plugin environment in KiCad's preferences."
            )
            return 2
        command = [sys.executable if part == "{python}" else part for part in command]
    flags = 0
    if os.name == "nt":
        flags = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        )
    try:
        popen(
            [*command, "plugin-action", action],
            env=dict(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        message(f"copperlint could not start ({exc}). Run: copperlint install-plugin")
        return 2
    return 0
