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
