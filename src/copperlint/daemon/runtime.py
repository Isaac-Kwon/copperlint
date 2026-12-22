"""Run and data folders, the instance lock, ``daemon.json``, config, and finding or starting a daemon."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from copperlint import __version__
from copperlint.daemon import client, desktop

DAEMON_SCHEMA = "copperlint/daemon@0"
ALLOWED_HOSTS = ("127.0.0.1", "localhost")
STAGE_PROFILE_MODES = ("off", "connect", "dynamic")
OPEN_IN_MODES = ("auto", "app", "browser")
LANGUAGE_CHOICES = ("auto", "en", "ko")
DAEMON_HOSTS = ("plugin", "app", "cli")
"""How a daemon was started: by the KiCad plugin, as the desktop app's own program, or any other way."""
PLUGIN_HOST_REFUSAL = (
    "copperlint is set to run its background program from the KiCad plugin. Start it from KiCad "
    "(copperlint: start session), or choose the desktop app in copperlint's Settings or the copperlint "
    "status window in KiCad."
)


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Paths:
    run_dir: Path
    data_dir: Path
    config_path: Path

    @property
    def lock_path(self) -> Path:
        return self.run_dir / "daemon.lock"

    @property
    def info_path(self) -> Path:
        return self.run_dir / "daemon.json"

    @property
    def log_path(self) -> Path:
        return self.run_dir / "daemon.log"

    @property
    def tmp_dir(self) -> Path:
        return self.run_dir / "tmp"

    @staticmethod
    def from_env(env: dict[str, str] | None = None) -> Paths:
        e = os.environ if env is None else env
        home = Path(e.get("USERPROFILE") or e.get("HOME") or str(Path.home()))
        if os.name == "nt":
            local = Path(e.get("LOCALAPPDATA") or home / "AppData" / "Local")
            roaming = Path(e.get("APPDATA") or home / "AppData" / "Roaming")
            run = (
                Path(e["COPPERLINT_RUN_DIR"]) if e.get("COPPERLINT_RUN_DIR") else local / "copperlint" / "run"
            )
            data = Path(e["COPPERLINT_DATA_DIR"]) if e.get("COPPERLINT_DATA_DIR") else local / "copperlint"
            conf = roaming / "copperlint" / "config.toml"
        else:
            if e.get("COPPERLINT_RUN_DIR"):
                run = Path(e["COPPERLINT_RUN_DIR"])
            elif e.get("XDG_RUNTIME_DIR"):
                run = Path(e["XDG_RUNTIME_DIR"]) / "copperlint"
            else:
                run = home / ".cache" / "copperlint" / "run"
            data = (
                Path(e["COPPERLINT_DATA_DIR"])
                if e.get("COPPERLINT_DATA_DIR")
                else Path(e.get("XDG_DATA_HOME") or home / ".local" / "share") / "copperlint"
            )
            conf = Path(e.get("XDG_CONFIG_HOME") or home / ".config") / "copperlint" / "config.toml"
        if e.get("COPPERLINT_CONFIG"):
            conf = Path(e["COPPERLINT_CONFIG"])
        return Paths(run, data, conf)

    def ensure_run_dir(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            os.chmod(self.run_dir, 0o700)


# ---- config -------------------------------------------------------------------------------------------


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 0
    idle_exit_minutes: float = 60.0
    sse_ping_s: float = 15.0
    poll_placements_min_s: float = 0.5
    poll_placements_max_s: float = 10.0
    poll_selection_s: float = 0.25
    poll_static_min_s: float = 30.0
    poll_copper: bool = True
    poll_copper_min_s: float = 2.0
    poll_copper_max_s: float = 30.0
    debounce_ms: int = 300
    mcp_calls_per_minute: int = 240
    mcp_max_steps_per_txn: int = 50
    mcp_max_steps_per_session: int = 1000
    mcp_busy_wait_s: float = 25.0
    mcp_txn_idle_commit_minutes: float = 10.0
    mcp_escalate_non_improving: int = 5
    mcp_escalate_rollbacks: int = 3
    mcp_structured_content: bool = True
    agents_limits_max_steps: int = 0
    """``[agents.limits]``: limits per agent and board session, on top of the MCP budgets; 0 is no limit."""
    agents_limits_max_wall_s: int = 0
    agents_limits_max_chars: int = 0
    agents_limits_stall_steps: int = 0
    mcp_stage_profiles: str = "off"
    """``[mcp] stage_profiles``: ``off`` (every client lists every tool), ``connect`` (a client may ask for a
    stage tool set at connection) or ``dynamic`` (a client that names none follows the board's flow stage)."""
    chat_confirm_send: bool = False
    """``[chat] confirm_send``: the window shows what would be sent and asks before the first send of a board
    session and before the first send to a new endpoint."""
    chat_stage_tools: bool = True
    """``[chat] stage_tools``: each chat role is offered only its stage's tools (within its permissions)."""
    chat_stage_models: dict[str, dict[str, Any]] = field(default_factory=lambda: {})
    """Window setting ``chat.stage_models`` (``settings.json`` only): flow stage -> the service and model a
    chat uses at that stage (``copperlint.chat.manager.parse_stage_models``)."""
    overlays_top: int = 50
    overlays_auto_refresh_on_step: bool = True
    overlays_auto_refresh_on_edit: bool = False
    kicad_cli: str = ""
    project_exclusions: bool = True
    ui_queue_busy_minutes: float = 5.0
    window_open_in: str = "auto"
    """``[window] open_in``: where the daemon opens the copperlint window (``auto``, ``app``, ``browser``)."""
    window_language: str = "auto"
    """``[window] language``: the window language (``auto`` follows the system, ``en``, ``ko``)."""
    documents_fetch: str = "never"  # [documents] fetch; "never" is the only value this build honours
    warnings: list[str] = field(default_factory=lambda: [])

    def validate(self) -> None:
        if self.host not in ALLOWED_HOSTS:
            raise ConfigError(f"host must be one of {ALLOWED_HOSTS}, got {self.host!r}")
        if not 0 <= self.port <= 65535:
            raise ConfigError(f"port out of range: {self.port}")
        if self.documents_fetch not in ("never", "per_project"):
            raise ConfigError(f"documents.fetch must be never or per_project, got {self.documents_fetch!r}")


def _flatten(doc: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in doc.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "_"))  # pyright: ignore[reportUnknownArgumentType]
        else:
            out[key] = v
    return out


