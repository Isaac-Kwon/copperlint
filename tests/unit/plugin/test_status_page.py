"""The status page's server: secret path, Host and Origin checks, and nothing secret in any answer."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from .fakes import TOKEN, choose, load, register_app

page: Any = load("status_window")
progress: Any = load("progress")


@pytest.fixture
def served(env: dict[str, str], tmp_path: Path, daemons: Any) -> Iterator[tuple[Any, int, Any]]:
    register_app(tmp_path)
    choose(tmp_path, "app")
    daemon = daemons()
    window = page.Window(
        env={**env, "KICAD_API_SOCKET": "ipc://k", "KICAD_API_TOKEN": "KICAD-SECRET"}, run=lambda a: 0
    )
    server = page.make_server(window, "PATHTOKEN")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield window, server.server_address[1], daemon
    server.shutdown()
    server.server_close()


def send(
    port: int,
    method: str,
    path: str,
    body: Any = None,
    origin: str | None = "own",
    host: str | None = None,
) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    data = None if body is None else json.dumps(body).encode()
    conn.putrequest(method, path, skip_host=True)
    conn.putheader("Host", host or f"127.0.0.1:{port}")
    if origin:
        conn.putheader("Origin", f"http://127.0.0.1:{port}" if origin == "own" else origin)
    if data is not None:
        conn.putheader("Content-Length", str(len(data)))
    conn.endheaders(data)
    r = conn.getresponse()
    text = r.read().decode()
    conn.close()
    return r.status, dict(r.getheaders()), text


def assert_clean(text: str) -> None:
    assert TOKEN not in text and "KICAD-SECRET" not in text and "code=" not in text


def test_page_and_json_hold_no_secret(served: Any) -> None:
    _, port, _ = served
    code, headers, html = send(port, "GET", "/PATHTOKEN/")
    assert code == 200 and headers["Cache-Control"] == "no-store"
    nonce = headers["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
    assert f'<script nonce="{nonce}">' in html
    assert_clean(html)
    code, _, text = send(port, "GET", "/PATHTOKEN/status")
    doc = json.loads(text)
    assert code == 200 and doc["running"] and doc["finished"] is False
    assert_clean(text)
    for body in ({"do": "open"}, {"do": "stop"}, {"do": "nonsense"}):
        code, _, text = send(port, "POST", "/PATHTOKEN/act", body)
        assert code == 200
        assert_clean(text)


def test_refusals(served: Any) -> None:
    window, port, daemon = served
    stop = {"do": "stop"}
    for origin in (None, "http://evil.example", "null", f"http://localhost:{port}"):
        assert send(port, "POST", "/PATHTOKEN/act", stop, origin=origin)[0] == 403
    assert send(port, "POST", "/PATHTOKEN/act", stop, host="evil.example")[0] == 403
    assert send(port, "GET", "/PATHTOKEN/status", host="evil.example")[0] == 403
    assert send(port, "POST", "/WRONG/act", stop)[0] == 404
    assert send(port, "GET", "/WRONG/status")[0] == 404
    assert send(port, "POST", "/PATHTOKEN/act", [1])[0] == 400
    assert daemon.posts == [] and not window.closed.is_set()


def test_close(served: Any) -> None:
    window, port, _ = served
    assert send(port, "POST", "/PATHTOKEN/act", {"do": "close"})[0] == 200
    assert window.closed.is_set()


def test_a_second_press_hands_over_to_the_running_window(served: Any, tmp_path: Path) -> None:
    window, port, _ = served
    url = f"http://127.0.0.1:{port}/PATHTOKEN/"
    lock = tmp_path / "claim.json"
    assert progress.claim(lock, url) is None
    assert progress.claim(lock, "http://127.0.0.1:1/other/") == url
    page.hand_over(url, "lint")
    assert window.pending == "lint"


def test_main_serves_until_closed_and_releases_its_claim(
    env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "claim.json"
    opened: list[str] = []

    def browser(url: str) -> None:
        opened.append(url)
        port = int(url.split(":")[2].split("/")[0])
        send(port, "POST", "/" + url.split("/")[3] + "/act", {"do": "close"})

    monkeypatch.setattr(page, "claim_path", lambda: lock)
    monkeypatch.setattr(page.progress, "open_browser", browser)
    assert page.main([]) == 0
    assert len(opened) == 1 and not lock.exists()


def test_each_kicad_has_its_own_window(monkeypatch: pytest.MonkeyPatch) -> None:
    paths = []
    for socket in ("ipc://first.sock", "ipc://second.sock", "ipc://first.sock"):
        monkeypatch.setenv("KICAD_API_SOCKET", socket)
        monkeypatch.setenv("KICAD_API_TOKEN", "KICAD-SECRET")
        paths.append(page.claim_path())
    assert paths[0] == paths[2] != paths[1]
    assert not any("sock" in p.name or "SECRET" in p.name for p in paths)
