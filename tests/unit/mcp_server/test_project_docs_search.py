"""Project documents for the planner: the grouped listing, the search, and a read by section."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from golden_slices import committed_boards
from test_mcp_read_views import pages
from test_planner_tools import Ctx, make_ctx

from copperlint.daemon import docsearch as ds
from copperlint.daemon import projectdocs as pd

SPEC = """Intro text before any heading.

# Design spec

## 1 Power

The ground tie joins AGND and DGND at one point.

### 1.1 Decoupling

Place the decoupling capacitor within 2 mm of the pin.
K_OUT trace length 15 mm maximum.

## 2 Ground

```
# not a heading, inside a fence
```

Star ground at the BNC shield. The ground tie is near J1.

## 2 Ground

Second section with the same title mentions shunt island.
"""


def make_project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    for d in ("docs/figures", "docs/review", "private", "b-backups", "copperlint"):
        (root / d).mkdir(parents=True)
    (root / "b.kicad_pro").write_text("{}", encoding="utf-8")
    (root / "docs" / "spec.md").write_text(SPEC, encoding="utf-8")
    (root / "docs" / "notes.txt").write_text("plain notes about ground tie\n", encoding="utf-8")
    (root / "docs" / "figures" / "wiring.md").write_text("# Wiring figure\nground tie\n", encoding="utf-8")
    (root / "docs" / "figures" / "shot.png").write_bytes(b"\x89PNG")
    (root / "docs" / "review" / "fig1_step.pdf").write_bytes(b"%PDF-1.4 fig")
    (root / "docs" / "review" / "fig1_step.png").write_bytes(b"\x89PNG")
    (root / "docs" / "review" / "plot.pdf").write_bytes(b"%PDF-1.4\n/Producer (Matplotlib v3)\n")
    (root / "docs" / "part.pdf").write_bytes(b"%PDF-1.4 datasheet")
    (root / "private" / "secret.md").write_text("# Secret\nground tie secret\n", encoding="utf-8")
    (root / "b-backups" / "old.md").write_text("# Old\nground tie old\n", encoding="utf-8")
    (root / "copperlint" / "state.md").write_text("# State\nground tie state\n", encoding="utf-8")
    return root


def listed(root: Path, **f: Any) -> ds.View:
    return ds.view(root, f)


def paths(v: ds.View) -> list[str]:
    return [r["path"] for r in v.rows]


def test_listing_hides_figures_and_says_how_to_show_them(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    v = listed(root)
    assert paths(v) == ["docs/notes.txt", "docs/spec.md", "docs/part.pdf"]
    assert v.head["shown"] == 3
    hidden = v.head["hidden"]["figure"]
    assert hidden["count"] == 5 and hidden["bytes"] > 0
    assert "kind=all" in v.head["hint"]
    spec = next(r for r in v.rows if r["path"] == "docs/spec.md")
    assert spec["group"] == "text" and spec["title"] == "Design spec"
    assert spec["outline"] == ["Design spec", "1 Power", "2 Ground", "2 Ground"]
    assert next(r for r in v.rows if r["path"] == "docs/part.pdf")["group"] == "datasheet"


def test_listing_kinds_and_globs(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    assert paths(listed(root, kind="text")) == ["docs/notes.txt", "docs/spec.md"]
    assert paths(listed(root, kind="datasheet")) == ["docs/part.pdf"]
    figs = listed(root, kind="figure")
    assert paths(figs) == [
        "docs/figures/shot.png",
        "docs/figures/wiring.md",
        "docs/review/fig1_step.pdf",
        "docs/review/fig1_step.png",
        "docs/review/plot.pdf",
    ]
    assert "hidden" in figs.head and "figure" not in figs.head["hidden"]
    everything = listed(root, kind="all")
    assert len(everything.rows) == 8 and "hidden" not in everything.head
    assert [r["group"] for r in everything.rows] == sorted(
        (r["group"] for r in everything.rows), key=pd.GROUPS.index
    )
    assert paths(listed(root, path="docs/*.md")) == ["docs/spec.md"]
    assert paths(listed(root, path="*.txt")) == ["docs/notes.txt"]
    assert paths(listed(root, path="docs/**/*.pdf", kind="all")) == [
        "docs/part.pdf",
        "docs/review/fig1_step.pdf",
        "docs/review/plot.pdf",
    ]
    for bad in ("../*.md", "/etc/*", "C:/*.md", "docs\\*"):
        with pytest.raises(pd.DocPathError):
            listed(root, path=bad)
    with pytest.raises(pd.DocPathError):
        listed(root, kind="nope")


def test_glob_matcher_semantics_and_no_runaway() -> None:
    cases = [
        ("*.md", "docs/a.md", True),
        ("*.md", "docs/a.txt", False),
        ("docs/*.md", "docs/sub/a.md", False),
        ("docs/**/*.md", "docs/sub/deep/a.md", True),
        ("docs/**/*.md", "docs/a.md", True),
        ("**/a.md", "a.md", True),
        ("docs/a?.md", "docs/ab.md", True),
        ("DOCS/*.MD", "docs/a.md", True),
        ("a*b*c.md", "docs/axxbyyc.md", True),
        ("***.md", "x.md", True),
    ]
    for glob, path, want in cases:
        assert ds.Glob(glob).fullmatch(path) is want, (glob, path)
    t0 = time.perf_counter()
    for glob, path in (
        ("*" * 16 + "x", "a" * 60),
        ("**" * 16 + "x", "a/" * 30),
        ("*a" * 7 + "*b", "a" * 60),
        ("a*" * 8 + "b", "a" * 60 + "/" + "a" * 60),
        ("/".join(["**", "*a"] * 4) + "/x", "a/" * 40),
    ):
        ds.Glob(glob).fullmatch(path)
    assert time.perf_counter() - t0 < 1.0
    with pytest.raises(pd.DocPathError):
        ds.Glob("*a" * 9)
    with pytest.raises(pd.DocPathError):
        ds.Glob("?" * 9 + ".md")


def test_search_ranks_deterministically_and_returns_ids(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    a = listed(root, query="ground tie")
    b = listed(root, query="GROUND   Tie")
    assert [(r["id"], r["path"], r["lines"]) for r in a.rows] == [
        (r["id"], r["path"], r["lines"]) for r in b.rows
    ]
    assert a.head["match"] == "all" and a.head["hits_total"] == len(a.rows)
    top = a.rows[0]
    assert top["path"] in ("docs/notes.txt", "docs/spec.md") and "ground tie" in top["snippet"].lower()
    hit = next(r for r in a.rows if r["heading"] == ["Design spec", "1 Power"])
    assert hit["lines"][0] < hit["lines"][1] and "AGND" in hit["snippet"]
    assert len({r["id"] for r in a.rows}) == len(a.rows)
    # a heading hit outranks a body hit for the same terms
    d = listed(root, query="decoupling")
    assert d.rows[0]["heading"][-1] == "1.1 Decoupling"
    # phrases and abbreviations, case-insensitive
    assert [r["heading"][-1] for r in listed(root, query='"shunt island"').rows] == ["2 Ground"]
    assert listed(root, query="bnc").rows[0]["heading"][-1] == "2 Ground"
    k = listed(root, query="K_OUT 15 mm")
    assert k.head["match"] == "all" and k.rows[0]["heading"][-1] == "1.1 Decoupling"
    # one word that is nowhere gives no hit; extra unknown words fall back to any-of when half match
    assert listed(root, query="zzzz").rows == []
    mixed = listed(root, query="decoupling zzzz")
    assert mixed.head["match"] == "any" and mixed.rows[0]["heading"][-1] == "1.1 Decoupling"
    with pytest.raises(pd.DocPathError):
        listed(root, query='" "')


def test_search_scope_kind_path_and_figures(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    default = {r["path"] for r in listed(root, query="ground tie").rows}
    assert default == {"docs/spec.md", "docs/notes.txt"}
    assert {r["path"] for r in listed(root, query="ground tie", kind="figure").rows} == {
        "docs/figures/wiring.md"
    }
    only = listed(root, query="ground tie", path="docs/notes.txt")
    assert [r["path"] for r in only.rows] == ["docs/notes.txt"]
    globbed = listed(root, query="ground tie", path="docs/*.md")
    assert {r["path"] for r in globbed.rows} == {"docs/spec.md"}


def test_search_cannot_reach_excluded_or_outside_files(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    (tmp_path / "outside.md").write_text("# Out\nground tie outside\n", encoding="utf-8")
    try:
        os.symlink(tmp_path / "outside.md", root / "docs" / "link.md")
    except (OSError, NotImplementedError):
        pass
    if sys.platform == "win32":
        os.link(tmp_path / "outside.md", root / "docs" / "hard.md")
    for f in ({"query": "ground tie", "kind": "all"}, {"query": "secret"}, {"query": "old state outside"}):
        got = ds.view(root, f)
        seen = {r["path"] for r in got.rows}
        assert not any(p.startswith(("private", "b-backups", "copperlint")) for p in seen), seen
        assert not seen & {"docs/link.md", "docs/hard.md", "outside.md"}, seen
    for bad in (
        "private/secret.md",
        "../outside.md",
        "docs/../../outside.md",
        "b-backups/old.md",
        "docs/link.md",
    ):
        with pytest.raises(pd.DocPathError):
            ds.view(root, {"query": "ground", "path": bad})
        with pytest.raises(pd.DocPathError):
            ds.view(root, {"section": "Secret", "path": bad})
    for glob in ("../*.md", "/x/*.md", "**/../*.md"):
        with pytest.raises(pd.DocPathError):
            ds.view(root, {"query": "secret", "path": glob})
    # a glob that names an excluded folder matches nothing: the listing never held those files
    assert ds.view(root, {"query": "secret", "path": "private/*.md"}).rows == []
    assert ds.view(root, {"query": "secret", "path": "**/secret.md", "kind": "all"}).rows == []
    # a section id of an excluded document does not resolve either
    with pytest.raises(pd.DocPathError):
        ds.view(root, {"section": f"{ds.doc_id('private/secret.md')}.{'0' * 6}"})


def test_read_by_section_id_and_heading(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    hit = listed(root, query="decoupling").rows[0]
    by_id = ds.view(root, {"section": hit["id"]})
    assert by_id.head["path"] == "docs/spec.md"
    assert by_id.head["section"]["heading"] == ["Design spec", "1 Power", "1.1 Decoupling"]
    text = "\n".join(c["text"] for c in by_id.rows)
    assert "2 mm of the pin" in text and "Star ground" not in text and "AGND" not in text
    assert by_id.rows[0]["line"] == hit["lines"][0]
    # a section with its subsections
    power = ds.view(root, {"path": "docs/spec.md", "section": "1 power"})
    ptext = "\n".join(c["text"] for c in power.rows)
    assert "AGND" in ptext and "2 mm of the pin" in ptext and "Star ground" not in ptext
    # a substring of a heading, and the repeated title reached by its own id
    assert (
        "decoupling" in ds.view(root, {"path": "docs/spec.md", "section": "decoup"}).rows[0]["text"].lower()
    )
    twins = listed(root, query="ground").rows
    ids = [r["id"] for r in twins if r["heading"][-1:] == ["2 Ground"]]
    assert len(ids) == 2 and ids[0] != ids[1]
    second = ds.view(root, {"section": ids[1]})
    assert "shunt island" in second.rows[0]["text"] and "Star ground" not in second.rows[0]["text"]
    again = ds.view(root, {"path": "docs/spec.md", "section": "2 Ground"})
    assert "Star ground" in again.rows[0]["text"] and again.head["other_matches"][0]["id"] == ids[1]
    # headings inside a code fence are not sections
    assert all("not a heading" not in r["heading"][-1] for r in listed(root, query="fence").rows)
    for bad in ("no such heading",):
        with pytest.raises(pd.DocPathError):
            ds.view(root, {"path": "docs/spec.md", "section": bad})
    with pytest.raises(pd.DocPathError):
        ds.view(root, {"section": "no such heading"})
    with pytest.raises(pd.DocPathError):
        ds.view(root, {"section": f"{ds.doc_id('docs/spec.md')}.{'f' * 6}"})


def test_section_ids_are_stable_across_edits_elsewhere(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    before = {r["id"] for r in listed(root, query="decoupling").rows}
    (root / "docs" / "spec.md").write_text(
        SPEC.replace("Intro text", "A longer intro text"), encoding="utf-8"
    )
    pd._LISTINGS.clear()  # pyright: ignore[reportPrivateUsage]
    assert {r["id"] for r in listed(root, query="decoupling").rows} == before


def test_pdf_search_reads_pages_through_the_cached_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_project(tmp_path)
    calls: list[str] = []

    def fake(path: Path, size: int) -> tuple[list[pd.Unit], str | None]:
        calls.append(path.name)
        return [(1, "Cover page"), (2, "Layout\nKeep the decoupling cap close.\n")], None

    monkeypatch.setattr(pd, "_read_units", fake)
    monkeypatch.setattr(pd, "pdf_support_installed", lambda: True)
    pd._LISTINGS.clear()  # pyright: ignore[reportPrivateUsage]
    got = listed(root, query="decoupling cap", kind="datasheet")
    assert [(r["path"], r["page"], r["heading"]) for r in got.rows] == [("docs/part.pdf", 2, ["page 2"])]
    read = ds.view(root, {"section": got.rows[0]["id"]})
    assert read.rows[0]["page"] == 2 and "Keep the decoupling" in read.rows[0]["text"]
    listed(root, query="layout", kind="datasheet")
    assert calls == ["part.pdf"]  # extracted once, then served from the cache


def test_search_skips_unreadable_pdf_and_counts_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = make_project(tmp_path)
    real = pd._read_units  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(
        pd,
        "_read_units",
        lambda p, s: ([], "the PDF text could not be extracted") if p.suffix == ".pdf" else real(p, s),
    )
    monkeypatch.setattr(pd, "pdf_support_installed", lambda: True)
    pd._LISTINGS.clear()  # pyright: ignore[reportPrivateUsage]
    got = listed(root, query="ground tie")
    assert got.head["documents_unsearched"] == 1 and got.rows


# ---- through the tool: cursors, budget, arguments ------------------------------------------------------


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[Ctx]:
    yield from make_ctx(tmp_path, committed_boards()["n0183to2k"].read_text(encoding="utf-8"))


def project_ctx(x: Ctx) -> Path:
    root = x.board.parent
    (root / "b.kicad_pro").write_text("{}", encoding="utf-8")
    (root / "docs").mkdir(exist_ok=True)
    big = "\n".join(
        f"## Part {i}\n" + "the ground tie rule applies here, with detail. " * 20 for i in range(80)
    )
    (root / "docs" / "big.md").write_text("# Big\n" + big, encoding="utf-8")
    (root / "docs" / "fig_a.pdf").write_bytes(b"%PDF-1.4")
    return root


def test_tool_search_pages_and_reads_a_section(ctx: Ctx) -> None:
    project_ctx(ctx)
    first = ctx.c.ok("get_project_docs", session=ctx.sid, query="ground tie")
    assert first["hits_total"] == 80 and first["page"]["next_cursor"]
    rows = pages(ctx, "get_project_docs", "hits", query="ground tie")
    assert len(rows) == 80 and len({r["id"] for r in rows}) == 80
    assert rows == pages(ctx, "get_project_docs", "hits", query="ground tie")
    part = ctx.c.ok("get_project_docs", session=ctx.sid, section=rows[0]["id"])
    assert part["section"]["id"] == rows[0]["id"] and part["chunks"][0]["text"].startswith("## Part")
    by_name = ctx.c.ok("get_project_docs", session=ctx.sid, path="docs/big.md", section="Part 7")
    assert by_name["section"]["heading"] == ["Big", "Part 7"]
    ctx.c.err("get_project_docs", "invalid_arguments", session=ctx.sid, section="no such heading")
    ctx.c.err("get_project_docs", "invalid_arguments", session=ctx.sid, kind="bogus")
    ctx.c.err("get_project_docs", "invalid_arguments", session=ctx.sid, query="x", path="private/secret.md")


def test_tool_listing_says_what_is_hidden(ctx: Ctx) -> None:
    project_ctx(ctx)
    out = ctx.c.ok("get_project_docs", session=ctx.sid)
    assert [d["path"] for d in out["documents"]] == ["docs/big.md"]
    assert out["hidden"] == {"figure": {"count": 1, "bytes": 8}} and "kind=all" in out["hint"]
    allr = pages(ctx, "get_project_docs", "documents", kind="all")
    assert [d["path"] for d in allr] == ["docs/big.md", "docs/fig_a.pdf"]


# ---- speed, caches, budget, figure guesses, ids ---------------------------------------------------------


def clear_caches() -> None:
    pd._LISTINGS.clear()  # pyright: ignore[reportPrivateUsage]
    with pd.LOCK:
        pd._TEXTS.clear()  # pyright: ignore[reportPrivateUsage]
        pd._TEXTS_NOW = 0  # pyright: ignore[reportPrivateUsage]
        ds._parsed_now = 0  # pyright: ignore[reportPrivateUsage]
        ds._PARSED.clear()  # pyright: ignore[reportPrivateUsage]
        ds._HITS.clear()  # pyright: ignore[reportPrivateUsage]
        ds._DESCRIBED.clear()  # pyright: ignore[reportPrivateUsage]


def lone_project(tmp_path: Path, name: str = "proj") -> Path:
    root = tmp_path / name
    (root / "docs").mkdir(parents=True)
    (root / "b.kicad_pro").write_text("{}", encoding="utf-8")
    return root


def test_search_and_parsing_are_linear_in_sections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = lone_project(tmp_path)
    body = "".join(f"## sec {i}\n" + "filler text line ground\n" * 10 for i in range(4000))
    (root / "docs" / "big.md").write_text("# top\n" + body, encoding="utf-8")
    clear_caches()
    calls = []
    real = ds.sections_of
    monkeypatch.setattr(ds, "sections_of", lambda *a: calls.append(1) or real(*a))
    t0 = time.perf_counter()
    got = ds.view(root, {"query": "ground"})
    assert got.head["hits_total"] == 4000
    assert time.perf_counter() - t0 < 5.0
    pd._LISTINGS.clear()  # pyright: ignore[reportPrivateUsage]
    ds._HITS.clear()  # pyright: ignore[reportPrivateUsage]
    ds.view(root, {"query": "filler"})
    assert len(calls) == 1  # parsed once, then served from the parse cache


def test_heading_detection_is_fast_on_hostile_text() -> None:
    t0 = time.perf_counter()
    secs = ds.sections_of("x.md", ".md", [(None, "# a\n" * 20000)])
    assert len(secs) == 20000
    hostile = "\n".join(
        ["# a" + " " * 6000 + "b", "= a" + "\t" * 6000 + "b", "#" * 5000, "# t " + "#" * 6000] * 50
    )
    ds.sections_of("x.md", ".md", [(None, hostile)])
    ds.sections_of("x.adoc", ".adoc", [(None, hostile)])
    assert time.perf_counter() - t0 < 3.0


def test_tree_end_is_where_the_next_heading_of_that_level_or_above_starts() -> None:
    text = "# A\n## B\n### C\nx\n## D\ny\n# E\nz\n"
    by = {s.heading[-1]: s for s in ds.sections_of("x.md", ".md", [(None, text)])}
    assert (by["A"].end, by["A"].tree_end) == (1, 6)
    assert (by["B"].end, by["B"].tree_end) == (2, 4)
    assert (by["C"].end, by["C"].tree_end) == (4, 4)
    assert (by["D"].end, by["D"].tree_end) == (6, 6)
    assert (by["E"].end, by["E"].tree_end) == (8, 8)
    closed = ds.sections_of("x.md", ".md", [(None, "## Title ##\nbody\n## C#\n## a # b\n")])
    assert [s.heading[-1] for s in closed] == ["Title", "C#", "a # b"]


def test_later_pages_reuse_the_search_and_a_changed_file_changes_the_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_project(tmp_path)
    clear_caches()
    n = []
    real = ds.search
    monkeypatch.setattr(ds, "search", lambda *a: n.append(1) or real(*a))
    first = ds.view(root, {"query": "ground tie"})
    again = ds.view(root, {"query": "ground tie"})
    assert len(n) == 1 and first.state == again.state and first.rows == again.rows
    f = root / "docs" / "notes.txt"
    old = f.stat().st_mtime_ns
    f.write_text("plain notes about ground tie\n", encoding="utf-8")
    os.utime(f, ns=(old + 5_000_000_000, old + 5_000_000_000))
    assert ds.view(root, {"query": "ground tie"}).state != first.state


def test_search_starts_no_pdf_extraction_that_could_outlast_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_project(tmp_path)
    clear_caches()
    monkeypatch.setattr(pd, "pdf_support_installed", lambda: True)
    monkeypatch.setattr(pd, "_read_units", lambda p, s: pytest.fail("extraction must not start"))
    monkeypatch.setattr(ds, "SEARCH_BUDGET_S", pd.PDF_TIMEOUT_S - 1)
    got = ds.view(root, {"query": "ground tie", "kind": "datasheet"})
    assert got.head["documents_unsearched"] == 1 and got.rows == []


def test_a_pdf_left_for_the_budget_is_searched_once_it_has_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_project(tmp_path)
    clear_caches()
    monkeypatch.setattr(pd, "pdf_support_installed", lambda: True)
    monkeypatch.setattr(pd, "_read_units", lambda p, s: ([(1, "Cover"), (2, "ground tie at the pin")], None))
    monkeypatch.setattr(ds, "SEARCH_BUDGET_S", pd.PDF_TIMEOUT_S - 1)
    first = ds.view(root, {"query": "ground tie", "kind": "datasheet"})
    assert first.head["documents_unsearched"] == 1 and first.rows == []
    assert ds.view(root, {"query": "ground tie", "kind": "datasheet"}).state == first.state  # result reused
    ds.view(root, {"path": "docs/part.pdf"})  # what the note says to do: read it by path
    again = ds.view(root, {"query": "ground tie", "kind": "datasheet"})
    assert "documents_unsearched" not in again.head and [r["page"] for r in again.rows] == [2]
    assert again.state != first.state  # a cursor into the first result expires


def test_listing_does_not_touch_the_text_cache(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    clear_caches()
    v = listed(root)
    assert next(r for r in v.rows if r["path"] == "docs/spec.md")["title"] == "Design spec"
    assert not pd._TEXTS and not pd.units_cached(root / "docs" / "spec.md")  # pyright: ignore[reportPrivateUsage]
    ds.view(root, {"path": "docs/spec.md", "section": "Power"})
    cold = listed(root).rows
    pd._LISTINGS.clear()  # pyright: ignore[reportPrivateUsage]
    ds._DESCRIBED.clear()  # pyright: ignore[reportPrivateUsage]
    assert listed(root).rows == cold  # the same whether or not the text was read before
    big = root / "docs" / "long.md"
    big.write_text("# Head\n" + "x" * 100 + "\n" + "text\n" * 40000 + "## Late\n", encoding="utf-8")
    pd._LISTINGS.clear()  # pyright: ignore[reportPrivateUsage]
    row = next(r for r in listed(root).rows if r["path"] == "docs/long.md")
    assert row["title"] == "Head" and "Late" not in row.get("outline", [])


def test_parse_cache_does_not_cross_projects(tmp_path: Path) -> None:
    roots = []
    for name, word in (("one", "Alpha"), ("two", "Bravo")):
        r = lone_project(tmp_path, name)
        f = r / "docs" / "a.md"
        f.write_text(f"# {word}\ntext\n", encoding="utf-8")
        os.utime(f, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        roots.append(r)
    clear_caches()
    for r, word in zip(roots, ("Alpha", "Bravo"), strict=True):
        got = ds.view(r, {"path": "docs/a.md", "section": word})
        assert got.head["section"]["heading"] == [word]


def test_cache_key_changes_when_a_file_is_replaced_in_place(tmp_path: Path) -> None:
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("one\n", encoding="utf-8")
    b.write_text("two\n", encoding="utf-8")
    os.utime(a, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    os.utime(b, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    k1 = pd.file_key(a, a.stat())
    os.replace(b, a)
    assert len(k1) == 5 and pd.file_key(a, a.stat()) != k1


def test_cache_total_is_kept_and_threads_do_not_break_it(tmp_path: Path) -> None:
    import threading

    root = lone_project(tmp_path)
    for i in range(40):
        (root / "docs" / f"d{i}.md").write_text(f"# D{i}\n" + "word\n" * 50, encoding="utf-8")
    clear_caches()
    errors: list[BaseException] = []

    def work() -> None:
        try:
            for i in range(40):
                real = pd.resolve(root, f"docs/d{i}.md")
                units, _ = pd.read_units(real)
                ds._parsed(real, f"docs/d{i}.md", units)  # pyright: ignore[reportPrivateUsage]
                ds.view(root, {"query": "word"})
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    with pd.LOCK:
        held = sum(len(t) for u, _ in pd._TEXTS.values() for _, t in u)  # pyright: ignore[reportPrivateUsage]
        assert held == pd._TEXTS_NOW and len(pd._TEXTS) <= pd._TEXTS_KEPT  # pyright: ignore[reportPrivateUsage]
        assert len(ds._PARSED) <= ds._PARSED_KEPT  # pyright: ignore[reportPrivateUsage]


def test_name_guessed_figures_are_named_in_the_head(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    (root / "docs" / "figure_notes.pdf").write_bytes(b"%PDF-1.4 notes")
    clear_caches()
    v = listed(root)
    assert "docs/review/fig1_step.pdf" in v.head["hidden_guesses"]
    assert "docs/figure_notes.pdf" in v.head["hidden_guesses"]
    assert "docs/review/plot.pdf" not in v.head["hidden_guesses"]  # sure: a plotting library wrote it
    assert not any(p.startswith("docs/figures/") for p in v.head["hidden_guesses"])
    guessed = {r["path"]: r.get("guess") for r in listed(root, kind="figure").rows}
    assert guessed["docs/figure_notes.pdf"] == "name" and guessed["docs/review/plot.pdf"] is None


@pytest.mark.skipif(sys.platform != "win32", reason="hard links need no privilege on Windows only")
def test_hard_linked_pdf_is_never_opened_while_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_project(tmp_path)
    (tmp_path / "out.pdf").write_bytes(b"%PDF-1.4 outside")
    os.link(tmp_path / "out.pdf", root / "docs" / "linked.pdf")
    clear_caches()
    opened: list[str] = []
    real = pd._plot_pdf  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(pd, "_plot_pdf", lambda p: opened.append(p.name) or real(p))
    assert "docs/linked.pdf" not in [r["path"] for r in listed(root, kind="all").rows]
    assert "linked.pdf" not in opened and "part.pdf" in opened


def test_section_ids_do_not_depend_on_path_spelling(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    clear_caches()
    hit = next(r for r in listed(root, query="decoupling").rows if r["path"] == "docs/spec.md")
    for spelled in ("docs/spec.md", "docs//spec.md", "docs\\spec.md"):
        got = ds.view(root, {"path": spelled, "section": "1.1 Decoupling"})
        assert got.head["section"]["id"] == hit["id"] and got.head["path"] == "docs/spec.md"


def test_query_and_section_do_not_mix_and_are_bounded(tmp_path: Path) -> None:
    root = make_project(tmp_path)
    with pytest.raises(pd.DocPathError):
        ds.view(root, {"query": "ground", "section": "1 Power", "path": "docs/spec.md"})
    with pytest.raises(pd.DocPathError):
        ds.view(root, {"query": "x" * 501})
    with pytest.raises(pd.DocPathError):
        ds.view(root, {"section": "x" * 301, "path": "docs/spec.md"})
    from copperlint.mcp import schemas

    props = next(t for t in schemas.TOOLS if t.name == "get_project_docs").input["properties"]
    assert props["query"]["maxLength"] == 500 and props["section"]["maxLength"] == 300