def load_config(path: Path | None) -> Config:
    """Read ``config.toml``. Unknown keys are collected in ``warnings``, never fatal."""
    cfg = Config()
    if path is None or not path.is_file():
        return cfg
    try:
        doc = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        cfg.warnings.append(f"cannot read config {path}: {exc}")
        return cfg
    known = {f.name: f for f in fields(Config) if f.name != "warnings"}
    for key, value in _flatten(doc).items():
        if key not in known:
            cfg.warnings.append(f"unknown config key {key!r}")
            continue
        want = type(getattr(cfg, key))
        if isinstance(value, bool) != (want is bool) or not isinstance(value, int | float | str | bool):
            cfg.warnings.append(f"config key {key!r} has the wrong type")
            continue
        setattr(cfg, key, want(value))
    if cfg.mcp_stage_profiles not in STAGE_PROFILE_MODES:
        cfg.warnings.append(f"mcp.stage_profiles must be one of {', '.join(STAGE_PROFILE_MODES)}; using off")
        cfg.mcp_stage_profiles = "off"
    if cfg.window_open_in not in OPEN_IN_MODES:
        cfg.warnings.append(f"window.open_in must be one of {', '.join(OPEN_IN_MODES)}; using auto")
        cfg.window_open_in = "auto"
    if cfg.window_language not in LANGUAGE_CHOICES:
        cfg.warnings.append(f"window.language must be one of {', '.join(LANGUAGE_CHOICES)}; using auto")
        cfg.window_language = "auto"
    return cfg


# ---- single instance lock ----------------------------------------------------------------------------


class InstanceLock:
    """Exclusive non-blocking OS lock held for the daemon's life; the OS drops it if the process dies."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> bool:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # pyright: ignore[reportAttributeAccessIssue]
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # pyright: ignore[reportAttributeAccessIssue]
        except OSError:
            pass
        os.close(fd)


# ---- daemon.json -------------------------------------------------------------------------------------


@dataclass
class DaemonInfo:
    instance_id: str
    pid: int
    port: int
    url: str
    token: str
    version: str
    started_at: str
    host: str = "cli"
    """One of ``DAEMON_HOSTS``, or ``unknown`` for a file written by an older copperlint."""
    exe: str = ""
    """The program that runs the daemon."""

    def to_json(self) -> dict[str, Any]:
        return {
            "schema": DAEMON_SCHEMA,
            "instance_id": self.instance_id,
            "pid": self.pid,
            "port": self.port,
            "url": self.url,
            "token": self.token,
            "version": self.version,
            "started_at": self.started_at,
            "host": self.host,
            "exe": self.exe,
        }

    @staticmethod
    def new(port: int, token: str | None = None, host: str = "cli") -> DaemonInfo:
        return DaemonInfo(
            instance_id=secrets.token_hex(8),
            pid=os.getpid(),
            port=port,
            url=f"http://127.0.0.1:{port}",
            token=token or secrets.token_urlsafe(32),
            version=__version__,
            started_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            host=host,
            exe=sys.executable,
        )

    def public(self) -> dict[str, Any]:
        """What may be printed: no token."""
        return {"url": self.url, "pid": self.pid, "instance_id": self.instance_id}


def write_info(paths: Paths, info: DaemonInfo) -> None:
    """Atomic write, mode 0600 on POSIX."""
    tmp = paths.info_path.with_name(f"daemon.json.{os.getpid()}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(info.to_json(), fh, sort_keys=True, indent=2)
        fh.write("\n")
    os.replace(tmp, paths.info_path)


def read_info(paths: Paths) -> DaemonInfo | None:
    try:
        doc = json.loads(paths.info_path.read_text(encoding="utf-8"))
        if doc.get("schema") != DAEMON_SCHEMA:
            return None
        host = doc.get("host")
        exe = doc.get("exe")
        return DaemonInfo(
            instance_id=str(doc["instance_id"]),
            pid=int(doc["pid"]),
            port=int(doc["port"]),
            url=str(doc["url"]),
            token=str(doc["token"]),
            version=str(doc["version"]),
            started_at=str(doc["started_at"]),
            host=host if isinstance(host, str) and host in DAEMON_HOSTS else "unknown",
            exe=exe if isinstance(exe, str) else "",
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def remove_info_if_ours(paths: Paths, instance_id: str) -> None:
    info = read_info(paths)
    if info is not None and info.instance_id == instance_id:
        try:
            paths.info_path.unlink()
        except OSError:
            pass


# ---- finding or starting a daemon --------------------------------------------------------------------


def healthy_info(paths: Paths) -> DaemonInfo | None:
    """The daemon described by ``daemon.json`` if it answers a health check with the same instance id."""
    info = read_info(paths)
    if info is None:
        return None
    health = client.health(info)
    if health is None or health.get("instance_id") != info.instance_id:
        return None
    return info


def is_frozen() -> bool:
    """True inside the desktop app's bundled ``copperlint.exe``."""
    return bool(getattr(sys, "frozen", False))


