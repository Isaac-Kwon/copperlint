from __future__ import annotations

import http.client
import re
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from copperlint.dashboard.viewer import STATIC_DIR, ViewerServer, load_report

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "schemas" / "examples" / "report.example.json"


def test_static_files_have_no_external_urls() -> None:
    files = list(STATIC_DIR.iterdir())
    assert {f.name for f in files} >= {"index.html", "app.js", "style.css"}
    for f in files:
        text = f.read_text(encoding="utf-8")
        text = re.sub(r"/\*.*?\*/|<!--.*?-->", "", text, flags=re.S)  # block comments
        text = re.sub(r"(?m)^\s*//.*$", "", text)  # whole-line JS comments
        assert not re.search(r"https?://|//[a-z0-9.-]+\.[a-z]{2,}/", text), f.name


def test_csp_meta_is_strict() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    m = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html)
    assert m
    csp = m.group(1)
    assert "default-src 'none'" in csp
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)  # no inline scripts
    assert " style=" not in html and "<style" not in html


@pytest.fixture
def server() -> Iterator[ViewerServer]:
    srv = ViewerServer(load_report(EXAMPLE), token="tok123")
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def get(srv: ViewerServer, path: str, host: str | None = None) -> tuple[int, bytes, str]:
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1])
    c.putrequest("GET", path, skip_host=True)
    c.putheader("Host", host or f"127.0.0.1:{srv.server_address[1]}")
    c.endheaders()
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, body, r.getheader("Content-Type") or ""


def test_binds_loopback_only(server: ViewerServer) -> None:
    assert server.server_address[0] == "127.0.0.1"
    assert server.server_address[1] != 0


def test_serves_index_assets_and_report(server: ViewerServer) -> None:
    for name, ctype in [("", "text/html"), ("app.js", "text/javascript"), ("style.css", "text/css")]:
        code, body, ct = get(server, f"/tok123/{name}")
        assert code == 200 and ct.startswith(ctype) and body
    code, body, ct = get(server, "/tok123/report.json?x=1")
    assert code == 200 and ct.startswith("application/json")
    assert body == EXAMPLE.read_bytes()


def test_rejects_wrong_token_and_missing_token(server: ViewerServer) -> None:
    assert get(server, "/wrong/report.json")[0] == 403
    assert get(server, "/report.json")[0] == 403
    assert get(server, "/")[0] == 403


def test_rejects_bad_host(server: ViewerServer) -> None:
    assert get(server, "/tok123/report.json", host="evil.example")[0] == 421
    assert get(server, "/tok123/report.json", host="127.0.0.1:1")[0] == 421
    assert get(server, "/tok123/report.json", host=f"localhost:{server.server_address[1]}")[0] == 200


def test_no_path_traversal(server: ViewerServer) -> None:
    assert get(server, "/tok123/../../pyproject.toml")[0] in (403, 404)
    assert get(server, "/tok123/..%2f..%2fpyproject.toml")[0] == 404


def test_post_rejected(server: ViewerServer) -> None:
    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
    c.request("POST", "/tok123/report.json", body=b"x")
    assert c.getresponse().status == 405


def test_load_report_rejects_non_report(tmp_path: Path) -> None:
    p = tmp_path / "x.json"
    p.write_text('{"schema": "other"}')
    with pytest.raises(ValueError):
        load_report(p)


def test_cli_view_registered(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from copperlint.cli import main

    assert main([]) == 0
    p = tmp_path / "x.json"
    p.write_text("{}")
    assert main(["view", str(p), "--no-browser"]) == 2
