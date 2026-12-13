"""The KiCad side: ``copperlint install-plugin`` and ``copperlint plugin-action``.

KiCad runs the small scripts of ``plugin/`` with ``KICAD_API_SOCKET`` and ``KICAD_API_TOKEN`` in the
environment; each script starts ``copperlint plugin-action <action>`` with that environment. The action talks
to the daemon (starting it if needed) over the same API the window uses.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from copperlint.daemon import client
from copperlint.daemon.runtime import DaemonInfo, Paths, ensure_daemon, self_command

# KiCad skips a plugin whose identifier is not reverse-DNS (it searches for [\w\d]{2,}\.[\w\d]+\.[\w\d]+):
# no environment, no button, no message. Same as the PCM package identifier.
IDENTIFIER = "dev.isaack.copperlint"
OLD_IDENTIFIERS = ("copperlint", "io.github.isaac-kwon.copperlint")  # earlier versions; still ours
FOLDER = "copperlint"  # the folder install-plugin writes in KiCad's plugins folder
ACTIONS = ("start", "lint", "show", "clear")
KICAD_VERSION = "10.0"
LAUNCHER_SCHEMA = "copperlint/plugin-launcher@0"
EXIT_OK = 0
EXIT_ERROR = 2

Notify = Callable[[str], None]
Step = Callable[[str, str], None]
WindowHeard = Callable[[Mapping[str, Any]], None]


def _no_step(key: str, text: str) -> None:
    pass


def _no_window(answer: Mapping[str, Any]) -> None:
    pass


# ---- where the plugin lives -----------------------------------------------------------------------------


def plugin_source() -> Path:
    """The folder with plugin.json: shipped inside the wheel, or ``plugin/`` of a source checkout."""
    here = Path(__file__).resolve()
    for cand in (here.parents[1] / "plugin_files", here.parents[3] / "plugin"):
        if (cand / "plugin.json").is_file():
            return cand
    raise FileNotFoundError("the copperlint KiCad plugin files were not found")


def _documents_dir(env: Mapping[str, str]) -> Path:
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            # CSIDL_PERSONAL (5) follows a redirected Documents folder
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
                return Path(buf.value)
        except Exception:
            pass
    return Path(env.get("USERPROFILE") or env.get("HOME") or str(Path.home())) / "Documents"


def kicad_plugins_dir(
    version: str = KICAD_VERSION, env: Mapping[str, str] | None = None, system: str | None = None
) -> Path:
    """KiCad's per-user IPC plugin folder. ``COPPERLINT_KICAD_PLUGINS`` overrides it (tests, portable)."""
    env = os.environ if env is None else env
    if env.get("COPPERLINT_KICAD_PLUGINS"):
        return Path(env["COPPERLINT_KICAD_PLUGINS"])
    system = system or sys.platform
    if system.startswith("linux"):
        base = Path(
            env.get("XDG_DATA_HOME") or Path(env.get("HOME") or str(Path.home())) / ".local" / "share"
        )
        return base / "kicad" / version / "plugins"
    if system == "darwin":
        return Path(env.get("HOME") or str(Path.home())) / "Documents" / "KiCad" / version / "plugins"
    return _documents_dir(env) / "KiCad" / version / "plugins"


# ---- install --------------------------------------------------------------------------------------------


def install_plugin(
    dest_root: Path | None = None,
    command: list[str] | None = None,
    version: str = KICAD_VERSION,
    out: Callable[[str], None] = print,
) -> int:
    """Copy the plugin into KiCad's plugin folder and write ``launcher.json``. Only ever touches the folder
    named ``copperlint`` (and only if it is ours)."""
    try:
        src = plugin_source()
    except FileNotFoundError as exc:
        out(f"error: {exc}")
        return EXIT_ERROR
    root = dest_root or kicad_plugins_dir(version)
    target = root / FOLDER
    if target.exists():
        try:
            mine = json.loads((target / "plugin.json").read_text(encoding="utf-8")).get("identifier") in (
                IDENTIFIER,
                *OLD_IDENTIFIERS,
            )
        except (OSError, ValueError, AttributeError):
            mine = False
        if not mine:
            out(f"error: {target} exists and is not the copperlint plugin; not touching it")
            return EXIT_ERROR
    target.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.iterdir()):
        if f.is_file() and f.suffix in (".json", ".py", ".png") and f.name != "launcher.json":
            shutil.copyfile(f, target / f.name)
    cmd = command or self_command()
    (target / "launcher.json").write_text(
        json.dumps({"schema": LAUNCHER_SCHEMA, "command": cmd}, indent=2) + "\n", encoding="utf-8"
    )
    out(f"installed the copperlint plugin to {target}")
    out(
        "Restart KiCad (or reopen the PCB editor) to see the copperlint toolbar button. The KiCad API must be"
    )
    out("enabled: Preferences, Plugins, Enable KiCad API.")
    return EXIT_OK


