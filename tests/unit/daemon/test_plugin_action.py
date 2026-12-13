"""``plugin-action`` against an in-process daemon and a fake KiCad session."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from copperlint.daemon import client, plugin
from copperlint.daemon.runtime import DaemonInfo, Paths

from .conftest import MakeServer, Running
from .ui_fake import LiveFakeSession, create_live_fake

ENV = {"KICAD_API_SOCKET": "ipc://kicad-a", "KICAD_API_TOKEN": "KICAD-SECRET"}


class Harness:
    def __init__(self, run: Running) -> None:
        self.run = run
        self.messages: list[str] = []
        self.warnings: list[str] = []
        self.answers: list[dict[str, object]] = []

    @property
    def urls(self) -> list[str]:
        """The links the daemon put in the (fake) browser; the plugin never sees them."""
        return self.run.opener.urls

    def ensure(self, paths: Paths) -> DaemonInfo:
        info = DaemonInfo.new(self.run.port, self.run.token)
        info.instance_id = self.run.daemon.instance_id
        return info

    def act(self, action: str, env: dict[str, str] | None = None) -> int:
        self.run.clock.now += 3  # a person's clicks, not a burst: past the window rate limit
        return plugin.run_action(
            action,
            ENV if env is None else env,
            Paths(Path("."), Path("."), Path(".")),
            notify=self.messages.append,
            warn=self.warnings.append,
            ensure=self.ensure,
            window=lambda answer: self.answers.append(dict(answer)),
        )

    def sessions(self) -> list[LiveFakeSession]:
        return [
            s
            for s in (self.run.daemon.get_session(i) for i in self.run.daemon.session_ids())
            if isinstance(s, LiveFakeSession)
        ]


@pytest.fixture
def harness(make_server: MakeServer) -> Harness:
    return Harness(make_server(factory=create_live_fake))


def test_p2_start_twice_gives_one_session_and_two_windows(harness: Harness) -> None:
    assert harness.act("start") == 0 and harness.act("start") == 0
    assert len(harness.sessions()) == 1
    assert len(harness.urls) == 2 and all("/launch?code=" in u for u in harness.urls)
    assert harness.urls[0] != harness.urls[1]
    assert harness.answers == [{"opened": True, "in": "browser"}] * 2  # the plugin never gets the link
    info = client.call(harness.ensure(Paths(Path("."), Path("."), Path("."))), "GET", "/api/v1/sessions")
    assert [s["session"] for s in info["sessions"]] == ["s1"]
    assert harness.messages == []


def test_the_launch_url_logs_in_and_lands_on_the_session(harness: Harness) -> None:
    harness.act("start")
    r = harness.run.request("GET", harness.run.opener.path(0), bearer=None)
    assert r.status == 303 and r.headers["Location"] == "/?session=s1"


def test_lint_and_clear_reach_the_session(harness: Harness) -> None:
    assert harness.act("lint") == 0
    sess = harness.sessions()[0]
    assert ("lint", None) in sess.calls
    sess.overlay_layer = "User.1"
    sess.overlay_count = 3
    assert harness.act("clear") == 0
    assert sess.overlay_count == 0
    assert harness.urls == []


def test_show_opens_the_window_without_a_session_when_kicad_gave_no_socket(harness: Harness) -> None:
    assert harness.act("show", {}) == 0
    assert len(harness.urls) == 1 and harness.sessions() == []


def test_errors_are_shown_and_never_contain_the_kicad_token(harness: Harness) -> None:
    assert harness.act("start", {}) == 2 and "KICAD_API_SOCKET" in harness.messages[-1]
    assert harness.act("nope") == 2

    def fail(paths: Paths) -> DaemonInfo:
        raise RuntimeError("daemon did not start within 10 s")

    harness.ensure = fail  # type: ignore[method-assign]
    assert harness.act("start") == 2 and "did not start" in harness.messages[-1]
    assert not any("KICAD-SECRET" in m for m in harness.messages)


def test_a_daemon_error_is_shown(make_server: MakeServer) -> None:
    run = make_server()  # the report stub refuses live sessions
    h = Harness(run)
    assert h.act("start") == 2
    assert "unavailable" in h.messages[-1] and "KICAD-SECRET" not in h.messages[-1]
    assert h.urls == []


def test_start_and_show_warn_when_markers_are_on_the_board(harness: Harness) -> None:
    harness.act("start")
    assert harness.warnings == []
    session = harness.sessions()[0]
    session.overlay_layer, session.overlay_count = "User.1", 7
    harness.act("show")
    assert len(harness.warnings) == 1
    text = harness.warnings[0]
    assert "7 marker" in text and "User.1" in text and "SAVED" in text and "clear overlays" in text
    assert harness.messages == []  # a warning is not an error


def test_the_warning_is_silent_without_markers() -> None:
    assert plugin.overlay_warning({"overlays": {"layer": "User.1", "count": 0}}) is None
    assert plugin.overlay_warning({}) is None


def test_each_stage_is_announced_before_it_runs(harness: Harness) -> None:
    steps: list[str] = []
    code = plugin.run_action(
        "start",
        ENV,
        Paths(Path("."), Path("."), Path(".")),
        notify=harness.messages.append,
        warn=harness.warnings.append,
        ensure=harness.ensure,
        step=lambda key, text: steps.append(key),
        window=lambda answer: steps.append("opened"),
    )
    assert code == 0 and steps == ["daemon", "session", "window", "opened"]
    steps.clear()
    plugin.run_action(
        "lint",
        ENV,
        Paths(Path("."), Path("."), Path(".")),
        ensure=harness.ensure,
        step=lambda k, t: steps.append(k),
    )
    assert steps == ["daemon", "session", "lint"]


def test_progress_mode_prints_json_lines_and_never_a_link(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake(action: str, env: object = None, **kw: object) -> int:
        kw["step"]("daemon", "Starting")  # type: ignore[operator]
        kw["window"]({"opened": True})  # type: ignore[operator]
        return 0

    monkeypatch.setattr(plugin, "run_action", fake)
    assert plugin.run_action_with_progress("start") == 0
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert lines == [
        {"step": "daemon", "text": "Starting"},
        {"window": "opened"},
        {"done": True},
    ]

    def failing(action: str, env: object = None, **kw: object) -> int:
        kw["notify"]("copperlint daemon did not start: x")  # type: ignore[operator]
        return 2

    monkeypatch.setattr(plugin, "run_action", failing)
    assert plugin.run_action_with_progress("start") == 2
    assert [json.loads(x) for x in capsys.readouterr().out.splitlines()] == [
        {"error": "copperlint daemon did not start: x"}
    ]
