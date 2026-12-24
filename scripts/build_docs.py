"""Build the documentation site.

Stages the tracked inputs into ``build/docs-src`` and runs MkDocs on them:

* ``docs/site/``: the hand-written pages;
* ``rules/``: one page per catalogue row plus an index, generated from ``rules/catalog.yaml``, the rule
  modules (docstring, declared parameters) and one example finding from the committed golden reports;
* ``schemas/``: the JSON Schemas and examples, at a stable path;
* ``demo/``: the static report viewer and lint reports of the committed ``fixtures/boards/*`` only.

Nothing under ``docs/private`` or ``fixtures/fetched`` is ever read. The site URL (and so the base path)
comes from ``--site-url`` or the ``SITE_URL`` environment variable.

A second build writes the Korean site into ``build/site/ko``: ``docs/site/ko/`` holds the translated pages, any
page without a translation is the English page, and the theme chrome is Korean. Each translated page records
(front matter ``translates``) a short hash of the English source it was written from; a stale or missing
translation is reported as a warning, never a failure.

The generated pages (rule index, schema index, demo) take their translated text from
``docs/translations/<code>.yaml``: the page chrome, one summary per rule and one description per schema, each with
the short hash of the English text it was written from. A language without that file gets the English pages; a
missing or stale entry is reported the same way as a stale page. ``--generated-todo CODE`` prints the entries to
add or update, with their English text and hash.

Usage: uv run --group docs python scripts/build_docs.py [--site-url URL] [--no-mkdocs] [--out DIR]
       uv run python scripts/build_docs.py --generated-todo ko
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PAGES_SRC = ROOT / "docs" / "site"
SCHEMAS = ROOT / "schemas"
BOARDS = ROOT / "fixtures" / "boards"
LICENSES = ROOT / "fixtures" / "LICENSES.md"
GOLDEN = ROOT / "tests" / "golden"
VIEWER = ROOT / "src" / "copperlint" / "dashboard" / "static"
TRANSLATIONS = ROOT / "docs" / "translations"
DEFAULT_OUT = ROOT / "build" / "docs-src"
DEFAULT_SITE_URL = "https://example.invalid/copperlint/"  # as in mkdocs.yml
IT_NAV: list[tuple[str, Any]] = [
    ("Home", "index.md"),
    ("Avvio rapido in KiCad", "guide/quickstart-kicad.md"),
    ("App desktop (Windows)", "guide/desktop-app.md"),
    ("Dallo schema alla scheda piazzata", "guide/flow.md"),
    ("Perché copperlint", "philosophy.md"),
    (
        "Guida",
        [
            ("Lint e report", "guide/lint.md"),
            ("Design intent", "guide/intent.md"),
            ("Pattern di layout", "guide/patterns.md"),
            ("Agente planner", "guide/planner.md"),
            ("Plugin KiCad e dashboard", "guide/plugin-dashboard.md"),
            ("Daemon e MCP", "guide/daemon-mcp.md"),
            ("Placer", "guide/placer.md"),
            ("Agente placer", "guide/placer-agent.md"),
            ("Routing di una copia", "guide/route.md"),
            ("Pianificare una scheda grande", "guide/planning.md"),
            ("Assemblaggio a stadi", "guide/assembly.md"),
            ("La scheda Plan", "guide/plan-tab.md"),
            ("Piazzare un gruppo a mano", "guide/hand.md"),
            ("Varianti di piazzamento", "guide/variants.md"),
            ("Dove interviene una persona", "guide/human-loop.md"),
            ("Chat AI nella finestra", "guide/ai-chat.md"),
            ("Prestazioni e modulo nativo", "guide/performance.md"),
            ("Regole personalizzate KiCad", "guide/dru.md"),
            ("Piani di massa", "guide/ground.md"),
        ],
    ),
    ("Riferimento delle regole", "rules/index.md"),
    ("Schemi", "schemas/index.md"),
    ("Demo", "demo/index.md"),
]
KO_NAV: list[tuple[str, Any]] = [
    ("홈", "index.md"),
    ("KiCad에서 바로 시작하기", "guide/quickstart-kicad.md"),
    ("데스크톱 앱(Windows)", "guide/desktop-app.md"),
    ("회로도에서 배치까지", "guide/flow.md"),
    ("copperlint를 만든 이유", "philosophy.md"),
    (
        "가이드",
        [
            ("린트와 리포트", "guide/lint.md"),
            ("설계 의도(Design intent)", "guide/intent.md"),
            ("레이아웃 패턴", "guide/patterns.md"),
            ("플래너 에이전트", "guide/planner.md"),
            ("KiCad 플러그인과 대시보드", "guide/plugin-dashboard.md"),
            ("데몬과 MCP", "guide/daemon-mcp.md"),
            ("플레이서(Placer)", "guide/placer.md"),
            ("플레이서 에이전트", "guide/placer-agent.md"),
            ("사본 배선", "guide/route.md"),
            ("큰 보드 계획하기", "guide/planning.md"),
            ("단계별 조립", "guide/assembly.md"),
            ("Plan 탭", "guide/plan-tab.md"),
            ("그룹을 손으로 배치하기", "guide/hand.md"),
            ("배치 후보", "guide/variants.md"),
            ("사람이 개입하는 지점", "guide/human-loop.md"),
            ("창 안의 AI 채팅", "guide/ai-chat.md"),
            ("성능과 네이티브 모듈", "guide/performance.md"),
            ("KiCad 커스텀 룰", "guide/dru.md"),
            ("그라운드 플레인", "guide/ground.md"),
        ],
    ),
    ("룰 레퍼런스", "rules/index.md"),
    ("스키마", "schemas/index.md"),
    ("데모", "demo/index.md"),
]
FIXED_TIME = "2026-01-01T00:00:00Z"
SOURCE_HASH_LEN = 12

# Fixed English text of the generated pages. A translation file overrides each key (section ``page``).
PAGE_TEXT: dict[str, str] = {
    "rules.title": "Rule reference",
    "rules.intro": (
        "Every rule in the catalogue. HARD rules report defects that must be fixed; SOFT rules report a cost to "
        "reduce; MANUAL items need a person's judgment. Rows marked *planned* have a reserved ID and no "
        "implementation yet. The parameters, defaults and sources on each page are generated from the code."
    ),
    "rules.columns": "ID | Tier | Stage | Status | Summary",
    "rules.planned": "Planned.",
    "schemas.title": "Schemas",
    "schemas.intro": (
        "Files that copperlint reads and writes are versioned contracts: the `schema` field names the kind and the "
        "major version (`copperlint/<kind>@<n>`). The JSON Schemas are published at stable paths below this page."
    ),
    "schemas.columns": "File | Describes",
    "schemas.examples": "Examples",
    "demo.title": "Demo",
    "demo.intro": (
        "The report viewer below is the same static page that `copperlint view` opens, running without any "
        "daemon. The reports were generated while this site was built, by running `copperlint lint` on the "
        "example boards committed to the repository. Each board keeps its upstream licence."
    ),
    "demo.own": (
        "You can also open the [viewer](viewer/index.html) on its own and drop a report of your own on it; the "
        "file is read in your browser and goes nowhere."
    ),
    "demo.columns": "Board | Report | Licence | Source | Commit | Copyright holder | Changes",
    "demo.open": "Open in viewer",
    "demo.text": "text",
}


@dataclass(frozen=True)
class Language:
    """One translated build. English is the root build and is not listed here."""

    name: str  # shown in the language selector
    theme_language: str  # Material's ``theme.language`` (the chrome: search, labels, dates)
    description: str = ""  # translated ``site_description`` (optional)
    nav: list[tuple[str, Any]] | None = None  # translated nav labels; None keeps the English nav
    palette_names: tuple[str, str] | None = None  # tooltips of the dark / light toggle; None keeps English


EN_CODE = "en"
EN_NAME = "English"
# The one list that drives the build. Sources of a language live in docs/site/<code>/ and mirror the English
# paths; a page without a file there is the English page. Add a language by adding a row.
LANGUAGES: dict[str, Language] = {
    "ko": Language(
        "한국어",
        "ko",
        "KiCad PCB 플로어플래닝을 위한 린트와 AI 하네스.",
        KO_NAV,
        ("다크 모드로 전환", "라이트 모드로 전환"),
    ),
    "it": Language(
        "Italiano",
        "it",
        "Lint e harness AI per il floorplanning di PCB in KiCad.",
        IT_NAV,
        ("Passa alla modalità scura", "Passa alla modalità chiara"),
    ),
    "fr": Language(
        "Français",
        "fr",
        "Lint et harnais d'IA pour le floorplanning de PCB dans KiCad.",
        [
            ("Accueil", "index.md"),
            ("Démarrage rapide dans KiCad", "guide/quickstart-kicad.md"),
            ("Application de bureau (Windows)", "guide/desktop-app.md"),
            ("Du schéma à la carte placée", "guide/flow.md"),
            ("Pourquoi copperlint", "philosophy.md"),
            (
                "Guide",
                [
                    ("Lint et rapports", "guide/lint.md"),
                    ("Intention de conception", "guide/intent.md"),
                    ("Motifs de placement", "guide/patterns.md"),
                    ("Agent planificateur", "guide/planner.md"),
                    ("Plugin KiCad et tableau de bord", "guide/plugin-dashboard.md"),
                    ("Démon et MCP", "guide/daemon-mcp.md"),
                    ("Placeur", "guide/placer.md"),
                    ("Agent placeur", "guide/placer-agent.md"),
                    ("Router une copie", "guide/route.md"),
                    ("Planifier une grande carte", "guide/planning.md"),
                    ("Assemblage par étapes", "guide/assembly.md"),
                    ("L'onglet Plan", "guide/plan-tab.md"),
                    ("Placer un groupe à la main", "guide/hand.md"),
                    ("Variantes de placement", "guide/variants.md"),
                    ("Où une personne intervient", "guide/human-loop.md"),
                    ("Chat IA dans la fenêtre", "guide/ai-chat.md"),
                    ("Performances et module natif", "guide/performance.md"),
                    ("Règles personnalisées KiCad", "guide/dru.md"),
                    ("Plans de masse", "guide/ground.md"),
                ],
            ),
            ("Référence des règles", "rules/index.md"),
            ("Schémas", "schemas/index.md"),
            ("Démo", "demo/index.md"),
        ],
        ("Passer en mode sombre", "Passer en mode clair"),
    ),
    "de": Language(
        "Deutsch",
        "de",
        "Lint und KI-Harness für das PCB-Floorplanning in KiCad.",
        [
            ("Start", "index.md"),
            ("Schnellstart in KiCad", "guide/quickstart-kicad.md"),
            ("Desktop-App (Windows)", "guide/desktop-app.md"),
            ("Vom Schaltplan zur platzierten Platine", "guide/flow.md"),
            ("Warum copperlint", "philosophy.md"),
            (
                "Anleitung",
                [
                    ("Lint und Berichte", "guide/lint.md"),
                    ("Design Intent", "guide/intent.md"),
                    ("Layout-Muster", "guide/patterns.md"),
                    ("Planner-Agent", "guide/planner.md"),
                    ("KiCad-Plugin und Dashboard", "guide/plugin-dashboard.md"),
                    ("Daemon und MCP", "guide/daemon-mcp.md"),
                    ("Placer", "guide/placer.md"),
                    ("Placer-Agent", "guide/placer-agent.md"),
                    ("Eine Kopie routen", "guide/route.md"),
                    ("Große Boards planen", "guide/planning.md"),
                    ("Schrittweiser Zusammenbau", "guide/assembly.md"),
                    ("Der Plan-Tab", "guide/plan-tab.md"),
                    ("Eine Gruppe von Hand platzieren", "guide/hand.md"),
                    ("Platzierungsvarianten", "guide/variants.md"),
                    ("Wo eine Person eingreift", "guide/human-loop.md"),
                    ("KI-Chat im Fenster", "guide/ai-chat.md"),
                    ("Performance und natives Modul", "guide/performance.md"),
                    ("Benutzerdefinierte KiCad-Regeln", "guide/dru.md"),
                    ("Ground-Planes", "guide/ground.md"),
                ],
            ),
            ("Regelreferenz", "rules/index.md"),
            ("Schemas", "schemas/index.md"),
            ("Demo", "demo/index.md"),
        ],
        ("Zum Dunkelmodus wechseln", "Zum Hellmodus wechseln"),
    ),
}
LANG_CODES = frozenset(LANGUAGES)


@dataclass(frozen=True)
class Translation:
    """Translated text of the generated pages: section (``page``, ``rules``, ``schemas``) to key to
    (short hash of the English source, translated text). Empty for English."""

    entries: Mapping[str, Mapping[str, tuple[str, str]]]

    def text(self, section: str, key: str, english: str) -> str:
        got = self.entries.get(section, {}).get(key)
        return got[1] if got else english

    def page(self, key: str) -> str:
        return self.text("page", key, PAGE_TEXT[key])


ENGLISH = Translation({})

sys.path.insert(0, str(ROOT / "src"))


# ---- helpers ------------------------------------------------------------------------------------------


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def _escape_angle(text: str) -> str:
    """Escape ``<`` outside inline code so docstrings cannot open HTML tags.

    Double-backtick spans are matched first, so a single backtick or a ``<`` inside one stays as written."""
    parts = re.split(r"(``[^\n]*?``|`[^`\n]*`)", text)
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
        "| Parameter | Default | Unit | Direction | Per-instance on | Minimum | Maximum | Source |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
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
        maximum = "" if p.maximum is None else str(p.maximum)
        rows.append(
            f"| `{name}` | `{_cell(p.default)}` | {_cell(p.unit)} | {direction} | {where} | {minimum} | {maximum} | "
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


def _header(columns: str) -> list[str]:
    cells = [c.strip() for c in columns.split("|")]
    return ["| " + " | ".join(cells) + " |", "|" + " --- |" * len(cells)]


def rule_summaries() -> dict[str, str]:
    """Catalogue ID to its one-line English summary; planned rules (no implementation) are left out."""
    import copperlint.rules.builtin  # noqa: F401  (registers every rule)
    from copperlint.rules.registry import REGISTRY, load_catalog

    out: dict[str, str] = {}
    for e in load_catalog():
        if e.tier == "MANUAL":
            out[e.id] = e.title
        elif e.id in REGISTRY:
            out[e.id] = re.sub(rf"^{re.escape(e.id)}:\s*", "", _first_sentence(_doc_of(REGISTRY.get(e.id))))
    return out


def rule_index(tr: Translation = ENGLISH) -> str:
    from copperlint.rules.registry import load_catalog

    summaries = rule_summaries()
    index = [
        f"# {tr.page('rules.title')}",
        "",
        tr.page("rules.intro"),
        "",
        *_header(tr.page("rules.columns")),
    ]
    for e in load_catalog():
        if e.id in summaries:
            summary = tr.text("rules", e.id, summaries[e.id])
        else:
            summary = tr.page("rules.planned")
        index.append(
            f"| [{e.id}]({rule_slug(e.id)}.md) | {e.tier} | {e.stage} | {e.status} | {_cell(_escape_angle(summary))} |"
        )
    return "\n".join(index) + "\n"


def rule_pages(golden: Path = GOLDEN) -> dict[str, str]:
    """Relative path (below the docs folder) to page text: one page per catalogue row, plus the index."""
    import copperlint.rules.builtin  # noqa: F401  (registers every rule)
    from copperlint.rules.registry import REGISTRY, load_catalog

    pages: dict[str, str] = {}
    for e in load_catalog():
        rule = REGISTRY.get(e.id) if e.id in REGISTRY else None
        pages[f"rules/{rule_slug(e.id)}.md"] = rule_page(e, rule, golden)
    pages["rules/index.md"] = rule_index()
    return pages


# ---- schemas ------------------------------------------------------------------------------------------


def schema_descriptions(schemas: Path = SCHEMAS) -> dict[str, str]:
    """Schema file name to the first sentence of its title (or description)."""
    out: dict[str, str] = {}
    for f in sorted(schemas.glob("*.schema.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        out[f.name] = _first_sentence(str(doc.get("title") or doc.get("description") or ""))
    return out


def schema_index(schemas: Path = SCHEMAS, tr: Translation = ENGLISH) -> str:
    lines = [
        f"# {tr.page('schemas.title')}",
        "",
        tr.page("schemas.intro"),
        "",
        *_header(tr.page("schemas.columns")),
    ]
    for name, about in schema_descriptions(schemas).items():
        lines.append(f"| [{name}]({name}) | {_cell(tr.text('schemas', name, about))} |")
    examples = sorted((schemas / "examples").glob("*")) if (schemas / "examples").is_dir() else []
    if examples:
        lines += ["", f"## {tr.page('schemas.examples')}", ""]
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


def demo_page(
    boards: Mapping[str, Path], licences: Mapping[str, Mapping[str, str]], tr: Translation = ENGLISH
) -> str:
    lines = [
        f"# {tr.page('demo.title')}",
        "",
        tr.page("demo.intro"),
        "",
        tr.page("demo.own"),
        "",
        *_header(tr.page("demo.columns")),
    ]
    for name in boards:
        lic = licences.get(name, {})
        lines.append(
            f"| `{name}` | [{tr.page('demo.open')}](viewer/index.html?report=../reports/{name}.json) "
            f"([JSON](reports/{name}.json)) | {_cell(lic.get('licence', ''))} "
            f"([{tr.page('demo.text')}](licenses/{name}.txt)) | {_cell(lic.get('source', ''))} | "
            f"`{_cell(lic.get('commit', ''))[:12]}` | "
            f"{_cell(lic.get('holder', ''))} | {_cell(lic.get('modifications', ''))} |"
        )
    return "\n".join(lines) + "\n"


# ---- staging ------------------------------------------------------------------------------------------


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


# ---- translations -------------------------------------------------------------------------------------


def source_hash(text: str) -> str:
    """Short sha256 of an English page (line endings normalised), recorded in its translation."""
    flat = text.replace("\r\n", "\n")
    return hashlib.sha256(flat.encode("utf-8")).hexdigest()[:SOURCE_HASH_LEN]


def translated_hash(text: str) -> str | None:
    """The ``translates`` value of a page's front matter, or None."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        if key.strip() == "translates":
            return value.strip().strip("\"'") or None
    return None


