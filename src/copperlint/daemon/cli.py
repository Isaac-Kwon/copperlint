"""Command-line side of the daemon: serve, stop, status, app, mcp-config."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import sys
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from copperlint.daemon import client
from copperlint.daemon.runtime import (
    ConfigError,
    DaemonInfo,
    InstanceLock,
    Paths,
    ensure_daemon,
    healthy_info,
    load_config,
    read_info,
    remove_info_if_ours,
    spawn_daemon,
    wait_for_daemon,
)
from copperlint.mcp.schemas import PROFILE_NAMES

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_LOCKED = 3
STOP_TIMEOUT_S = 15.0


def add_parsers(sub: Any) -> None:
    s = sub.add_parser("serve", help="run the copperlint daemon (one per user)")
    s.add_argument("--port", type=int, default=None, help="fixed port (default: any free port)")
    s.add_argument("--detach", action="store_true", help="start in the background and return")
    s.add_argument(
        "--idle-exit", type=float, default=None, metavar="MIN", help="exit after MIN idle minutes (0: never)"
    )
    sub.add_parser("stop", help="stop the running daemon")
    sub.add_parser("status", help="show the running daemon (never prints the token)")
    a = sub.add_parser("app", help="open the copperlint window in the browser")
    a.add_argument("file", nargs="?", type=Path, help=".kicad_pcb to open offline, or a report .json")
    a.add_argument("--intent", type=Path, default=None, help="design intent YAML for a board opened offline")
    a.add_argument("--fab", default=None, help="fab profile name or path for a board opened offline")
    a.add_argument("--print-url", action="store_true", help="print a fresh one-time launch URL, do not open")
    a.add_argument("--no-browser", action="store_true", help="same as --print-url")
    ms = sub.add_parser("mcp-stdio", help="MCP over stdio for coding agents (proxies to the daemon)")
    ms.add_argument("--no-start", action="store_true", help="fail instead of starting the daemon")
    ms.add_argument(
        "--profile",
        choices=PROFILE_NAMES,
        default=None,
        help="list only one stage's tools (while the setting mcp.stage_profiles is on); default all",
    )
    pa = sub.add_parser("plugin-action", help="run one KiCad toolbar action (called by the plugin scripts)")
    pa.add_argument("action", choices=("start", "lint", "show", "clear"))
    pa.add_argument(
        "--progress",
        action="store_true",
        help="report each stage as a JSON line (the plugin's progress window)",
    )
    ip = sub.add_parser("install-plugin", help="install the copperlint plugin into KiCad's plugin folder")
    ip.add_argument(
        "--dest", type=Path, default=None, help="plugins folder (default: KiCad's per-user folder)"
    )
    ip.add_argument("--kicad-version", default="10.0", help="KiCad version folder (default: 10.0)")
    ip.add_argument("--print-dir", action="store_true", help="print the plugins folder and exit")
    m = sub.add_parser("mcp-config", help="print the MCP client configuration")
    m.add_argument(
        "--http", action="store_true", help="direct HTTP config with the current token (changes on restart)"
    )
    m.add_argument(
        "--profile",
        choices=PROFILE_NAMES,
        default=None,
        help="configure one stage's tool set (see mcp-stdio)",
    )


def run(ns: argparse.Namespace) -> int:
    if ns.command == "serve":
        return cmd_serve(ns.port, ns.detach, ns.idle_exit)
    if ns.command == "stop":
        return cmd_stop()
    if ns.command == "status":
        return cmd_status()
    if ns.command == "app":
        return open_ui(
            ns.file,
            open_browser=not (ns.print_url or ns.no_browser),
            print_only=ns.print_url or ns.no_browser,
            intent=ns.intent,
            fab=ns.fab,
        )
    if ns.command == "mcp-stdio":
        from copperlint.mcp.stdio import main as stdio_main

        return stdio_main(start=not ns.no_start, profile=ns.profile)
    if ns.command == "mcp-config":
        return cmd_mcp_config(ns.http, profile=ns.profile)
    if ns.command == "plugin-action":
        from copperlint.daemon.plugin import run_action, run_action_with_progress

        return run_action_with_progress(ns.action) if ns.progress else run_action(ns.action)
    if ns.command == "install-plugin":
        from copperlint.daemon.plugin import install_plugin, kicad_plugins_dir

        if ns.print_dir:
            print(ns.dest or kicad_plugins_dir(ns.kicad_version))
            return EXIT_OK
        return install_plugin(ns.dest, version=ns.kicad_version)
    return EXIT_ERROR


def _print(doc: dict[str, Any]) -> None:
    print(json.dumps(doc, sort_keys=True), flush=True)


def cmd_serve(port: int | None, detach: bool, idle_exit: float | None) -> int:
    from copperlint.daemon.server import DaemonServer
    from copperlint.daemon.service import Daemon

    paths = Paths.from_env()
    try:
        config = load_config(paths.config_path)
        from copperlint.daemon.settings import apply_saved

        apply_saved(paths, config)  # the window's Settings choices win over config.toml
        if port is not None:
            config.port = port
        if idle_exit is not None:
            config.idle_exit_minutes = idle_exit
        config.validate()
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    for w in config.warnings:
        print(f"warning: {w}", file=sys.stderr)
    paths.ensure_run_dir()

    if detach:
        existing = healthy_info(paths)
        if existing is None:
            args: list[str] = []
            if port is not None:
                args += ["--port", str(port)]
            if idle_exit is not None:
                args += ["--idle-exit", str(idle_exit)]
            spawn_daemon(paths, args)
            existing = wait_for_daemon(paths, 10.0)
        if existing is None:
            print(f"error: the daemon did not start; see {paths.log_path}", file=sys.stderr)
            return EXIT_LOCKED
        _print(existing.public())
        return EXIT_OK

    lock = InstanceLock(paths.lock_path)
    if not lock.acquire():
        other = wait_for_daemon(paths, 5.0)
        if other is None:
            print("error: another process holds the daemon lock but does not answer", file=sys.stderr)
            return EXIT_LOCKED
        _print(other.public())
        return EXIT_OK

    info = DaemonInfo.new(0)
    server: DaemonServer | None = None
    try:
        import shutil

        shutil.rmtree(paths.tmp_dir, ignore_errors=True)
        daemon = Daemon(paths, config, instance_id=info.instance_id)
        server = DaemonServer(daemon, info.token, port=config.port)
        info.port = server.port
        info.url = f"http://127.0.0.1:{server.port}"
        from copperlint.daemon.runtime import write_info

        write_info(paths, info)

        def on_signal(signum: int, frame: Any) -> None:
            daemon.request_shutdown()

        signal.signal(signal.SIGINT, on_signal)
        signal.signal(signal.SIGTERM, on_signal)
        sigbreak = getattr(signal, "SIGBREAK", None)  # Windows only
        if sigbreak is not None:
            signal.signal(sigbreak, on_signal)
        _print(info.public())
        server.run()
    except OSError as exc:
        print(f"error: cannot start the daemon: {exc}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        remove_info_if_ours(paths, info.instance_id)
        lock.release()
    return EXIT_OK


def cmd_stop() -> int:
    paths = Paths.from_env()
    info = read_info(paths)
    if info is None or client.health(info) is None:
        print("no daemon is running")
        return EXIT_OK
    try:
        client.call(info, "POST", "/api/v1/shutdown", {})
    except (OSError, client.DaemonHttpError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    deadline = time.monotonic() + STOP_TIMEOUT_S
    while time.monotonic() < deadline:
        lock = InstanceLock(paths.lock_path)
        if not paths.info_path.exists() and lock.acquire():
            lock.release()
            print("stopped")
            return EXIT_OK
        time.sleep(0.1)
    print("error: the daemon did not stop in time", file=sys.stderr)
    return EXIT_LOCKED


def cmd_status() -> int:
    paths = Paths.from_env()
    info = healthy_info(paths)
    if info is None:
        print("no daemon is running")
        return 1
    sessions: list[dict[str, Any]] = []
    try:
        sessions = client.call(info, "GET", "/api/v1/sessions").get("sessions", [])
    except (OSError, client.DaemonHttpError):
        pass
    print(f"copperlint daemon {info.version}")
    print(f"url:        {info.url}")
    print(f"pid:        {info.pid}")
    print(f"instance:   {info.instance_id}")
    print(f"started:    {info.started_at}")
    print(f"sessions:   {len(sessions)}")
    for s in sessions:
        board = s.get("board", {})
        print(f"  {s.get('session')}  {s.get('mode')}  {board.get('name')}  {s.get('connection')}")
    return EXIT_OK


def open_ui(
    file: Path | None,
    *,
    open_browser: bool,
    print_only: bool = False,
    intent: Path | None = None,
    fab: str | None = None,
) -> int:
    """Make sure a daemon runs, open ``file`` in it (if given), and open or print a one-time launch URL."""
    paths = Paths.from_env()
    session: str | None = None
    try:
        info = ensure_daemon(paths)
        if file is not None:
            real = file.resolve()
            suffix = real.suffix.lower()
            if suffix == ".kicad_pcb":
                body: dict[str, Any] = {"mode": "offline", "board_path": str(real)}
                if intent is not None:
                    body["intent_path"] = str(intent.resolve())
                if fab is not None:
                    body["fab"] = fab
            elif suffix == ".json":
                body = {"mode": "report", "report_path": str(real)}
            else:
                print("error: expected a .kicad_pcb board or a report .json", file=sys.stderr)
                return EXIT_ERROR
            session = client.call(info, "POST", "/api/v1/sessions", body)["session"]
        url = client.call(info, "POST", "/api/v1/launch-code", {"session": session})["url"]
    except (RuntimeError, OSError, client.DaemonHttpError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(url, flush=True)
    if open_browser:
        webbrowser.open(url)
    return EXIT_OK


def mcp_stdio_command(
    which: Callable[[str], str | None] = shutil.which, profile: str | None = None
) -> list[str]:
    """The command an MCP client runs: ``copperlint mcp-stdio`` when ``copperlint`` is on ``PATH``, else
    the interpreter form that also works from a ``uv`` checkout, where the script is not on ``PATH``.
    ``profile`` adds ``--profile NAME`` (one stage's tool set)."""
    tail = ["--profile", profile] if profile else []
    if which("copperlint"):
        return ["copperlint", "mcp-stdio", *tail]
    return [sys.executable, "-m", "copperlint", "mcp-stdio", *tail]


def _shell_word(word: str) -> str:
    if os.name == "nt":
        return f'"{word}"' if any(c in word for c in " \t&()^") else word
    return shlex.quote(word)


def cmd_mcp_config(
    http: bool, which: Callable[[str], str | None] = shutil.which, profile: str | None = None
) -> int:
    if not http:
        cmd = mcp_stdio_command(which, profile)
        print("Claude Code:\n  claude mcp add copperlint -- " + " ".join(_shell_word(w) for w in cmd) + "\n")
        print("Generic JSON:")
        print(json.dumps({"mcpServers": {"copperlint": {"command": cmd[0], "args": cmd[1:]}}}, indent=2))
        if profile:
            print(
                f"\nThe {profile} tool set applies only while the copperlint setting mcp.stage_profiles "
                "is connect or dynamic (Settings in the copperlint window); while it is off every tool is "
                "listed."
            )
        return EXIT_OK
    try:
        info = ensure_daemon(Paths.from_env())
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print("warning: the URL port and the token below change every time the daemon restarts.")
    print(f"url: {info.url}/mcp" + (f"?profile={profile}" if profile else ""))
    print(f"Authorization: Bearer {info.token}")
    return EXIT_OK
