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
from collections.abc import Callable
from pathlib import Path
from typing import Any

from copperlint.daemon import client
from copperlint.daemon.mcp_processes import cmd_mcp_connections, parse_pids
from copperlint.daemon.runtime import (
    DAEMON_HOSTS,
    ConfigError,
    DaemonInfo,
    InstanceLock,
    Paths,
    ensure_daemon,
    healthy_info,
    is_frozen,
    load_config,
    read_info,
    remove_info_if_ours,
    self_command,
    spawn_daemon,
    wait_for_daemon,
)
from copperlint.mcp.schemas import PROFILE_NAMES

EXIT_OK = 0
EXIT_ERROR = 2
EXIT_LOCKED = 3
STOP_TIMEOUT_S = 15.0
CONSOLE_FLAG = "--launch-url-on-console"
DETACHED_ENV = "COPPERLINT_DETACHED"
"""Set by ``spawn_daemon`` for the daemon it starts in the background (no console of its own)."""
NO_URL_HELP = (
    "copperlint no longer prints launch links: the daemon opens the copperlint window in your browser "
    "itself. For another browser, press Logins in an open copperlint window and make a Link for another "
    "browser there; or run 'copperlint serve --launch-url-on-console' in a terminal, which prints each link "
    "on that terminal."
)


