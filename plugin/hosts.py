"""Which program runs copperlint's background daemon: the desktop app or the KiCad plugin. Standard library
only; launcher.py and status_window.py load this file.

Reads the app registration (desktop.json), the user's choice (daemon-host.json) and daemon.json, and probes
the running daemon. The only file it writes is daemon-host.json.
"""

import http.client
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DESKTOP_SCHEMA = "copperlint/desktop@0"
HOST_SCHEMA = "copperlint/daemon-host@0"
DAEMON_SCHEMA = "copperlint/daemon@0"
HOSTS = ("plugin", "app")
PROBE_S = 1.0


def dirs(env=None):
    """(data folder, run folder), by the same rule as the daemon."""
    env = os.environ if env is None else env

    def home():
        return Path(env.get("USERPROFILE") or env.get("HOME") or str(Path.home()))

    data, run = env.get("COPPERLINT_DATA_DIR"), env.get("COPPERLINT_RUN_DIR")
    if os.name == "nt":
        local = Path(env.get("LOCALAPPDATA") or home() / "AppData" / "Local") / "copperlint"
        return Path(data) if data else local, Path(run) if run else local / "run"
    if not run:
        runtime = env.get("XDG_RUNTIME_DIR")
        run = Path(runtime) / "copperlint" if runtime else home() / ".cache" / "copperlint" / "run"
    if not data:
        data = Path(env.get("XDG_DATA_HOME") or home() / ".local" / "share") / "copperlint"
    return Path(data), Path(run)


def _read(path, schema):
    """The JSON object in ``path``, or None: a missing, broken or foreign file counts as absent."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("schema") == schema else None


def read_desktop(env=None):
    """The registered desktop app, or None. Read on every use, so an uninstall is seen at once. The app is
    Windows only, and a program on a network share is never started."""
    if sys.platform != "win32":
        return None
    doc = _read(dirs(env)[0] / "desktop.json", DESKTOP_SCHEMA)
    if doc is None:
        return None
    for key, name in (("exe", "copperlint-desktop.exe"), ("sidecar", "copperlint.exe")):
        value = doc.get(key)
        if not isinstance(value, str) or value[:2].replace("\\", "/") == "//":
            return None
        path = Path(value)
        if not (path.is_absolute() and path.name.lower() == name and path.is_file()):
            return None
    version = doc.get("version")
    return doc if isinstance(version, str) and version else None


def read_setting(env=None):
    """``"plugin"``, ``"app"`` or None (not chosen yet)."""
    doc = _read(dirs(env)[0] / "daemon-host.json", HOST_SCHEMA)
    host = None if doc is None else doc.get("host")
    return host if host in HOSTS else None


def write_setting(host, env=None):
    if host not in HOSTS:
        raise ValueError(f"unknown host {host!r}")
    folder = dirs(env)[0]
    folder.mkdir(parents=True, exist_ok=True)
    doc = {
        "chosen_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "chosen_by": "plugin",
        "host": host,
        "schema": HOST_SCHEMA,
    }
    tmp = folder / f"daemon-host.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, folder / "daemon-host.json")


def read_daemon(env=None):
    """daemon.json, or None. It holds the bearer token: never show or log the result."""
    doc = _read(dirs(env)[1] / "daemon.json", DAEMON_SCHEMA)
    if doc is None:
        return None
    ok = isinstance(doc.get("port"), int) and 0 < doc["port"] < 65536
    ok = ok and all(isinstance(doc.get(k), str) for k in ("token", "version", "instance_id"))
    if not ok:
        return None
    host = doc.get("host")
    exe = doc.get("exe")
    return {
        **doc,
        "host": host if isinstance(host, str) else "unknown",
        "exe": exe if isinstance(exe, str) else "",
    }


def request(info, method, path, body=None, timeout=PROBE_S):
    """(HTTP status, JSON object) from the daemon on loopback; (0, {}) when it does not answer."""
    conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=timeout)
    try:
        headers = {"Authorization": f"Bearer {info['token']}"}
        data = None
        if method == "POST":
            data = json.dumps(body or {}).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
    except (OSError, ValueError, http.client.HTTPException):
        return 0, {}
    finally:
        conn.close()
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    return status, doc if isinstance(doc, dict) else {}


def probe(env=None, timeout=PROBE_S):
    """(daemon.json, health) of the running daemon, or (None, None)."""
    info = read_daemon(env)
    if info is None:
        return None, None
    status, health = request(info, "GET", "/api/v1/health", timeout=timeout)
    if status != 200 or health.get("instance_id") != info["instance_id"]:
        return None, None
    return info, health


def mismatch(setting, daemon_host, daemon_version, app_version):
    """``"host"``, ``"version"`` or None. ``daemon_host`` is None when no daemon runs."""
    if daemon_host is None:
        return None
    if setting == "app":
        if daemon_host != "app":
            return "host"
        return "version" if app_version is not None and daemon_version != app_version else None
    return "host" if setting == "plugin" and daemon_host == "app" else None


def route(action, env=None):
    """What launcher.py starts instead of its usual command, or None to do as usual."""
    window = [sys.executable, str(HERE / "status_window.py")]
    if action == "status":
        return window
    try:
        setting, app = read_setting(env), read_desktop(env)
        if app is None:
            # without a registered app, only the "app" choice needs a question; no daemon probe otherwise
            return [*window, action] if setting == "app" else None
        if setting is None:
            return [*window, action]
        info, health = probe(env)
        differs = None
        if info is not None:
            host = health.get("host") or info["host"]
            differs = mismatch(setting, host, info["version"], app["version"])
        if differs:
            return [*window, action]
        return [app["sidecar"], "plugin-action", action] if setting == "app" else None
    except Exception:  # a problem here must never break the toolbar button
        return None