def stale_translations(english: Mapping[str, str], korean: Mapping[str, str]) -> list[str]:
    """Warning lines for English pages whose Korean page is missing, stale or without a recorded hash.

    ``english`` and ``korean`` map a page path (``guide/lint.md``) to its text. Korean pages with no English
    source are reported too, so a renamed page does not linger.
    """
    out: list[str] = []
    for rel in sorted(english):
        if rel not in korean:
            out.append(f"{rel}: not translated (the English page is shown)")
            continue
        recorded = translated_hash(korean[rel])
        if recorded is None:
            out.append(f"{rel}: translation records no source hash")
        elif recorded != source_hash(english[rel]):
            out.append(f"{rel}: stale, the English page changed since it was translated")
    out += [f"{rel}: translation without an English page" for rel in sorted(set(korean) - set(english))]
    return out


def _page_texts(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*.md"))
        if p.relative_to(root).parts[0] not in LANG_CODES
    }


def load_translation(code: str, root: Path = TRANSLATIONS) -> Translation | None:
    """The generated-page text of a language from ``<root>/<code>.yaml``, or None without that file."""
    import yaml

    path = root / f"{code}.yaml"
    if not path.is_file():
        return None
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries: dict[str, dict[str, tuple[str, str]]] = {}
    for section, items in doc.items():
        entries[str(section)] = {
            str(key): (str(item["src"]), str(item["text"]))
            for key, item in (items or {}).items()
            if isinstance(item, dict) and item.get("text")
        }
    return Translation(entries)


