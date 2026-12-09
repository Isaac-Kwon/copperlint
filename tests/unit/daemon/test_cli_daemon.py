"""CLI commands that talk to a real daemon process: status, app, view, mcp-config, stop.

The daemon runs in the foreground with ``--launch-url-on-console``, so asking for a window prints the one-time
link on the daemon's own stderr (read here) instead of opening a browser on the test machine.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from copperlint.daemon.runtime import Paths, read_info

from .conftest import EXAMPLE_REPORT
from .serve_proc import Served

LINK = re.compile(r"http://127\.0\.0\.1:\d+/launch\?code=[A-Za-z0-9_-]+")


class Cli:
    served: Served | None = None

    def __init__(self, tmp: Path) -> None:
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("COPPERLINT_")}
        self.env.update(
            COPPERLINT_RUN_DIR=str(tmp / "run"),
            COPPERLINT_DATA_DIR=str(tmp / "data"),
            COPPERLINT_CONFIG=str(tmp / "c.toml"),
        )
        self.paths = Paths(tmp / "run", tmp / "data", tmp / "c.toml")

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "copperlint", *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def get(self, url: str, cookie: str | None = None) -> tuple[int, dict[str, str], bytes]:
        m = re.match(r"http://127\.0\.0\.1:(\d+)(/.*)", url)
        assert m
        conn = http.client.HTTPConnection("127.0.0.1", int(m[1]), timeout=10)
        conn.request("GET", m[2], headers={"Cookie": cookie} if cookie else {})
        r = conn.getresponse()
        out = (r.status, {k: v for k, v in r.getheaders()}, r.read())
        conn.close()
        return out

    def link(self) -> str:
        """The next window link the daemon printed on its console."""
        assert self.served is not None
        m = LINK.search(self.served.console_line("/launch?code="))
        assert m
        return m.group(0)


@pytest.fixture(scope="module")
def cli(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cli]:
    root = tmp_path_factory.mktemp("cli")
    c = Cli(root)
    c.served = Served(root, "--launch-url-on-console", console=True)
    c.served.wait_ready()
    yield c
    c.served.stop()


def test_status_without_daemon(tmp_path: Path) -> None:
    out = Cli(tmp_path).run("status")
    assert out.returncode == 1 and "no daemon" in out.stdout


def test_p4_app_asks_the_daemon_for_the_window_and_prints_no_link(cli: Cli) -> None:
    out = cli.run("app", str(EXAMPLE_REPORT))
    assert out.returncode == 0, out.stderr
    assert "/launch" not in out.stdout + out.stderr and "code=" not in out.stdout + out.stderr
    assert "link for the copperlint window (s1) is on the daemon's console" in out.stdout
    url = cli.link()
    status, headers, _ = cli.get(url)
    assert status == 303 and headers["Location"] == "/?session=s1"
    cookie = headers["Set-Cookie"].split(";")[0]
    status, _, body = cli.get(url)
    assert status == 403 and b"already used" in body
    base = url.split("/launch")[0]
    st, _, body = cli.get(base + "/api/v1/sessions/s1/report.json", cookie)
    assert st == 200 and json.loads(body) == json.loads(EXAMPLE_REPORT.read_text(encoding="utf-8"))


def test_removed_link_flags_say_where_links_are_now(cli: Cli) -> None:
    for args in (
        ("app", "--print-url"),
        ("app", "--no-browser"),
        ("view", str(EXAMPLE_REPORT), "--no-browser"),
    ):
        out = cli.run(*args)
        assert out.returncode == 2 and "was removed" in out.stderr, args
        assert "Link for another browser" in out.stderr and "--launch-url-on-console" in out.stderr
        assert "/launch" not in out.stdout + out.stderr


def test_p3_status_prints_no_token(cli: Cli) -> None:
    out = cli.run("status")
    assert out.returncode == 0, out.stderr
    info = read_info(cli.paths)
    assert info is not None
    assert info.token not in out.stdout + out.stderr
    assert info.url in out.stdout and "sessions:" in out.stdout
    assert "windows:    links printed on the daemon's console (--launch-url-on-console)" in out.stdout


def test_view_goes_through_the_daemon(cli: Cli) -> None:
    import time

    time.sleep(2.1)  # the daemon opens at most one window per 2 s
    out = cli.run("view", str(EXAMPLE_REPORT))
    assert out.returncode == 0, out.stderr
    assert "/launch" not in out.stdout + out.stderr
    status, headers, _ = cli.get(cli.link())
    assert status == 303 and "token" not in headers["Location"]


def test_app_rejects_unknown_file_types(cli: Cli, tmp_path: Path) -> None:
    f = tmp_path / "x.txt"
    f.write_text("x")
    assert cli.run("app", str(f)).returncode == 2


def test_mcp_config_prints_the_interpreter_form_when_copperlint_is_not_on_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from copperlint.daemon.cli import cmd_mcp_config

    assert cmd_mcp_config(False, which=lambda _n: None) == 0
    out = capsys.readouterr().out
    assert "claude mcp add copperlint --" in out and "-m copperlint mcp-stdio" in out
    doc = json.loads(out[out.index("{") :])
    server = doc["mcpServers"]["copperlint"]
    assert server["command"] == sys.executable
    assert server["args"] == ["-m", "copperlint", "mcp-stdio"]


def test_mcp_config_prints_the_short_form_when_copperlint_is_on_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from copperlint.daemon.cli import cmd_mcp_config

    assert cmd_mcp_config(False, which=lambda _n: "/usr/bin/copperlint") == 0
    out = capsys.readouterr().out
    assert "claude mcp add copperlint -- copperlint mcp-stdio" in out
    server = json.loads(out[out.index("{") :])["mcpServers"]["copperlint"]
    assert server == {"command": "copperlint", "args": ["mcp-stdio"]}


def test_p5_mcp_config(cli: Cli) -> None:
    plain = cli.run("mcp-config")
    info = read_info(cli.paths)
    assert plain.returncode == 0 and "copperlint mcp-stdio" in plain.stdout
    assert info is None or info.token not in plain.stdout
    http_cfg = cli.run("mcp-config", "--http")
    info = read_info(cli.paths)
    assert info is not None
    assert f"Bearer {info.token}" in http_cfg.stdout and f"{info.url}/mcp" in http_cfg.stdout
    assert "change" in http_cfg.stdout and "restart" in http_cfg.stdout
    # starting the daemon for --http must not leak the token to stderr
    assert info.token not in http_cfg.stderr
