"""Build the documentation site.

Stages the tracked inputs into ``build/docs-src`` and runs MkDocs on them:

* ``docs/site/``: the hand-written pages;
* ``rules/``: one page per catalogue row plus an index, generated from ``rules/catalog.yaml``, the rule
  modules (docstring, declared parameters) and one example finding from the committed golden reports;
* ``schemas/``: the JSON Schemas and examples, at a stable path;
* ``demo/``: the static report viewer and lint reports of the committed ``fixtures/boards/*`` only.

Nothing under ``docs/private`` or ``fixtures/fetched`` is ever read. The site URL (and so the base path)
comes from ``--site-url`` or the ``SITE_URL`` environment variable.

Usage: uv run --group docs python scripts/build_docs.py [--site-url URL] [--no-mkdocs] [--out DIR]
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PAGES_SRC = ROOT / "docs" / "site"
SCHEMAS = ROOT / "schemas"
BOARDS = ROOT / "fixtures" / "boards"
LICENSES = ROOT / "fixtures" / "LICENSES.md"
GOLDEN = ROOT / "tests" / "golden"
VIEWER = ROOT / "src" / "copperlint" / "dashboard" / "static"
DEFAULT_OUT = ROOT / "build" / "docs-src"
FIXED_TIME = "2026-01-01T00:00:00Z"

sys.path.insert(0, str(ROOT / "src"))


# ---- helpers ------------------------------------------------------------------------------------------


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def _escape_angle(text: str) -> str:
    """Escape ``<`` outside inline code so docstrings cannot open HTML tags."""
    parts = re.split(r"(`[^`\n]*`)", text)
    return "".join(
        p if p.startswith("`") and p.endswith("`") and len(p) > 1 else p.replace("<", "&lt;") for p in parts
    )


def _first_sentence(text: str, limit: int = 200) -> str:
    flat = " ".join(text.split())
    m = re.match(r"^(.*?[.!?])(\s|$)", flat)
    out = m.group(1) if m else flat
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "..."


def rule_slug(rule_id: str) -> str:
    return rule_id.lower()


def _doc_of(rule: Any) -> str:
    module = sys.modules.get(type(rule).__module__)
    doc = (module.__doc__ if module else None) or type(rule).__doc__ or ""
    return inspect.cleandoc(doc)


# ---- rule reference -----------------------------------------------------------------------------------


def _example(rule_id: str, golden: Path) -> tuple[str, dict[str, Any]] | None:
    """The first finding of the first committed board (by name) whose golden report has one."""
    if not golden.is_dir():
        return None
    for board in sorted(p for p in golden.iterdir() if p.is_dir()):
        f = board / f"{rule_id}.json"
        if not f.is_file():
            continue
        doc = json.loads(f.read_text(encoding="utf-8"))
        found = doc.get("violations") or []
        if found:
            return board.name, found[0]
    return None


def _param_rows(rule: Any) -> list[str]:
    rows = [
        "| Parameter | Default | Unit | Direction | Per-instance on | Minimum | Source |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name in sorted(rule.params):
        p = rule.params[name]
        if p.stricter == "lower":
            direction = "upper bound, lower is stricter"
        elif p.stricter == "higher":
            direction = "lower bound, higher is stricter"
        else:
            direction = "no order"
        if not p.board:
            where = "instance only: " + ", ".join(sorted(p.keys))
        elif p.keys:
            where = ", ".join(sorted(p.keys))
        else:
            where = "board level only"
        extra = f" (one of: {', '.join(p.choices)})" if p.choices else ""
        minimum = "" if p.minimum is None else str(p.minimum)
        rows.append(
            f"| `{name}` | `{_cell(p.default)}` | {_cell(p.unit)} | {direction} | {where} | {minimum} | "
            f"{_cell(p.source)}{_cell(extra)} |"
        )
    return rows


def rule_page(entry: Any, rule: Any | None, golden: Path) -> str:
    lines = [f"# {entry.id}", ""]
    facts = [f"**Tier:** {entry.tier}", f"**Stage:** {entry.stage}", f"**Status:** {entry.status}"]
    if rule is not None:
        facts.append(f"**Version:** {rule.version}")
        if rule.default_priority is not None:
            facts.append(f"**Default priority:** {rule.default_priority.value}")
    lines += ["  \n".join(facts), ""]
    if entry.title:
        lines += [f"**{entry.title}**", ""]
    if entry.how_to_check:
        lines += [f"How to check: {entry.how_to_check}", ""]
    if entry.tier == "MANUAL":
        lines += [
            "This is a manual item: copperlint cannot judge it. Every report lists it, with the state of the "
            "attestation that a person made (or `unattested`).",
            "",
        ]
    elif rule is None:
        lines += ["This rule is planned and not implemented yet. Its ID is reserved.", ""]
    else:
        lines += [_escape_angle(_doc_of(rule)), ""]
        if rule.needs:
            lines += ["Needs: " + ", ".join(f"`{n}`" for n in sorted(rule.needs)) + ".", ""]
        if rule.params:
            lines += ["## Parameters", "", *_param_rows(rule), ""]
            lines += [
                "Values marked *(heuristic)* or *provisional* in the source column are not yet backed by a "
                "citation. A parameter with a per-instance key can be set for one part, pin, net or pair in "
                "the [design intent](../guide/intent.md).",
                "",
            ]
        else:
            lines += ["## Parameters", "", "This rule declares no parameters.", ""]
        ex = _example(entry.id, golden)
        lines += ["## Example finding", ""]
        if ex is None:
            lines += ["The committed example boards produce no finding for this rule.", ""]
        else:
            board, finding = ex
            text = json.dumps(finding, indent=2, sort_keys=True, ensure_ascii=False)
            lines += [f"From the committed example board `{board}`.", "", "```json", text, "```", ""]
    return "\n".join(lines).rstrip() + "\n"


def rule_pages(golden: Path = GOLDEN) -> dict[str, str]:
    """Relative path (below the docs folder) to page text: one page per catalogue row, plus the index."""
    import copperlint.rules.builtin  # noqa: F401  (registers every rule)
    from copperlint.rules.registry import REGISTRY, load_catalog

    pages: dict[str, str] = {}
    catalog = load_catalog()
    index = [
        "# Rule reference",
        "",
        "Every rule in the catalogue. HARD rules report defects that must be fixed; SOFT rules report a cost to "
        "reduce; MANUAL items need a person's judgment. Rows marked *planned* have a reserved ID and no "
        "implementation yet. The parameters, defaults and sources on each page are generated from the code.",
        "",
        "| ID | Tier | Stage | Status | Summary |",
        "| --- | --- | --- | --- | --- |",
    ]
    for e in catalog:
        rule = REGISTRY.get(e.id) if e.id in REGISTRY else None
        pages[f"rules/{rule_slug(e.id)}.md"] = rule_page(e, rule, golden)
        if e.tier == "MANUAL":
            summary = e.title
        elif rule is None:
            summary = "Planned."
        else:
            summary = re.sub(rf"^{re.escape(e.id)}:\s*", "", _first_sentence(_doc_of(rule)))
        index.append(
            f"| [{e.id}]({rule_slug(e.id)}.md) | {e.tier} | {e.stage} | {e.status} | {_cell(_escape_angle(summary))} |"
        )
    pages["rules/index.md"] = "\n".join(index) + "\n"
    return pages


# ---- schemas ------------------------------------------------------------------------------------------


def schema_index(schemas: Path = SCHEMAS) -> str:
    lines = [
        "# Schemas",
        "",
        "Files that copperlint reads and writes are versioned contracts: the `schema` field names the kind and the "
        "major version (`copperlint/<kind>@<n>`). The JSON Schemas are published at stable paths below this page.",
        "",
        "| File | Describes |",
        "| --- | --- |",
    ]
    for f in sorted(schemas.glob("*.schema.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        about = _first_sentence(str(doc.get("title") or doc.get("description") or ""))
        lines.append(f"| [{f.name}]({f.name}) | {_cell(about)} |")
    examples = sorted((schemas / "examples").glob("*")) if (schemas / "examples").is_dir() else []
    if examples:
        lines += ["", "## Examples", ""]
        lines += [f"- [{f.name}](examples/{f.name})" for f in examples]
    return "\n".join(lines) + "\n"


# ---- demo ---------------------------------------------------------------------------------------------


def fixture_licences(path: Path = LICENSES) -> dict[str, dict[str, str]]:
    """Board name to its row of ``fixtures/LICENSES.md``."""
    out: dict[str, dict[str, str]] = {}
    keys = ("name", "source", "commit", "licence", "holder", "modifications")
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if (
            len(cells) == len(keys)
            and line.startswith("|")
            and not set(cells[0]) <= set("- ")
            and cells[0] != "Name"
        ):
            out[cells[0]] = dict(zip(keys, cells, strict=True))
    return out


def committed_boards(boards: Path = BOARDS) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for d in sorted(p for p in boards.iterdir() if p.is_dir()):
        files = sorted(d.glob("*.kicad_pcb"))
        if files:
            out[d.name] = files[0]
    return out


def lint_report_text(board: Path) -> str:
    from copperlint.io.component_loader import ComponentKnowledge
    from copperlint.pipeline import lint_board

    knowledge = ComponentKnowledge(read_heights=False)  # the report must not depend on a local 3D library
    report = lint_board(board, generated_at=FIXED_TIME, knowledge=knowledge).report
    return json.dumps(report, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"


def demo_page(boards: Mapping[str, Path], licences: Mapping[str, Mapping[str, str]]) -> str:
    lines = [
        "# Demo",
        "",
        "The report viewer below is the same static page that `copperlint view` opens, running without any "
        "daemon. The reports were generated while this site was built, by running `copperlint lint` on the "
        "example boards committed to the repository. Each board keeps its upstream licence.",
        "",
        "You can also open the [viewer](viewer/index.html) on its own and drop a report of your own on it; the "
        "file is read in your browser and goes nowhere.",
        "",
        "| Board | Report | Licence | Source | Commit | Copyright holder | Changes |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name in boards:
        lic = licences.get(name, {})
        lines.append(
            f"| `{name}` | [Open in viewer](viewer/index.html?report=../reports/{name}.json) "
            f"([JSON](reports/{name}.json)) | {_cell(lic.get('licence', ''))} "
            f"([text](licenses/{name}.txt)) | {_cell(lic.get('source', ''))} | `{_cell(lic.get('commit', ''))[:12]}` | "
            f"{_cell(lic.get('holder', ''))} | {_cell(lic.get('modifications', ''))} |"
        )
    return "\n".join(lines) + "\n"


# ---- staging ------------------------------------------------------------------------------------------


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def stage(out: Path) -> None:
    """Fill ``out`` with every tracked input of the site. ``out`` is emptied first."""
    build_root = (ROOT / "build").resolve()
    if out.exists():
        if not out.resolve().is_relative_to(build_root):
            raise SystemExit(f"refusing to empty {out}: not below {build_root}")
        shutil.rmtree(out)
    out.mkdir(parents=True)

    for src in sorted(PAGES_SRC.rglob("*")):
        if src.is_file():
            dst = out / src.relative_to(PAGES_SRC)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)

    for rel, text in rule_pages().items():
        _write(out / rel, text)

    (out / "schemas").mkdir()
    for f in sorted(SCHEMAS.glob("*.json")):
        shutil.copyfile(f, out / "schemas" / f.name)
        # Also serve each schema at the versioned name its $id gives (``<kind>@<n>.json``).
        sid = json.loads(f.read_text(encoding="utf-8")).get("$id", "")
        alias = sid.rsplit("/", 1)[-1] if isinstance(sid, str) else ""
        if alias.endswith(".json") and alias != f.name:
            shutil.copyfile(f, out / "schemas" / alias)
    if (SCHEMAS / "examples").is_dir():
        (out / "schemas" / "examples").mkdir()
        for f in sorted((SCHEMAS / "examples").glob("*")):
            shutil.copyfile(f, out / "schemas" / "examples" / f.name)
    _write(out / "schemas" / "index.md", schema_index())

    boards = committed_boards()
    licences = fixture_licences()
    shutil.copytree(VIEWER, out / "demo" / "viewer")
    for name, board in boards.items():
        _write(out / "demo" / "reports" / f"{name}.json", lint_report_text(board))
        lic = board.parent / "LICENSE"
        if lic.is_file():
            (out / "demo" / "licenses").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(lic, out / "demo" / "licenses" / f"{name}.txt")
    _write(out / "demo" / "index.md", demo_page(boards, licences))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--site-url", default=os.environ.get("SITE_URL"), help="public URL incl. base path")
    ap.add_argument("--no-mkdocs", action="store_true", help="only stage the sources")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="staging folder (below build/)")
    ns = ap.parse_args(argv)
    stage(ns.out)
    print(f"staged {sum(1 for p in ns.out.rglob('*') if p.is_file())} files in {ns.out}")
    if ns.no_mkdocs:
        return 0
    env = dict(os.environ)
    if ns.site_url:
        env["SITE_URL"] = ns.site_url if ns.site_url.endswith("/") else ns.site_url + "/"
    return subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-f", str(ROOT / "mkdocs.yml")],
        env=env,
        cwd=ROOT,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