def generated_sources() -> dict[str, dict[str, str]]:
    """Every translatable English text of the generated pages: section to key to text."""
    return {"page": dict(PAGE_TEXT), "rules": rule_summaries(), "schemas": schema_descriptions()}


def stale_generated(sources: Mapping[str, Mapping[str, str]], tr: Translation) -> list[str]:
    """Warning lines for generated-page entries that are missing, stale, or have no English source."""
    out: list[str] = []
    for section, texts in sources.items():
        have = tr.entries.get(section, {})
        for key in sorted(texts):
            where = f"generated {section} {key}"
            if key not in have:
                out.append(f"{where}: not translated (the English text is shown)")
            elif have[key][0] != source_hash(texts[key]):
                out.append(f"{where}: stale, the English text changed since it was translated")
        out += [
            f"generated {section} {key}: translation without an English text"
            for key in sorted(set(have) - set(texts))
        ]
    out += [f"generated {section}: unknown section" for section in sorted(set(tr.entries) - set(sources))]
    return out


def generated_todo(code: str) -> str:
    """YAML entries to add or update in ``docs/translations/<code>.yaml``: English text and its hash."""
    import yaml

    tr = load_translation(code) or ENGLISH
    todo: dict[str, dict[str, dict[str, str]]] = {}
    for section, texts in generated_sources().items():
        for key in sorted(texts):
            got = tr.entries.get(section, {}).get(key)
            if got is None or got[0] != source_hash(texts[key]):
                todo.setdefault(section, {})[key] = {"src": source_hash(texts[key]), "en": texts[key]}
    return yaml.safe_dump(todo, allow_unicode=True, sort_keys=False, width=110) if todo else ""


