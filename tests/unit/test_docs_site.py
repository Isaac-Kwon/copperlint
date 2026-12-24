"""The documentation generator, the site leak check and the sub-path link check."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

from copperlint.rules.registry import load_catalog

ROOT = Path(__file__).resolve().parents[2]

# Built from parts so this file does not match the repository hygiene scan.
PRIVATE = "docs/priv" + "ate/notes.md"
PLANNING = "see D-0" + "41 for details"
HOME = "C:/Users/" + "someone/work"


def _script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


build_docs = _script("build_docs")
check_site = _script("check_site")
check_links = _script("check_links")


# ---- rule reference -------------------------------------------------------------------------------------


def test_every_catalogue_row_has_a_page_and_an_index_row() -> None:
    pages = build_docs.rule_pages()
    index = pages["rules/index.md"]
    for entry in load_catalog():
        slug = entry.id.lower()
        assert f"rules/{slug}.md" in pages, entry.id
        assert f"[{entry.id}]({slug}.md)" in index
        assert pages[f"rules/{slug}.md"].startswith(f"# {entry.id}\n")


def test_rule_pages_are_deterministic() -> None:
    assert build_docs.rule_pages() == build_docs.rule_pages()


def test_rule_pages_carry_no_internal_ids_or_paths() -> None:
    for rel, text in build_docs.rule_pages().items():
        assert check_site.scan_text(text, check_site._runtime_home()) == [], rel  # pyright: ignore[reportPrivateUsage]


def test_parameter_sources_are_kept_verbatim() -> None:
    pages = build_docs.rule_pages()
    assert "provisional default (off)" in pages["rules/hpwl.md"]
    heuristics = [t for t in pages.values() if "(heuristic)" in t]
    assert heuristics, "a catalogue with heuristic limits must show the wording"


def test_example_findings_come_from_the_golden_reports() -> None:
    page = build_docs.rule_pages()["rules/hpwl.md"]
    golden = json.loads((ROOT / "tests" / "golden" / "hasp-switchplate" / "HPWL.json").read_text("utf-8"))
    assert golden["violations"][0]["id"] in page


def test_planned_and_manual_rows_get_pages() -> None:
    pages = build_docs.rule_pages()
    assert "planned and not implemented" in pages["rules/layer-route.md"]
    assert "manual item" in pages["rules/manual-silk.md"]


# ---- schemas and demo -----------------------------------------------------------------------------------


def test_schema_index_lists_every_schema_file() -> None:
    text = build_docs.schema_index()
    for f in (ROOT / "schemas").glob("*.schema.json"):
        assert f"({f.name})" in text


def test_demo_covers_only_committed_boards_with_their_licences() -> None:
    boards = build_docs.committed_boards()
    assert boards and all("fetched" not in str(p) for p in boards.values())
    licences = build_docs.fixture_licences()
    assert set(boards) <= set(licences)
    page = build_docs.demo_page(boards, licences)
    for name in boards:
        assert f"reports/{name}.json" in page
        assert licences[name]["licence"] in page


def test_demo_report_is_valid_and_stable() -> None:
    board = next(iter(build_docs.committed_boards().values()))
    a = build_docs.lint_report_text(board)
    assert a == build_docs.lint_report_text(board)
    assert json.loads(a)["schema"].startswith("copperlint/report@")
    assert check_site.scan_text(a, check_site._runtime_home()) == []  # pyright: ignore[reportPrivateUsage]


# ---- leak check -----------------------------------------------------------------------------------------


def test_leak_check_passes_a_clean_site(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<p>copperlint rules and examples</p>", encoding="utf-8")
    assert check_site.scan_site(tmp_path) == []
    assert check_site.main([str(tmp_path)]) == 0


def test_leak_check_flags_each_kind(tmp_path: Path) -> None:
    (tmp_path / "a.html").write_text(f"<p>{PRIVATE}</p>", encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps({"x": PLANNING}), encoding="utf-8")
    (tmp_path / "c.js").write_text(f"var p = '{HOME}';", encoding="utf-8")
    problems = "\n".join(check_site.scan_site(tmp_path))
    assert "a.html: private path" in problems
    assert "b.json: planning id" in problems
    assert "c.js: home folder path" in problems
    assert check_site.main([str(tmp_path)]) == 1


def test_leak_check_flags_a_private_file_name(tmp_path: Path) -> None:
    folder = tmp_path / ("priv" + "ate")
    folder.mkdir()
    (folder / "x.bin").write_bytes(b"\x00")
    assert any("file name" in p for p in check_site.scan_site(tmp_path))


def test_leak_check_usage_error(tmp_path: Path) -> None:
    assert check_site.main([str(tmp_path / "missing")]) == 2


# ---- link check -----------------------------------------------------------------------------------------


def _site(tmp_path: Path, index_body: str) -> Path:
    site = tmp_path / "site"
    (site / "guide").mkdir(parents=True)
    (site / "index.html").write_text(
        f'<html><head><link rel="stylesheet" href="style.css"></head><body id="top">{index_body}</body></html>',
        encoding="utf-8",
    )
    (site / "style.css").write_text("body { background: url(img/bg.png) }", encoding="utf-8")
    (site / "img").mkdir()
    (site / "img" / "bg.png").write_bytes(b"png")
    (site / "guide" / "index.html").write_text(
        '<h2 id="part">Part</h2><a href="../">home</a>', encoding="utf-8"
    )
    return site


def test_link_check_accepts_relative_links_under_a_sub_path(tmp_path: Path) -> None:
    site = _site(
        tmp_path,
        '<a href="guide/">g</a> <a href="guide/#part">p</a> <a href="#top">t</a> '
        '<a href="https://elsewhere.invalid/x">out</a> <a href="https://example.invalid/copperlint/guide/">c</a>',
    )
    assert check_links.check(site) == []


def test_link_check_finds_broken_and_root_absolute_links(tmp_path: Path) -> None:
    site = _site(
        tmp_path,
        '<a href="nope/">a</a> <a href="/guide/">b</a> <a href="guide/#missing">c</a> <img src="img/none.png">',
    )
    problems = "\n".join(check_links.check(site))
    assert "nope/" in problems
    assert "root-absolute URL outside /copperlint/: /guide/" in problems
    assert "no #missing" in problems
    assert "img/none.png" in problems


def test_link_check_follows_the_viewer_report_parameter(tmp_path: Path) -> None:
    site = _site(tmp_path, '<a href="guide/?report=../reports/a.json">v</a>')
    assert any("report parameter" in p for p in check_links.check(site))


# ---- translations ---------------------------------------------------------------------------------------


def _translation(source: str, text: str = "x") -> str:
    return f"---\ntranslates: {build_docs.source_hash(source)}\n---\n\n{text}\n"


def test_translation_staleness_detection() -> None:
    english = {"index.md": "# A\n", "guide/x.md": "# X\n", "guide/y.md": "# Y\n", "guide/z.md": "# Z\n"}
    korean = {
        "index.md": _translation("# A\n"),  # current
        "guide/x.md": _translation("# X old\n"),  # stale
        "guide/y.md": "# no front matter\n",  # no recorded hash
        "gone.md": _translation("# G\n"),  # no English page
    }
    warnings = build_docs.stale_translations(english, korean)
    assert warnings == [
        "guide/x.md: stale, the English page changed since it was translated",
        "guide/y.md: translation records no source hash",
        "guide/z.md: not translated (the English page is shown)",
        "gone.md: translation without an English page",
    ]


def test_source_hash_ignores_line_endings() -> None:
    assert build_docs.source_hash("a\r\nb\r\n") == build_docs.source_hash("a\nb\n")
    assert build_docs.translated_hash("---\ntranslates: '0123abcd'\n---\nbody") == "0123abcd"
    assert build_docs.translated_hash("no front matter") is None


def test_committed_translations_are_current() -> None:
    for code in build_docs.LANGUAGES:
        for line in build_docs.translation_warnings(code):
            assert "stale" not in line and "records no source hash" not in line, f"{code}: {line}"


def test_generated_text_staleness_detection() -> None:
    sources = {"page": {"a": "A", "b": "B"}, "rules": {"X": "x old", "Y": "y"}}
    tr = build_docs.Translation(
        {
            "page": {"a": (build_docs.source_hash("A"), "가")},  # current; b missing
            "rules": {"X": (build_docs.source_hash("x"), "엑스"), "Z": (build_docs.source_hash("z"), "제트")},
            "other": {},
        }
    )
    assert build_docs.stale_generated(sources, tr) == [
        "generated page b: not translated (the English text is shown)",
        "generated rules X: stale, the English text changed since it was translated",
        "generated rules Y: not translated (the English text is shown)",
        "generated rules Z: translation without an English text",
        "generated other: unknown section",
    ]
    assert tr.text("rules", "X", "x old") == "엑스"  # a stale entry is still shown, like a stale page
    assert tr.text("rules", "Y", "y") == "y"


def test_korean_generated_pages_keep_every_row_and_link() -> None:
    english = {
        "rules/index.md": build_docs.rule_index(),
        "schemas/index.md": build_docs.schema_index(),
        "demo/index.md": build_docs.demo_page(build_docs.committed_boards(), build_docs.fixture_licences()),
    }
    korean = build_docs.generated_pages("ko")
    assert set(korean) == set(english)
    link = re.compile(r"\]\(([^)]+)\)")
    for rel, text in english.items():
        assert link.findall(korean[rel]) == link.findall(text), rel
        assert len(korean[rel].splitlines()) == len(text.splitlines()), rel
        assert korean[rel] != text, rel
        assert check_site.scan_text(korean[rel], check_site._runtime_home()) == [], rel  # pyright: ignore[reportPrivateUsage]
    assert build_docs.generated_pages("it") == {}  # no translation file: the English pages stay


def test_generated_todo_is_empty_for_a_current_translation() -> None:
    assert build_docs.generated_todo("ko") == ""
    assert "src:" in build_docs.generated_todo("it")


def test_every_language_config_lists_all_languages_with_relative_links() -> None:
    for code, spec in build_docs.LANGUAGES.items():
        cfg = build_docs.language_config(
            code, "https://example.invalid/copperlint/", "docs-" + code, "site/" + code
        )
        assert f"language: {spec.theme_language}" in cfg
        assert f'site_url: "https://example.invalid/copperlint/{code}/"' in cfg
        for other, other_spec in [("en", None), *build_docs.LANGUAGES.items()]:
            assert f"lang: {other}}}" in cfg
            if other_spec is not None:
                assert other_spec.name in cfg
        assert 'link: "../", lang: en' in cfg
        assert "http" not in cfg.split("alternate:")[1].split("nav:")[0]


def test_english_config_lists_every_language() -> None:
    text = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    entries = "\n".join(build_docs.alternate_lines("en")[2:])
    assert entries in text.replace("\r\n", "\n")


def test_escape_angle_leaves_code_spans_alone() -> None:
    esc = build_docs._escape_angle
    assert esc("a <b> ``x/<id>`` and `<y>`") == "a &lt;b> ``x/<id>`` and `<y>`"
    assert esc("``a`b<c``") == "``a`b<c``"


def test_english_build_excludes_translation_sources(tmp_path: Path) -> None:
    out = ROOT / "build" / "test-docs-src"
    try:
        build_docs.stage(out)
        for code in build_docs.LANGUAGES:
            assert not (out / code).exists()
        build_docs.stage_language(out, "ko", out.with_name("test-docs-src-ko"))
        ko = out.with_name("test-docs-src-ko")
        assert (ko / "guide" / "lint.md").read_text(encoding="utf-8").startswith("---\ntranslates:")
        assert (ko / "rules" / "index.md").read_text(encoding="utf-8").startswith("# 룰 레퍼런스\n")
        assert (
            (ko / "rules" / "hpwl.md").read_text(encoding="utf-8").startswith("# HPWL\n")
        )  # rule pages stay
        build_docs.stage_language(out, "it", out.with_name("test-docs-src-it"))
        it_index = out.with_name("test-docs-src-it") / "rules" / "index.md"
        assert it_index.read_text(encoding="utf-8").startswith("# Rule reference\n")  # no file: English
    finally:
        import shutil

        shutil.rmtree(out, ignore_errors=True)
        shutil.rmtree(out.with_name("test-docs-src-ko"), ignore_errors=True)
        shutil.rmtree(out.with_name("test-docs-src-it"), ignore_errors=True)


def _nav_pages(items: Any) -> list[str]:
    """Every page target of a nav list, in order, however deep."""
    out: list[str] = []
    for _label, target in items:
        if isinstance(target, str):
            out.append(target)
        else:
            out += _nav_pages(target)
    return out


def test_every_english_nav_page_is_in_each_language_nav() -> None:
    text = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    nav = text.split("\nnav:", 1)[1].split("\nvalidation:", 1)[0]
    expected = re.findall(r":\s+(\S+\.md)\s*$", nav, re.M)
    assert len(expected) > 20
    for code, spec in build_docs.LANGUAGES.items():
        assert spec.nav is not None, code
        assert _nav_pages(spec.nav) == expected, code
