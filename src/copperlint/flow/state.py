"""The flow's own state: which stages a person chose to skip. ``<board dir>/copperlint/flow.yaml``.

::

    schema: copperlint/flow-state@0
    skipped:
      datasheets: {by: Minjae, at: "2026-12-08T10:00:00Z", note: "no ICs that matter"}

Written only by a person's action (``copperlint flow BOARD --skip STAGE --by NAME`` or the Skip button of the
copperlint window), never by an agent. Everything else the flow shows is read from the board and the project
files.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import yaml

from copperlint.flow.model import SKIPPABLE, STAGES, Skip

STATE_SCHEMA: Final = "copperlint/flow-state@0"
STATE_RELATIVE: Final = Path("copperlint") / "flow.yaml"
MAX_NOTE = 500


class StateError(ValueError):
    pass


def state_path(board: Path) -> Path:
    return Path(board).resolve().parent / STATE_RELATIVE


def parse(text: str) -> dict[str, Skip]:
    """The skips of a state file; unknown stages are dropped, a malformed file raises ``StateError``."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise StateError(f"not YAML: {exc}") from exc
    if doc is None:
        return {}
    if not isinstance(doc, Mapping) or doc.get("schema") != STATE_SCHEMA:  # pyright: ignore[reportUnknownMemberType]
        raise StateError(f"not a {STATE_SCHEMA} file")
    raw: object = doc.get("skipped") or {}  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(raw, Mapping):
        raise StateError("skipped must be a mapping of stage to {by, at, note}")
    out: dict[str, Skip] = {}
    for stage, v in raw.items():  # pyright: ignore[reportUnknownVariableType]
        if stage not in SKIPPABLE or not isinstance(v, Mapping):
            continue
        by, at, note = v.get("by"), v.get("at"), v.get("note", "")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if not isinstance(by, str) or not by.strip() or not isinstance(at, str):
            raise StateError(f"skipped.{stage} needs by and at")
        out[str(stage)] = Skip(by.strip(), at, note if isinstance(note, str) else "")
    return out


def load(board: Path) -> dict[str, Skip]:
    path = state_path(board)
    if not path.is_file():
        return {}
    try:
        return parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise StateError(f"cannot read {path}: {exc}") from exc


def dumps(skips: Mapping[str, Skip]) -> str:
    body: dict[str, Any] = {
        "schema": STATE_SCHEMA,
        "skipped": {
            s: {"by": k.by, "at": k.at, **({"note": k.note} if k.note else {})}
            for s in STAGES
            if (k := skips.get(s)) is not None
        },
    }
    return yaml.safe_dump(body, sort_keys=False, allow_unicode=True)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def set_skip(
    board: Path, stage: str, *, by: str | None, note: str = "", skip: bool = True, at: str | None = None
) -> dict[str, Skip]:
    """Skip (or, with ``skip=False``, un-skip) a stage and write the file; returns the new skips."""
    if stage not in STAGES:
        raise StateError(f"unknown stage {stage!r}; stages: {', '.join(STAGES)}")
    if stage not in SKIPPABLE:
        raise StateError(f"the {stage} stage cannot be skipped")
    skips = load(board)
    if skip:
        if not by or not by.strip():
            raise StateError("a skip records who skipped: give a name")
        skips[stage] = Skip(by.strip(), at or _now(), note.strip()[:MAX_NOTE])
    else:
        skips.pop(stage, None)
    _write(state_path(board), dumps(skips))
    return skips
