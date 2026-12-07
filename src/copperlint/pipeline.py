"""End-to-end lint pipeline: board file, fab profile, intent, facts, rules, optional kicad-cli DRC.

This is the I/O side of linting. It reads files, never writes the board, and hands plain values to the
pure engine. Facts come from an injectable provider so the extractor can be wired in without touching
this module.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import yaml
from jsonschema import Draft202012Validator

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.io.kicad_file.drc_import import FootprintRef, import_drc
from copperlint.io.kicad_file.reader import ReadError, ReadWarning, load_board
from copperlint.rules.engine import lint
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog
from copperlint.rules.report import Report
from copperlint.rules.weights import OFF, resolve_priority

FactsProvider = Callable[[BoardStatic, Placement, Routing], Mapping[str, Any]]

ROOT: Final = Path(__file__).resolve().parents[2]
FAB_DIR: Final = ROOT / "fab_profiles"
SCHEMA_DIR: Final = ROOT / "schemas"
RULESET_VERSION: Final = "0.1.0"
"""Part of the state hash. Change it whenever rules, weights or scales change."""
NO_FAB: Final[Mapping[str, Any]] = {"schema": "copperlint/fab@0", "name": "none", "values": {}}
OVERLAP_RULE: Final = "HARD-OVERLAP"
DRC_OVERLAP_RULE: Final = "DRC-courtyards_overlap"


class PipelineError(Exception):
    """Bad input (board, fab profile, intent) or a failed tool run. The CLI turns this into exit code 2."""


def no_facts(static: BoardStatic, placement: Placement, routing: Routing) -> Mapping[str, Any]:
    """Default facts provider: no facts. The facts extractor replaces it."""
    return {}


DEFAULT_FACTS_PROVIDER: FactsProvider = no_facts
"""Used when the caller passes no provider. The facts extractor is wired in here."""


class _PlainLoader(yaml.SafeLoader):
    """YAML loader that keeps timestamps as strings, as the intent schema expects."""


_PlainLoader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:timestamp"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _load_schema(kind: str) -> Draft202012Validator:
    path = SCHEMA_DIR / f"{kind}.schema.json"
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def _load_document(path: Path, kind: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
        doc: Any = yaml.load(text, Loader=_PlainLoader)  # noqa: S506 - safe loader subclass
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise PipelineError(f"cannot read {kind} file {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise PipelineError(f"{kind} file {path} must hold a mapping")
    errors = sorted(
        _load_schema(kind).iter_errors(doc),  # pyright: ignore[reportUnknownArgumentType]
        key=lambda e: [str(p) for p in e.absolute_path],
    )
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.absolute_path) or "(root)"
        raise PipelineError(f"{kind} file {path} is invalid at {where}: {first.message}")
    return doc  # pyright: ignore[reportUnknownVariableType]


def load_fab(spec: str | Path | None) -> dict[str, Any]:
    """A fab profile by file stem or profile name in ``fab_profiles/``, or by path. None: no profile."""
    if spec is None:
        return dict(NO_FAB)
    path = Path(spec)
    if path.is_file():
        return _load_document(path, "fab")
    stem = FAB_DIR / f"{spec}.yaml"
    if stem.is_file():
        return _load_document(stem, "fab")
    for cand in sorted(FAB_DIR.glob("*.yaml")):
        doc = _load_document(cand, "fab")
        if doc.get("name") == str(spec):
            return doc
    names = ", ".join(p.stem for p in sorted(FAB_DIR.glob("*.yaml")))
    raise PipelineError(f"unknown fab profile {spec!r}; available: {names}")


def load_intent(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {"schema": "copperlint/intent@0", "attestations": []}
    return _load_document(path, "intent")


def default_ruleset() -> RuleSet:
    import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)

    return RuleSet.from_registry(REGISTRY, load_catalog(), RULESET_VERSION)


@dataclass
class LintResult:
    report: Report
    warnings: list[str] = field(default_factory=lambda: [])
    drc_dropped: dict[str, int] = field(default_factory=lambda: {})
    drc_kicad_version: str = ""


def _read_warnings(items: tuple[ReadWarning, ...]) -> list[str]:
    return [f"reader: {w.kind}: {w.detail}" for w in items]


def _overlap_enabled(ruleset: RuleSet, intent: Mapping[str, Any]) -> bool:
    for rule in ruleset.rules:
        if rule.id == OVERLAP_RULE:
            return resolve_priority(rule, intent) != OFF
    return False


def run_drc(
    board: Path,
    static: BoardStatic,
    placement: Placement,
    *,
    drop_overlap: bool,
    cli_path: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int], str]:
    """DRC on a temporary copy, imported as report violations."""
    from copperlint.io.kicad_file.kicad_cli import KicadCli, KicadCliError

    try:
        run = KicadCli(cli_path).run_drc(board)
    except KicadCliError as exc:
        raise PipelineError(str(exc)) from exc
    ox, oy = static.origin
    refs = [
        FootprintRef(
            ref=fp.ref,
            component_id=fp.key,
            x_mm=(int(placement.x[i]) + ox) / 1e6,
            y_mm=(int(placement.y[i]) + oy) / 1e6,
            uuid=fp.fp_uuid,
        )
        for i, fp in enumerate(static.footprints)
    ]
    pads = {pad.uuid: fp.ref for fp in static.footprints for pad in fp.pads if pad.uuid}
    imported = import_drc(run.report, refs, pads)
    rows = imported.violations
    dropped = dict(imported.dropped)
    if drop_overlap:
        kept = [v for v in rows if v["rule"] != DRC_OVERLAP_RULE]
        if len(kept) != len(rows):
            dropped["courtyards_overlap (replaced by native rule)"] = len(rows) - len(kept)
        rows = kept
    return rows, dropped, imported.kicad_version


def lint_model(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    *,
    fab_doc: Mapping[str, Any] | None = None,
    intent_doc: Mapping[str, Any] | None = None,
    facts_provider: FactsProvider | None = None,
    ruleset: RuleSet | None = None,
    generated_at: str | None = None,
    external: Sequence[Mapping[str, Any]] = (),
) -> Report:
    """Lint an in-memory board: facts from the provider, then the engine. No file access."""
    rs = ruleset if ruleset is not None else default_ruleset()
    facts = (facts_provider or DEFAULT_FACTS_PROVIDER)(static, placement, routing)
    return lint(
        static,
        placement,
        routing,
        intent_doc if intent_doc is not None else load_intent(None),
        fab_doc if fab_doc is not None else NO_FAB,
        rs,
        generated_at=generated_at,
        facts=facts,
        external=external,
    )


def lint_board(
    board: Path,
    *,
    fab: str | Path | None = None,
    intent: Path | None = None,
    drc: bool = False,
    facts_provider: FactsProvider | None = None,
    ruleset: RuleSet | None = None,
    generated_at: str | None = None,
    kicad_cli: Path | None = None,
) -> LintResult:
    """Lint one board file. The file is only read; DRC runs on a temporary copy."""
    try:
        read = load_board(board)
    except (OSError, UnicodeDecodeError, ReadError) as exc:
        raise PipelineError(f"cannot read board {board}: {exc}") from exc
    fab_doc = load_fab(fab)
    intent_doc = load_intent(intent)
    rs = ruleset if ruleset is not None else default_ruleset()
    result = LintResult(report={}, warnings=_read_warnings(read.warnings))
    external: list[dict[str, Any]] = []
    if drc:
        external, result.drc_dropped, result.drc_kicad_version = run_drc(
            board,
            read.static,
            read.placement,
            drop_overlap=_overlap_enabled(rs, intent_doc),
            cli_path=kicad_cli,
        )
    result.report = lint_model(
        read.static,
        read.placement,
        read.routing,
        fab_doc=fab_doc,
        intent_doc=intent_doc,
        facts_provider=facts_provider,
        ruleset=rs,
        generated_at=generated_at,
        external=external,
    )
    return result


def board_facts(board: Path, facts_provider: FactsProvider | None = None) -> Mapping[str, Any]:
    try:
        read = load_board(board)
    except (OSError, UnicodeDecodeError, ReadError) as exc:
        raise PipelineError(f"cannot read board {board}: {exc}") from exc
    return (facts_provider or DEFAULT_FACTS_PROVIDER)(read.static, read.placement, read.routing)
