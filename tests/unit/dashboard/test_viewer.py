"""The static viewer files and the ``view`` command wrapper."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from copperlint.dashboard.viewer import STATIC_DIR, load_report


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


def test_viewer_sends_cookies_only_to_its_own_origin() -> None:
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert 'credentials: "same-origin"' in js and 'credentials: "omit"' not in js
    assert "token" not in js.lower()


def test_load_report_rejects_non_report(tmp_path: Path) -> None:
    p = tmp_path / "x.json"
    p.write_text('{"schema": "other"}')
    with pytest.raises(ValueError):
        load_report(p)


def test_cli_view_rejects_a_non_report(tmp_path: Path) -> None:
    from copperlint.cli import main

    assert main([]) == 0
    p = tmp_path / "x.json"
    p.write_text("{}")
    assert main(["view", str(p), "--no-browser"]) == 2