def generated_pages(code: str) -> dict[str, str]:
    """The generated pages in a language that has a translation file; empty otherwise."""
    tr = load_translation(code)
    if tr is None:
        return {}
    return {
        "rules/index.md": rule_index(tr),
        "schemas/index.md": schema_index(tr=tr),
        "demo/index.md": demo_page(committed_boards(), fixture_licences(), tr),
    }


def translation_warnings(code: str) -> list[str]:
    root = PAGES_SRC / code
    translated = _page_texts(root) if root.is_dir() else {}
    out = (
        stale_translations(_page_texts(PAGES_SRC), translated)
        if translated
        else ["no translated pages yet (the English pages are shown)"]
    )
    tr = load_translation(code)
    if tr is None:
        out.append("generated pages: no translation file (the English text is shown)")
    else:
        out += stale_generated(generated_sources(), tr)
    return out


def stage_language(english: Path, code: str, out: Path) -> None:
    """A copy of the staged English tree with ``docs/site/<code>/`` laid over it (every page exists), and the
    generated pages rewritten in the language when it has a translation file."""
    build_root = (ROOT / "build").resolve()
    if out.exists():
        if not out.resolve().is_relative_to(build_root):
            raise SystemExit(f"refusing to empty {out}: not below {build_root}")
        shutil.rmtree(out)
    shutil.copytree(english, out)
    root = PAGES_SRC / code
    for src in sorted(root.rglob("*")) if root.is_dir() else []:
        if src.is_file():
            dst = out / src.relative_to(root)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
    for rel, text in generated_pages(code).items():
        _write(out / rel, text)


