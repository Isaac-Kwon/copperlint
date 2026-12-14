"""Static checks of the live UI files and the node tests of its pure modules."""

from __future__ import annotations

import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from copperlint.daemon.security import HTML_CSP
from copperlint.dashboard.viewer import STATIC_DIR

ROOT = Path(__file__).resolve().parents[3]
JS_FILES = sorted(STATIC_DIR.glob("*.js"))


def _directives(csp: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in csp.split(";"):
        name, _, value = part.strip().partition(" ")
        if name:
            out[name] = value.strip()
    return out


def test_meta_csp_is_no_looser_than_the_header_and_allows_blob_images() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    m = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html)
    assert m
    meta, header = _directives(m.group(1)), _directives(HTML_CSP)
    assert "blob:" in meta["img-src"]
    for name, value in meta.items():  # frame-ancestors cannot be set by a meta tag, so only the header has it
        assert header.get(name) == value, name


def test_the_board_picture_is_hidden_until_one_has_loaded() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    img = re.search(r'<img id="board-img"[^>]*>', html)
    assert img and 'draggable="false"' in img.group(0)  # a browser image drag would cancel panning
    assert img and " hidden>" in img.group(0) and " src=" not in img.group(0)
    assert re.search(r'<p id="pic-note" class="muted pad"[^>]*>No board open\.', html)


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_no_html_string_or_eval_paths(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for bad in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        'setAttribute("style"',
        "srcdoc",
    ):
        assert bad not in text, (path.name, bad)
    assert "token" not in text.lower(), path.name
    assert "XMLHttpRequest" not in text and "WebSocket" not in text


def test_live_files_only_import_each_other() -> None:
    names = {p.name for p in STATIC_DIR.iterdir()}
    for path in JS_FILES:
        for ref in re.findall(r'(?:from|import)\s*\(?\s*"(\./[^"]+)"', path.read_text(encoding="utf-8")):
            assert ref[2:] in names, (path.name, ref)
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for ref in re.findall(r'(?:src|href)="([^"#]+)"', html):
        assert ref in names or ref == "data:,", ref


def test_every_live_button_and_field_has_an_accessible_name_in_the_page() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    ids = set(re.findall(r'id="([^"]+)"', html))
    js = (STATIC_DIR / "live.js").read_text(encoding="utf-8")
    for used in re.findall(r'\$\("([a-z0-9-]+)"\)', js):
        assert used in ids, f"live.js uses #{used} but index.html has none"
    # bare inputs/selects must sit in a label or carry aria-label
    for tag in re.findall(r"<(?:input|select)\b[^>]*>", html):
        if 'type="hidden"' in tag:
            continue
        ident = re.search(r'id="([^"]+)"', tag)
        assert ident, tag
        before = html[: html.index(tag)]
        in_label = before.rfind("<label") > before.rfind("</label>")
        assert in_label or "aria-label" in tag or 'for="' + ident.group(1) in html, tag


class _Nesting(HTMLParser):
    """Records each element's open ancestors, for the block tags whose end tag is never optional."""

    TAGS = frozenset(
        {"dialog", "div", "section", "aside", "header", "main", "table", "details", "label", "dl"}
    )

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, str]] = []
        self.parents: dict[str, list[str]] = {}
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ident = dict(attrs).get("id") or ""
        if ident:
            self.parents[ident] = [t for t, _ in self.stack]
        if tag in self.TAGS:
            self.stack.append((tag, ident))

    def handle_endtag(self, tag: str) -> None:
        if tag not in self.TAGS:
            return
        if not self.stack or self.stack[-1][0] != tag:
            self.errors.append(f"</{tag}> closes {self.stack[-1] if self.stack else 'nothing'}")
            return
        self.stack.pop()


def test_page_block_tags_are_balanced_and_no_dialog_sits_in_another() -> None:
    # A dialog inside another, closed dialog opens with showModal(), makes the page inert, and is never drawn.
    parser = _Nesting()
    parser.feed((STATIC_DIR / "index.html").read_text(encoding="utf-8"))
    parser.close()
    assert not parser.errors, parser.errors
    assert not parser.stack, parser.stack
    dialogs = [i for i, p in parser.parents.items() if i.endswith("-dlg")]
    assert len(dialogs) >= 6
    for ident in dialogs:
        assert "dialog" not in parser.parents[ident], ident


NODE = shutil.which("node")


def _node_major() -> int:
    assert NODE
    out = subprocess.run([NODE, "--version"], capture_output=True, text=True, check=True).stdout.strip()
    return int(out.lstrip("v").split(".")[0])


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_pure_modules_pass_node_tests() -> None:
    if _node_major() < 22:
        pytest.skip("node 22.7 or newer is needed to load the modules without a package.json")
    assert NODE
    tests = sorted((ROOT / "tests" / "js").glob("*.test.mjs"))
    assert tests
    res = subprocess.run(
        [NODE, "--test", *map(str, tests)], capture_output=True, text=True, cwd=ROOT, timeout=120
    )
    assert res.returncode == 0, res.stdout[-3000:] + res.stderr[-1000:]


def test_assembly_tab_has_its_ids_roles_and_no_inline_script() -> None:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for ident in (
        "tab-asm",
        "p-asm",
        "asm-head",
        "asm-progress",
        "asm-step",
        "asm-tree",
        "asm-overlays",
        "pic-shapes",
    ):
        assert f'id="{ident}"' in html, ident
    assert re.search(r'id="tab-asm"[^>]*role="tab"|role="tab" id="tab-asm"', html)
    assert re.search(r'id="p-asm" role="tabpanel"', html)
    assert re.search(r'id="asm-tree" role="tree"', html)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    assert not re.search(r"\son[a-z]+=", html)
    assert (
        "assembly"
        in (STATIC_DIR / "pure.js").read_text(encoding="utf-8").split("EVENT_TYPES = [")[1].split("]")[0]
    )
    live = (STATIC_DIR / "live.js").read_text(encoding="utf-8")
    assert "innerHTML" not in live and "insertAdjacentHTML" not in live