def add_parsers(sub: Any) -> None:
    s = sub.add_parser("serve", help="run the copperlint daemon (one per user)")
    s.add_argument("--port", type=int, default=None, help="fixed port (default: any free port)")
    s.add_argument("--detach", action="store_true", help="start in the background and return")
    s.add_argument(
        "--idle-exit", type=float, default=None, metavar="MIN", help="exit after MIN idle minutes (0: never)"
    )
    s.add_argument(
        CONSOLE_FLAG,
        dest="launch_url_on_console",
        action="store_true",
        help="foreground only: print each window's one-time link on this console, open no browser",
    )
    s.add_argument(
        "--hosted-by",
        choices=DAEMON_HOSTS,
        default=None,
        help="who runs this daemon (default: app for the desktop app's program, else cli)",
    )
    st = sub.add_parser("stop", help="stop the running daemon")
    st.add_argument("--if-idle", action="store_true", help="do not stop a daemon that is working on a board")
    st.add_argument(
        "--if-host", choices=DAEMON_HOSTS, default=None, help="stop only a daemon that is run by this host"
    )
    sub.add_parser("status", help="show the running daemon (never prints the token)")
    a = sub.add_parser("app", help="open the copperlint window in the browser")
    a.add_argument("file", nargs="?", type=Path, help=".kicad_pcb to open offline, or a report .json")
    a.add_argument("--intent", type=Path, default=None, help="design intent YAML for a board opened offline")
    a.add_argument("--fab", default=None, help="fab profile name or path for a board opened offline")
    # removed: a printed launch link is a person's login in whatever runs the command (often a coding agent)
    a.add_argument("--print-url", action="store_true", help=argparse.SUPPRESS)
    a.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    ms = sub.add_parser("mcp-stdio", help="MCP over stdio for coding agents (proxies to the daemon)")
    ms.add_argument("--no-start", action="store_true", help="fail instead of starting the daemon")
    ms.add_argument(
        "--profile",
        choices=PROFILE_NAMES,
        default=None,
        help="list only one stage's tools (while the setting mcp.stage_profiles is on); default all",
    )
    mc = sub.add_parser(
        "mcp-connections", help="list or close this program's MCP connections (used by the installer)"
    )
    mc.add_argument(
        "--close",
        type=parse_pids,
        default=None,
        metavar="PIDS",
        help="end those with these process ids (comma separated); the AI tool then has to reconnect",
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
        return cmd_serve(
            ns.port,
            ns.detach,
            ns.idle_exit,
            getattr(ns, "launch_url_on_console", False),
            getattr(ns, "hosted_by", None),
        )
    if ns.command == "stop":
        return cmd_stop(getattr(ns, "if_idle", False), getattr(ns, "if_host", None))
    if ns.command == "status":
        return cmd_status()
    if ns.command == "app":
        if ns.print_url or ns.no_browser:
            print(
                f"error: {'--print-url' if ns.print_url else '--no-browser'} was removed. {NO_URL_HELP}",
                file=sys.stderr,
            )
            return EXIT_ERROR
        return open_ui(ns.file, intent=ns.intent, fab=ns.fab)
    if ns.command == "mcp-stdio":
        from copperlint.mcp.stdio import main as stdio_main

        return stdio_main(start=not ns.no_start, profile=ns.profile)
    if ns.command == "mcp-connections":
        return cmd_mcp_connections(ns.close)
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


def cmd_serve(
    port: int | None,
    detach: bool,
    idle_exit: float | None,
    launch_url_on_console: bool = False,
    hosted_by: str | None = None,
) -> int:
    from copperlint.daemon.server import DaemonServer
    from copperlint.daemon.service import Daemon

    if launch_url_on_console and (detach or os.environ.get(DETACHED_ENV)):
        # the links must reach the person at a console they watch; a daemon in the background has none (its
        # output goes to the log file, which must never hold a launch code)
        print(f"error: {CONSOLE_FLAG} needs a daemon in the foreground: run copperlint serve {CONSOLE_FLAG} "
              "in a terminal and keep it open", file=sys.stderr)  # fmt: skip
        return EXIT_ERROR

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
            try:
                spawn_daemon(paths, args, hosted_by=hosted_by)
            except (RuntimeError, OSError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return EXIT_ERROR
            existing = wait_for_daemon(paths, 30.0)  # the bundled program can be slow to start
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

    info = DaemonInfo.new(0, host=hosted_by or ("app" if is_frozen() else "cli"))
    server: DaemonServer | None = None
    try:
        import shutil

        shutil.rmtree(paths.tmp_dir, ignore_errors=True)
        daemon = Daemon(
            paths, config, instance_id=info.instance_id, host=info.host, started_at=info.started_at
        )
        server = DaemonServer(
            daemon, info.token, port=config.port, launch_url_on_console=launch_url_on_console
        )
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
        if launch_url_on_console:
            print(
                "copperlint: window links will be printed here (--launch-url-on-console); keep this terminal "
                "to yourself",
                file=sys.stderr,
                flush=True,
            )
        server.run()
    except OSError as exc:
        print(f"error: cannot start the daemon: {exc}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        remove_info_if_ours(paths, info.instance_id)
        lock.release()
    if os.environ.get("COPPERLINT_DETACHED"):
        _exit_now(EXIT_OK)
    return EXIT_OK


def _exit_now(code: int) -> None:
    """End a detached daemon without interpreter teardown, after everything is saved and closed.

    Request threads of open windows are still alive then; one that writes to stderr during teardown aborts
    the process, which Windows keeps (with its program files locked) while it collects an error report.
    Worker processes of a variants set end first, so none outlives the daemon."""
    # not imported here: only a daemon that made a set has the module
    mod = sys.modules.get("copperlint.daemon.variants")
    if mod is not None:
        try:
            mod.terminate_workers()
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError, AttributeError):
            pass
    os._exit(code)


def _exit_waiter(pid: int) -> Callable[[float], bool]:
    """``wait(seconds)`` is True once the process has exited. Call it while the process still runs.

    Only Windows needs this: a program file cannot be replaced or removed while its process lives,
    and the daemon releases its lock before the process is gone."""
    if sys.platform == "win32" and pid != os.getpid():
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if handle:

            def wait(seconds: float) -> bool:
                done = kernel32.WaitForSingleObject(handle, int(max(seconds, 0.0) * 1000)) == 0
                kernel32.CloseHandle(handle)
                return done

            return wait
    return lambda seconds: True


def cmd_stop(if_idle: bool = False, if_host: str | None = None) -> int:
    paths = Paths.from_env()
    info = read_info(paths)
    if info is None or client.health(info) is None:
        print("no daemon is running")
        return EXIT_OK
    if if_host is not None and info.host != if_host:
        print(f"not stopped: the running daemon is hosted by {info.host}")
        return EXIT_OK
    if if_idle and info.host == "unknown":  # it would ignore the condition and stop while busy
        print(
            "error: not stopped: this older copperlint cannot tell whether it is busy; "
            "run copperlint stop to stop it anyway",
            file=sys.stderr,
        )
        return EXIT_ERROR
    exited = _exit_waiter(info.pid)
    try:
        client.call(info, "POST", "/api/v1/shutdown", {"if_idle": True} if if_idle else {})
    except (OSError, client.DaemonHttpError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    deadline = time.monotonic() + STOP_TIMEOUT_S
    while time.monotonic() < deadline:
        lock = InstanceLock(paths.lock_path)
        if not paths.info_path.exists() and lock.acquire():
            lock.release()
            if not exited(deadline - time.monotonic()):
                break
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
    launch = "?"
    try:
        sessions = client.call(info, "GET", "/api/v1/sessions").get("sessions", [])
        launch = str(client.call(info, "GET", "/api/v1/health").get("launch", "?"))
    except (OSError, client.DaemonHttpError):
        pass
    print(f"copperlint daemon {info.version}")
    print(f"url:        {info.url}")
    print(f"pid:        {info.pid}")
    print(f"instance:   {info.instance_id}")
    print(f"started:    {info.started_at}")
    windows = {
        "browser": "the daemon opens them in your browser",
        "console": f"links printed on the daemon's console ({CONSOLE_FLAG})",
    }
    print(f"windows:    {windows.get(launch, launch)}")
    print(f"sessions:   {len(sessions)}")
    for s in sessions:
        board = s.get("board", {})
        print(f"  {s.get('session')}  {s.get('mode')}  {board.get('name')}  {s.get('connection')}")
    return EXIT_OK


def open_ui(file: Path | None, *, intent: Path | None = None, fab: str | None = None) -> int:
    """Make sure a daemon runs, open ``file`` in it (if given), and ask the daemon to open the window. The
    daemon opens the browser itself: this command never sees or prints the one-time link."""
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
        out = client.call(info, "POST", "/api/v1/window", {"session": session} if session else {})
    except (RuntimeError, OSError, client.DaemonHttpError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    where = f" ({session})" if session else ""
    if out.get("opened"):
        target = "the desktop app" if out.get("in") == "app" else "your browser"
        print(f"copperlint: the daemon opened the copperlint window{where} in {target}", flush=True)
    else:
        print(f"copperlint: the link for the copperlint window{where} is on the daemon's console", flush=True)
    return EXIT_OK


def mcp_stdio_command(
    which: Callable[[str], str | None] = shutil.which, profile: str | None = None
) -> list[str]:
    """The command an MCP client runs: ``copperlint mcp-stdio`` when ``copperlint`` is on ``PATH``, else
    the interpreter form that also works from a ``uv`` checkout, where the script is not on ``PATH``.
    ``profile`` adds ``--profile NAME`` (one stage's tool set)."""
    tail = ["--profile", profile] if profile else []
    if is_frozen():
        return [*self_command(), "mcp-stdio", *tail]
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
