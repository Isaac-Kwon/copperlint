"""End-to-end lint pipeline: board file, fab profile, intent, facts, rules, optional kicad-cli DRC.

This is the I/O side of linting. It reads files, never writes the board, and hands plain values to the
pure engine. Facts come from the facts extractor by default (``lint_board`` and ``board_facts`` also feed it
the board text for 3D-model heights); an injectable provider replaces it, e.g. in tests.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import yaml
from jsonschema import Draft202012Validator

from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.data_files import data_dir
from copperlint.intent.entries import without_rejected
from copperlint.intent.facts import extract_facts
from copperlint.io.component_loader import ComponentKnowledge
from copperlint.io.facts_inputs import component_infos
from copperlint.io.kicad_file.drc_import import FootprintRef, ImportOptions, import_drc
from copperlint.io.kicad_file.project_exclusions import (
    ExclusionOutcome,
    apply_to_intent,
    load_exclusions,
    resolve_exclusions,
)
from copperlint.io.kicad_file.reader import ReadError, ReadResult, ReadWarning, load_board
from copperlint.rules.engine import lint
from copperlint.rules.params import ParamError
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog
from copperlint.rules.report import Report
from copperlint.rules.weights import OFF, resolve_priority

FactsProvider = Callable[[BoardStatic, Placement, Routing, Mapping[str, Any]], Mapping[str, Any]]
"""``(static, placement, routing, intent_doc) -> facts``."""

ROOT: Final = Path(__file__).resolve().parents[2]
FAB_DIR: Final = data_dir("fab_profiles")
SCHEMA_DIR: Final = data_dir("schemas")
RULESET_VERSION: Final = "0.1.0"
"""Part of the state hash. Change it whenever rules, weights or scales change."""
NO_FAB: Final[Mapping[str, Any]] = {"schema": "copperlint/fab@0", "name": "none", "values": {}}
OVERLAP_RULE: Final = "HARD-OVERLAP"


class PipelineError(Exception):
    """Bad input (board, fab profile, intent) or a failed tool run. The CLI turns this into exit code 2."""


def facts_from_fields(
    static: BoardStatic, placement: Placement, routing: Routing, intent_doc: Mapping[str, Any]
) -> Mapping[str, Any]:
    """Facts of an in-memory board: the extractor with no component knowledge (heights and package
    classes come from the footprints' own fields)."""
    return extract_facts(static, routing, intent_doc, {})


DEFAULT_FACTS_PROVIDER: FactsProvider = facts_from_fields
"""Used by ``lint_model`` when the caller passes no provider (no file, so no 3D-model heights)."""


def _board_provider(text: str, read: ReadResult, knowledge: ComponentKnowledge | None) -> FactsProvider:
    """Provider for a board file: the extractor with component infos (package class, role, STEP height)."""

    def provider(
        static: BoardStatic, placement: Placement, routing: Routing, intent_doc: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        return extract_facts(static, routing, intent_doc, component_infos(text, read, knowledge))

    return provider


def board_facts_provider(
    text: str, read: ReadResult, knowledge: ComponentKnowledge | None = None
) -> FactsProvider:
    """The facts provider ``lint_board`` uses for a board's text (component infos with 3D-model heights)."""
    return _board_provider(text, read, knowledge)


def _load_text_and_board(board: Path) -> tuple[str, ReadResult]:
    try:
        text = Path(board).read_text(encoding="utf-8")
        return text, load_board(Path(board))
    except (OSError, UnicodeDecodeError, ReadError) as exc:
        raise PipelineError(f"cannot read board {board}: {exc}") from exc


class _PlainLoader(yaml.SafeLoader):
    """Keeps timestamps as strings, as the intent schema expects, and reads booleans as YAML 1.2 does:
    only ``true`` and ``false``, so a key named ``on`` (a ``limits`` selector) stays a string."""


_TRUE_FALSE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_PlainLoader.yaml_implicit_resolvers = {
    k: [
        (tag, _TRUE_FALSE if tag == "tag:yaml.org,2002:bool" else rx)
        for tag, rx in v
        if tag != "tag:yaml.org,2002:timestamp"
    ]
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
    return _validated(doc, path, kind)  # pyright: ignore[reportUnknownArgumentType]


def _validated(doc: dict[str, Any], path: object, kind: str) -> dict[str, Any]:
    errors = sorted(
        _load_schema(kind).iter_errors(doc),  # pyright: ignore[reportUnknownArgumentType]
        key=lambda e: [str(p) for p in e.absolute_path],
    )
    if errors:
        first = errors[0]
        where = "/".join(str(p) for p in first.absolute_path) or "(root)"
        raise PipelineError(f"{kind} file {path} is invalid at {where}: {first.message}")
    return doc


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


def load_intent(path: Path | Mapping[str, Any] | None) -> dict[str, Any]:
    """An intent file, or an intent document already in memory (checked against the schema), without its
    rejected entries. For readers only: a writer reads the file itself."""
    if path is None:
        return {"schema": "copperlint/intent@0", "attestations": []}
    if isinstance(path, Mapping):
        return without_rejected(_validated(dict(path), "(in memory)", "intent"))
    return without_rejected(_load_document(path, "intent"))


def default_ruleset() -> RuleSet:
    import copperlint.rules.builtin  # noqa: F401  (registers the built-in rules)

    return RuleSet.from_registry(REGISTRY, load_catalog(), RULESET_VERSION)


@dataclass
class LintResult:
    report: Report
    warnings: list[str] = field(default_factory=lambda: [])
    drc_dropped: dict[str, int] = field(default_factory=lambda: {})
    drc_kicad_version: str = ""
    notes: list[str] = field(default_factory=lambda: [])
    """Judgments made on the author's behalf, e.g. pairs exempted by the KiCad project's DRC exclusions."""
    exclusions: ExclusionOutcome = field(default_factory=ExclusionOutcome)


def _read_warnings(items: tuple[ReadWarning, ...]) -> list[str]:
    return [f"reader: {w.kind}: {w.detail}" for w in items]


def overlap_enabled(ruleset: RuleSet, intent: Mapping[str, Any]) -> bool:
    """True when HARD-OVERLAP runs, so DRC courtyard items are dropped from an import."""
    return _overlap_enabled(ruleset, intent)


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
    details: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int], str]:
    """DRC on a temporary copy, imported as report violations. ``details``, when given, receives ``items``:
    violation id to the KiCad type and item uuids."""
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
    imported = import_drc(run.report, refs, pads, ImportOptions(drop_courtyards_overlap=drop_overlap))
    if details is not None:
        details["items"] = imported.items
    return imported.violations, dict(imported.dropped), imported.kicad_version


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
    intent = without_rejected(intent_doc) if intent_doc is not None else load_intent(None)
    facts = (facts_provider or DEFAULT_FACTS_PROVIDER)(static, placement, routing, intent)
    return lint(
        static,
        placement,
        routing,
        intent,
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
    intent: Path | Mapping[str, Any] | None = None,
    drc: bool = False,
    facts_provider: FactsProvider | None = None,
    knowledge: ComponentKnowledge | None = None,
    ruleset: RuleSet | None = None,
    generated_at: str | None = None,
    kicad_cli: Path | None = None,
    project_exclusions: bool = True,
    params: Sequence[str] = (),
) -> LintResult:
    """Lint one board file. The file is only read; DRC runs on a temporary copy.

    Facts come from the extractor with ``knowledge`` (default: the local 3D-model library) unless
    ``facts_provider`` is given. With ``project_exclusions`` (default) the courtyard overlaps the board's
    author excluded in the ``.kicad_pro`` beside the board are approved as exempt pairs of HARD-OVERLAP
    (source ``kicad_drc_exclusion``) and listed in ``notes``. ``params`` are ``RULE-ID.name=value``
    overrides (the command line's ``--param``); a bad one raises ``PipelineError``.
    """
    text, read = _load_text_and_board(board)
    fab_doc = load_fab(fab)
    intent_doc = load_intent(intent)
    rs = ruleset if ruleset is not None else default_ruleset()
    if params:
        try:
            rs = rs.with_param_overrides(params)
        except ParamError as exc:
            raise PipelineError(f"bad --param: {exc}") from exc
    result = LintResult(report={}, warnings=_read_warnings(read.warnings))
    if project_exclusions:
        result.exclusions = resolve_exclusions(read.static, load_exclusions(board))
        intent_doc = apply_to_intent(intent_doc, result.exclusions)
        result.notes = result.exclusions.notes()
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
        facts_provider=facts_provider or _board_provider(text, read, knowledge),
        ruleset=rs,
        generated_at=generated_at,
        external=external,
    )
    return result


def board_facts(
    board: Path,
    *,
    intent: Path | None = None,
    facts_provider: FactsProvider | None = None,
    knowledge: ComponentKnowledge | None = None,
) -> Mapping[str, Any]:
    text, read = _load_text_and_board(board)
    provider = facts_provider or _board_provider(text, read, knowledge)
    return provider(read.static, read.placement, read.routing, load_intent(intent))