def _nav_lines(items: list[tuple[str, Any]], indent: str = "  ") -> list[str]:
    lines: list[str] = []
    for label, target in items:
        key = json.dumps(label, ensure_ascii=False)
        if isinstance(target, str):
            lines.append(f"{indent}- {key}: {target}")
        else:
            lines.append(f"{indent}- {key}:")
            lines += _nav_lines(target, indent + "    ")
    return lines


def alternate_lines(current: str) -> list[str]:
    """``extra.alternate`` for one build; each link is relative to that build's root."""
    out = ["extra:", "  alternate:"]
    for code, name in [(EN_CODE, EN_NAME)] + [(c, spec.name) for c, spec in LANGUAGES.items()]:
        if code == current:
            link = "./"
        elif current == EN_CODE:
            link = f"{code}/"
        else:
            link = "../" if code == EN_CODE else f"../{code}/"
        out.append(
            f"    - {{name: {json.dumps(name, ensure_ascii=False)}, link: {json.dumps(link)}, lang: {code}}}"
        )
    return out


def language_config(code: str, site_url: str, docs_dir: str, site_dir: str) -> str:
    """MkDocs config of one translated build: the English one plus chrome language, nav, selector, site URL."""
    spec = LANGUAGES[code]
    j = json.dumps
    lines = [
        "INHERIT: ../mkdocs.yml",
        f"docs_dir: {j(docs_dir)}",
        f"site_dir: {j(site_dir)}",
        f"site_url: {j(site_url + code + '/')}",
    ]
    if spec.description:
        lines.append(f"site_description: {j(spec.description, ensure_ascii=False)}")
    lines += ["theme:", '  custom_dir: "../docs/theme"', f"  language: {spec.theme_language}"]
    if spec.palette_names:
        dark, light = spec.palette_names
        lines += [
            "  palette:",
            "    - scheme: default",
            f"      toggle: {{icon: material/weather-night, name: {j(dark, ensure_ascii=False)}}}",
            "    - scheme: slate",
            f"      toggle: {{icon: material/weather-sunny, name: {j(light, ensure_ascii=False)}}}",
        ]
    lines += alternate_lines(code)
    if spec.nav:
        lines += ["nav:", *_nav_lines(spec.nav)]
    return "\n".join(lines) + "\n"


