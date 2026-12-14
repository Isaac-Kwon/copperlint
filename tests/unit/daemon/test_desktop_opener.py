"""The desktop app as an opener of launch links, and when the browser is used instead. No real program is
started."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from copperlint.daemon import desktop
from copperlint.daemon.runtime import Config, load_config

from .conftest import MakeServer, Running
from .test_desktop_files import install


class FakePopen:
    calls: list[tuple[list[str], dict[str, Any]]]
    error: OSError | None = None

    def __init__(self, args: list[str], **kwargs: Any) -> None:
        if FakePopen.error:
            raise FakePopen.error
        FakePopen.calls.append((args, kwargs))

    def wait(self) -> int:
        return 0


@pytest.fixture(autouse=True)
def popen(monkeypatch: pytest.MonkeyPatch) -> type[FakePopen]:
    FakePopen.calls, FakePopen.error = [], None
    monkeypatch.setattr(desktop, "supported", lambda: True)
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setenv("KICAD_API_TOKEN", "kicad-secret")
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///tmp/x")
    monkeypatch.setenv("COPPERLINT_DETACHED", "1")
    return FakePopen


def open_window(running: Running, **body: Any) -> Any:
    running.clock.now += 60
    r = running.request("POST", "/api/v1/window", body=body)
    assert r.status == 200, r.body
    assert b"code=" not in r.body and b"/launch" not in r.body
    return r.json()


def log_text(running: Running) -> str:
    text = running.paths.log_path.read_text(encoding="utf-8")
    assert "code=" not in text
    return text


def test_the_app_gets_the_link_and_nothing_else(running: Running) -> None:
    app = install(running.paths)
    assert open_window(running) == {"opened": True, "in": "app"}
    assert running.opener.urls == []
    ((args, kwargs),) = FakePopen.calls
    assert args[:2] == [app["exe"], "--open"] and len(args) == 3
    assert args[2].startswith(f"http://127.0.0.1:{running.port}/launch?code=")
    assert not kwargs.get("shell")
    for stream in ("stdin", "stdout", "stderr"):
        assert kwargs[stream] == subprocess.DEVNULL
    assert kwargs["close_fds"] is True
    env = kwargs["env"]
    assert not any(k.upper().startswith("KICAD_API_") for k in env) and "COPPERLINT_DETACHED" not in env
    # the link works: the app presents it like a browser would
    assert running.request("GET", "/" + args[2].split("/", 3)[3], bearer=None).status == 303
    assert "launch: opened a window in the desktop app (session -)" in log_text(running)


@pytest.mark.parametrize(
    ("registered", "host", "setting", "requested", "want", "reason"),
    [
        (True, None, "auto", None, "app", None),
        (True, "app", "auto", None, "app", None),
        (True, "plugin", "auto", None, "browser", None),
        (True, "plugin", "app", None, "app", None),
        (True, "plugin", "auto", "app", "app", None),
        (True, None, "browser", None, "browser", None),
        (True, None, "app", "browser", "browser", None),
        (False, None, "auto", None, "browser", None),
        (False, None, "app", None, "browser", "no desktop.json"),
        (False, None, "auto", "app", "browser", "no desktop.json"),
        ("broken", None, "auto", None, "browser", "invalid desktop.json"),
        ("broken", None, "app", None, "browser", "invalid desktop.json"),
        ("broken", "plugin", "auto", None, "browser", None),
    ],
)
def test_where_a_window_opens(
    make_server: MakeServer,
    registered: bool | str,
    host: str | None,
    setting: str,
    requested: str | None,
    want: str,
    reason: str | None,
) -> None:
    running = make_server(Config(window_open_in=setting))
    if registered:
        install(running.paths, **({"version": ""} if registered == "broken" else {}))
    if host:
        desktop.write_host_setting(running.paths, host, "window")
    body = {"open_in": requested} if requested else {}
    assert open_window(running, **body) == {"opened": True, "in": want}
    assert len(running.opener.urls) == (want == "browser")
    assert len(FakePopen.calls) == (want == "app")
    text = log_text(running)
    if reason:
        assert f"the desktop app was not used ({reason}); opened the browser instead" in text
    else:
        assert "was not used" not in text


def test_an_app_that_cannot_start_falls_back_to_the_browser(running: Running) -> None:
    install(running.paths)
    FakePopen.error = PermissionError("denied")
    assert open_window(running) == {"opened": True, "in": "browser"}
    assert len(running.opener.urls) == 1
    assert "the desktop app was not used (PermissionError)" in log_text(running)
    running.opener.fail = True
    running.clock.now += 60
    r = running.request("POST", "/api/v1/window", body={})
    assert r.status == 503 and b"code=" not in r.body
    log_text(running)


def test_open_in_is_checked(running: Running) -> None:
    assert running.request("POST", "/api/v1/window", body={"open_in": "auto"}).status == 400


def test_the_config_key(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[window]\nopen_in = "browser"\n', encoding="utf-8")
    assert load_config(path).window_open_in == "browser"
    path.write_text('[window]\nopen_in = "tab"\n', encoding="utf-8")
    cfg = load_config(path)
    assert cfg.window_open_in == "auto" and cfg.warnings


def test_the_window_language_config_key_and_setting(tmp_path: Path) -> None:
    from copperlint.daemon import settings
    from copperlint.daemon.errors import ServiceError
    from copperlint.daemon.runtime import Paths

    assert Config().window_language == "auto"
    conf = tmp_path / "config.toml"
    conf.write_text('[window]\nlanguage = "ko"\n', encoding="utf-8")
    cfg = load_config(conf)
    assert cfg.window_language == "ko" and not cfg.warnings
    conf.write_text('[window]\nlanguage = "fr"\n', encoding="utf-8")
    bad = load_config(conf)
    assert bad.window_language == "auto" and "window.language must be one of auto, en, ko" in bad.warnings[0]
    paths = Paths(tmp_path / "run", tmp_path / "data", conf)
    live = Config()
    view = settings.update(paths, live, {"window.language": "ko"})
    row = next(r for r in view["settings"] if r["key"] == "window.language")
    assert live.window_language == "ko"
    assert row["value"] == "ko" and row["default"] == "auto" and row["choices"] == ["auto", "en", "ko"]
    with pytest.raises(ServiceError, match="must be one of auto, en, ko"):
        settings.update(paths, live, {"window.language": "fr"})
    fresh = Config()
    settings.apply_saved(paths, fresh)
    assert fresh.window_language == "ko"
    saved = json.loads(settings.path(paths).read_text(encoding="utf-8"))
    assert saved["values"] == {"window.language": "ko"}