# ---- actions --------------------------------------------------------------------------------------------


def _warning_box(text: str) -> None:
    _message_box(text, warning=True)


def overlay_warning(info: Mapping[str, Any]) -> str | None:
    """The save warning for a session whose markers are on the board, or None."""
    ov: Any = info.get("overlays")
    if not isinstance(ov, dict):
        return None
    n = int(ov.get("count") or 0)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    if n <= 0:
        return None
    layer = ov.get("layer") or "an overlay layer"  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return (
        f"copperlint has {n} marker shape(s) drawn on {layer}. They are ordinary board items and are SAVED "
        "WITH THE BOARD. Run 'copperlint: clear overlays' (or Clear overlays in the copperlint window) "
        "before you save."
    )


def _message_box(text: str, warning: bool = False) -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, text, "copperlint", 0x30 if warning else 0x10)  # type: ignore[attr-defined]  # pyright: ignore[reportAttributeAccessIssue]
            return
        except Exception:
            pass
    print(text, file=sys.stderr)


def run_action(
    action: str,
    env: Mapping[str, str] | None = None,
    paths: Paths | None = None,
    *,
    notify: Notify = _message_box,
    warn: Notify = _warning_box,
    ensure: Callable[[Paths], DaemonInfo] | None = None,
    step: Step = _no_step,
    window: WindowHeard = _no_window,
) -> int:
    """One toolbar action. Returns the exit code; problems are shown with ``notify``. ``step`` hears each
    stage (key, sentence) before it starts, for the plugin's progress window; ``window`` hears the daemon's
    answer when it opened the copperlint window (the daemon opens the browser itself; the answer holds no
    link)."""
    env = os.environ if env is None else env
    if action not in ACTIONS:
        notify(f"unknown copperlint action {action!r}")
        return EXIT_ERROR
    sock = env.get("KICAD_API_SOCKET")
    if action != "show" and not sock:
        notify("copperlint must be started from KiCad (KICAD_API_SOCKET is not set).")
        return EXIT_ERROR
    step("daemon", "Starting the copperlint background program")
    try:
        where = paths or Paths.from_env()
        info = ensure(where) if ensure else ensure_daemon(where, hosted_by="plugin")
    except RuntimeError as exc:
        notify(f"copperlint daemon did not start: {exc}")
        return EXIT_ERROR
    try:
        sid: str | None = None
        if sock:
            step("session", "Connecting to KiCad and reading the board")
            body: dict[str, Any] = {"mode": "live", "kicad_socket": sock}
            if env.get("KICAD_API_TOKEN"):
                body["kicad_token"] = env["KICAD_API_TOKEN"]
            opened = client.call(info, "POST", "/api/v1/sessions", body)
            sid = opened["session"]
        if action in ("start", "show"):
            step("window", "Opening the copperlint window")
            window(client.call(info, "POST", "/api/v1/window", {"session": sid} if sid else {}))
            text = overlay_warning(opened) if sock else None
            if text:
                warn(text)
        elif action == "lint":
            step("lint", "Linting the board")
            client.call(info, "POST", f"/api/v1/sessions/{sid}/lint", {})
        elif action == "clear":
            step("clear", "Removing the marker shapes")
            client.call(info, "POST", f"/api/v1/sessions/{sid}/overlays/clear", {})
    except client.DaemonHttpError as exc:
        notify(f"copperlint: {exc}")
        return EXIT_ERROR
    except OSError as exc:
        notify(f"copperlint could not reach its daemon: {exc}")
        return EXIT_ERROR
    return EXIT_OK


# ---- progress mode --------------------------------------------------------------------------------------


def _emit(doc: Mapping[str, Any]) -> None:
    """One JSON line on stdout for the plugin's progress window (``plugin/progress.py``)."""
    out = sys.stdout if sys.stdout is not None else sys.__stdout__
    if out is None:
        return
    out.write(json.dumps(doc, ensure_ascii=False, sort_keys=True) + "\n")
    out.flush()


def run_action_with_progress(action: str, env: Mapping[str, str] | None = None) -> int:
    """``plugin-action --progress``: like :func:`run_action`, but stages, errors and whether the daemon opened
    the window are JSON lines on stdout for the progress window. The save warning stays a box."""
    code = run_action(
        action,
        env,
        notify=lambda text: _emit({"error": text}),
        step=lambda key, text: _emit({"step": key, "text": text}),
        window=lambda answer: _emit({"window": "opened" if answer.get("opened") else "console"}),
    )
    if code == EXIT_OK:
        _emit({"done": True})
    return code
