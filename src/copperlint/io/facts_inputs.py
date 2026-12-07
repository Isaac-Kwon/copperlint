"""Builds the component-knowledge input of the facts extractor for a board file. Read-only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from copperlint.core.model import Footprint
from copperlint.intent.components import IDENTITY, ModelTransform
from copperlint.intent.facts import extract_facts
from copperlint.io.component_loader import ComponentInfo, ComponentKnowledge, scan_board_models
from copperlint.io.kicad_file.reader import ReadResult, load_board


def component_infos(
    pcb_text: str,
    read: ReadResult,
    knowledge: ComponentKnowledge | None = None,
) -> dict[str, ComponentInfo]:
    """``footprint key -> ComponentInfo`` (package class, role, STEP height) for every footprint of a board.

    The model transform of each footprint comes from a light scan of the board text, matched on
    (reference, library id); a footprint without a unique match uses the identity transform.
    """
    ck = knowledge or ComponentKnowledge()
    seen: dict[tuple[str, str], ModelTransform | None] = {}
    for e in scan_board_models(pcb_text):
        k = (e.ref, e.lib_id)
        seen[k] = None if k in seen else e.transform  # duplicated ref + lib: ambiguous
    out: dict[str, ComponentInfo] = {}
    for fp in read.static.footprints:
        out[fp.key] = ck.describe(fp, seen.get((fp.ref, fp.lib_id)) or IDENTITY)
    ck.cache.save()
    return out


def facts_for_board(
    path: Path,
    intent_doc: dict[str, Any] | None = None,
    knowledge: ComponentKnowledge | None = None,
) -> dict[str, Any]:
    """Read a board file and extract its facts (static facts plus zones from the same file)."""
    text = Path(path).read_text(encoding="utf-8")
    read = load_board(Path(path))
    return extract_facts(read.static, read.routing, intent_doc, component_infos(text, read, knowledge))


def footprint_heights(infos: dict[str, ComponentInfo], fps: tuple[Footprint, ...]) -> dict[str, int | None]:
    """``footprint key -> height in nm`` (None when unknown)."""
    return {fp.key: infos[fp.key].height_nm if fp.key in infos else None for fp in fps}