def self_command() -> list[str]:
    """How to run this copperlint again: the bundled program itself, or this Python with ``-m``."""
    return [sys.executable] if is_frozen() else [sys.executable, "-m", "copperlint"]


def _same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def start_command(paths: Paths, hosted_by: str | None) -> list[str]:
    """The command that starts a daemon, honouring the person's choice of host. Raises ``RuntimeError``."""
    setting = desktop.read_host_setting(paths)
    if setting == "app":
        app = desktop.read_desktop(paths)
        if app is not None and not (is_frozen() and _same_file(sys.executable, app.sidecar)):
            return [app.sidecar, "serve", "--hosted-by", "app"]
    elif setting == "plugin" and is_frozen():
        raise RuntimeError(PLUGIN_HOST_REFUSAL)
    # the bundled program is the app's, whoever asks it to start (the plugin's hand-off runs it too)
    host = "app" if is_frozen() else hosted_by or "cli"
    return [*self_command(), "serve", "--hosted-by", host]


def spawn_daemon(paths: Paths, extra_args: list[str] | None = None, *, hosted_by: str | None = None) -> None:
    """Start ``copperlint serve`` as a background process without a visible console."""
    paths.ensure_run_dir()
    if "--launch-url-on-console" in (extra_args or []):
        raise ValueError("--launch-url-on-console is for a daemon in the foreground, not a background one")
    args = [*start_command(paths, hosted_by), *(extra_args or [])]
    log = open(paths.log_path, "ab")  # noqa: SIM115 - handed to the child
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            # a hidden console of its own, not DETACHED_PROCESS: with no console at all, every worker process
            # (spawn) would open a visible one; with a hidden one they inherit it
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP  # pyright: ignore[reportAttributeAccessIssue]
                | subprocess.CREATE_NO_WINDOW  # pyright: ignore[reportAttributeAccessIssue]
            )
        else:
            kwargs["start_new_session"] = True
        # marks the daemon as one without a visible console: it refuses to print launch links into the log
        env = dict(os.environ, COPPERLINT_DETACHED="1")
        subprocess.Popen(  # noqa: S603
            args, stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True, env=env, **kwargs
        )
    finally:
        log.close()


def wait_for_daemon(paths: Paths, timeout_s: float = 10.0) -> DaemonInfo | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        info = healthy_info(paths)
        if info is not None:
            return info
        time.sleep(0.1)
    return None


def ensure_daemon(
    paths: Paths, *, start: bool = True, timeout_s: float = 30.0, hosted_by: str | None = None
) -> DaemonInfo:
    """A running daemon for these paths, started in the background if needed. Never talks to a daemon whose
    instance id differs from the file's."""
    info = healthy_info(paths)
    if info is not None:
        return info
    if not start:
        raise RuntimeError("no copperlint daemon is running")
    try:
        spawn_daemon(paths, hosted_by=hosted_by)
    except OSError as exc:
        raise RuntimeError(f"cannot start the copperlint daemon: {exc}") from None
    info = wait_for_daemon(paths, timeout_s)
    if info is None:
        raise RuntimeError(f"daemon did not start within {timeout_s:g} s; see {paths.log_path}")
    return info
