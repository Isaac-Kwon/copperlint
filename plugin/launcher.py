"""Shared part of the copperlint KiCad actions. Standard library only.

KiCad runs an action script with KICAD_API_SOCKET and KICAD_API_TOKEN in its environment. ``start`` and
``show``, and every action while copperlint is not installed yet, start progress.py: it opens a progress
window in the browser at once, installs copperlint on first use and then becomes the copperlint window.
``lint`` and ``clear`` start `copperlint plugin-action <action>`. Both run detached and inherit that
environment (never argv), and this returns at once. hosts.py says when the desktop app's program or the status
window (status_window.py, also the ``status`` action) is started instead.
The command comes from launcher.json next to this file: `copperlint install-plugin` writes an absolute
interpreter; the Plugin and Content Manager package ships "{python}", this script's own interpreter
(KiCad's plugin venv), and names in "requirements" the file progress.py installs into that venv.
"""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARKER = "copperlint-plugin-install.json"  # in the venv, written by progress.py after a good install


def message(text):
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "copperlint", 0x10)
            return
        except Exception:  # any failure falls back to stderr
            pass
    print(text, file=sys.stderr)


def load(here=HERE):
    doc = json.loads((here / "launcher.json").read_text(encoding="utf-8"))
    if not isinstance(doc.get("command"), list):
        raise ValueError("launcher.json has no command")
    return doc


def requirements_hash(here, doc):
    return hashlib.sha256((here / doc["requirements"]).read_bytes()).hexdigest()


def installed(here, doc, prefix=None):
    """False while the packaged requirements are not (or not fully) installed in this environment."""
    if "{python}" not in doc["command"]:
        return True  # install-plugin: copperlint is already installed for that interpreter
    if importlib.util.find_spec("copperlint") is None:
        return False
    if not doc.get("requirements"):
        return True
    try:
        marker = Path(prefix or sys.prefix) / MARKER
        return json.loads(marker.read_text(encoding="utf-8")).get("requirements_sha256") == requirements_hash(
            here, doc
        )
    except (OSError, ValueError, AttributeError):
        return False


def command_of(doc):
    return [sys.executable if part == "{python}" else part for part in doc["command"]]


def sibling(name):
    """Another file of this plugin, loaded by path."""
    spec = importlib.util.spec_from_file_location(f"copperlint_plugin_{name}", HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(action, here=HERE, popen=subprocess.Popen):
    try:
        doc = load(here)
    except (OSError, ValueError):
        message("copperlint is not set up for this plugin. Run: copperlint install-plugin")
        return 2
    args = sibling("hosts").route(action)
    if args is None and (action in ("start", "show") or not installed(here, doc)):
        args = [sys.executable, str(here / "progress.py"), action]
    elif args is None:
        args = [*command_of(doc), "plugin-action", action]
    flags = 0
    if os.name == "nt":
        # hidden console, not DETACHED_PROCESS: processes the daemon spawns inherit it instead of opening one
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        popen(
            args,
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