def stage(out: Path) -> None:
    """Fill ``out`` with every tracked input of the site. ``out`` is emptied first."""
    build_root = (ROOT / "build").resolve()
    if out.exists():
        if not out.resolve().is_relative_to(build_root):
            raise SystemExit(f"refusing to empty {out}: not below {build_root}")
        shutil.rmtree(out)
    out.mkdir(parents=True)

    for src in sorted(PAGES_SRC.rglob("*")):
        if src.is_file() and src.relative_to(PAGES_SRC).parts[0] not in LANG_CODES:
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
    ap.add_argument(
        "--hash", type=Path, metavar="FILE", help="print the source hash of an English page and exit"
    )
    ap.add_argument(
        "--generated-todo",
        metavar="CODE",
        choices=sorted(LANGUAGES),
        help="print the generated-page entries a language still lacks or has stale, and exit",
    )
    ns = ap.parse_args(argv)
    if ns.generated_todo:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        print(generated_todo(ns.generated_todo), end="")
        return 0
    if ns.hash:
        print(source_hash(ns.hash.read_text(encoding="utf-8")))
        return 0
    stage(ns.out)
    print(f"staged {sum(1 for p in ns.out.rglob('*') if p.is_file())} files in {ns.out}")
    staged: dict[str, Path] = {}
    for code in LANGUAGES:
        staged[code] = ns.out.with_name(f"{ns.out.name}-{code}")
        stage_language(ns.out, code, staged[code])
        for line in translation_warnings(code):
            print(f"warning: {code}: {line}", file=sys.stderr)
    if ns.no_mkdocs:
        return 0
    env = dict(os.environ)
    site_url = DEFAULT_SITE_URL
    if ns.site_url:
        site_url = ns.site_url if ns.site_url.endswith("/") else ns.site_url + "/"
        env["SITE_URL"] = site_url
    code_ = subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-f", str(ROOT / "mkdocs.yml")],
        env=env,
        cwd=ROOT,
    ).returncode
    if code_:
        return code_
    # Each language is built into <site_dir>/<code> after the English build (which empties site_dir first).
    build = ROOT / "build"
    for code, docs in staged.items():
        cfg = build / f"mkdocs-{code}.yml"
        cfg.write_text(
            language_config(code, site_url, docs.relative_to(build).as_posix(), f"site/{code}"),
            encoding="utf-8",
        )
        code_ = subprocess.run(
            [sys.executable, "-m", "mkdocs", "build", "--strict", "-f", str(cfg)], env=env, cwd=ROOT
        ).returncode
        if code_:
            return code_
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
