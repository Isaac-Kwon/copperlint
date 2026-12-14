"""The flow's own state: which stages a person chose to skip. ``<board dir>/copperlint/flow.yaml``.

::

    schema: copperlint/flow-state@0
    skipped:
      datasheets: {by: Minjae, at: "2026-12-08T10:00:00Z", note: "no ICs that matter"}
    signoff: {by: Minjae, at: ..., state_hash: ..., attestations_hash: ..., counts: {hard: 0, ...}}
    drc_exclusions:
      - {id: ..., type: ..., refs: [U1], items: [<KiCad item uuid>], by: Minjae, at: ..., reason: ...}

Written only by a person's action (``copperlint flow BOARD --skip STAGE --by NAME`` or a button of the
copperlint window), never by an agent. Everything else the flow shows is read from the board and the project
files.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast

import yaml

from copperlint.flow.model import SKIPPABLE, STAGES, Skip
from copperlint.flow.signoff import DrcExclusion, Signoff

STATE_SCHEMA: Final = "copperlint/flow-state@0"
STATE_RELATIVE: Final = Path("copperlint") / "flow.yaml"
MAX_NOTE = 500
SIGNOFF_COUNTS: Final = ("hard", "soft_cost", "allowed", "waived", "unattested", "drc_excluded")


class StateError(ValueError):
    pass


def state_path(board: Path) -> Path:
    return Path(board).resolve().parent / STATE_RELATIVE


@dataclass(frozen=True, slots=True)
class FlowState:
    skipped: Mapping[str, Skip] = field(default_factory=lambda: {})
    signoff: Signoff | None = None
    drc_exclusions: tuple[DrcExclusion, ...] = ()


def _texts(raw: object, names: Sequence[str], where: str) -> list[str]:
    m = cast("Mapping[str, object]", raw) if isinstance(raw, Mapping) else {}
    out: list[str] = []
    for name in names:
        v = m.get(name)
        if not isinstance(v, str) or not v.strip():
            raise StateError(f"{where} needs {', '.join(names)}")
        out.append(v)
    return out


def _signoff(raw: object) -> Signoff | None:
    if raw is None:
        return None
    by, at, state, attested = _texts(raw, ("by", "at", "state_hash", "attestations_hash"), "signoff")
    m = cast("Mapping[str, Any]", raw)
    counts: object = m.get("counts")
    if not isinstance(counts, Mapping):
        raise StateError("signoff needs counts")
    note = m.get("note", "")
    return Signoff(
        by,
        at,
        state,
        attested,
        dict(cast("Mapping[str, float]", counts)),
        note if isinstance(note, str) else "",
    )


def _exclusions(raw: object) -> tuple[DrcExclusion, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise StateError("drc_exclusions must be a list")
    out: list[DrcExclusion] = []
    for i, item in enumerate(cast("list[object]", raw)):
        where = f"drc_exclusions[{i}]"
        ident, kind, by, at, reason = _texts(item, ("id", "type", "by", "at", "reason"), where)
        m = cast("Mapping[str, Any]", item)
        refs: object = m.get("refs")
        items: object = m.get("items")
        if not isinstance(refs, list) or not isinstance(items, list):
            raise StateError(f"{where} needs the lists refs and items")
        out.append(
            DrcExclusion(
                ident,
                kind,
                tuple(str(r) for r in cast("list[object]", refs)),
                tuple(str(r) for r in cast("list[object]", items)),
                by,
                at,
                reason,
            )
        )
    return tuple(out)


def parse(text: str) -> dict[str, Skip]:
    """The skips of a state file; see ``parse_state``."""
    return dict(parse_state(text).skipped)


def parse_state(text: str) -> FlowState:
    """A state file; unknown stages are dropped, a malformed file raises ``StateError``."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise StateError(f"not YAML: {exc}") from exc
    if doc is None:
        return FlowState()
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
    m = cast("Mapping[str, object]", doc)
    return FlowState(out, _signoff(m.get("signoff")), _exclusions(m.get("drc_exclusions")))


def load(board: Path) -> dict[str, Skip]:
    return dict(load_state(board).skipped)


def load_state(board: Path) -> FlowState:
    path = state_path(board)
    if not path.is_file():
        return FlowState()
    try:
        return parse_state(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise StateError(f"cannot read {path}: {exc}") from exc


def dumps(
    skips: Mapping[str, Skip],
    signoff: Signoff | None = None,
    drc_exclusions: Sequence[DrcExclusion] = (),
) -> str:
    body: dict[str, Any] = {
        "schema": STATE_SCHEMA,
        "skipped": {
            s: {"by": k.by, "at": k.at, **({"note": k.note} if k.note else {})}
            for s in STAGES
            if (k := skips.get(s)) is not None
        },
    }
    if signoff is not None:
        body["signoff"] = {
            "by": signoff.by,
            "at": signoff.at,
            "state_hash": signoff.state_hash,
            "attestations_hash": signoff.attestations_hash,
            **({"note": signoff.note} if signoff.note else {}),
            "counts": {k: signoff.counts[k] for k in SIGNOFF_COUNTS if k in signoff.counts},
        }
    if drc_exclusions:
        body["drc_exclusions"] = [
            {
                "id": x.id,
                "type": x.type,
                "refs": list(x.refs),
                "items": list(x.items),
                "by": x.by,
                "at": x.at,
                "reason": x.reason,
            }
            for x in sorted(drc_exclusions, key=lambda x: x.id)
        ]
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


def set_signoff(board: Path, signoff: Signoff) -> None:
    """Record a person's sign-off (the caller checked the name and the state hash)."""
    state = load_state(board)
    _write(state_path(board), dumps(state.skipped, signoff, state.drc_exclusions))


def set_exclusions(board: Path, exclusions: Sequence[DrcExclusion]) -> None:
    state = load_state(board)
    _write(state_path(board), dumps(state.skipped, state.signoff, exclusions))


def now() -> str:
    return _now()


def set_skip(
    board: Path, stage: str, *, by: str | None, note: str = "", skip: bool = True, at: str | None = None
) -> dict[str, Skip]:
    """Skip (or, with ``skip=False``, un-skip) a stage and write the file; returns the new skips."""
    if stage not in STAGES:
        raise StateError(f"unknown stage {stage!r}; stages: {', '.join(STAGES)}")
    if stage not in SKIPPABLE:
        raise StateError(f"the {stage} stage cannot be skipped")
    state = load_state(board)
    skips = dict(state.skipped)
    if skip:
        if not by or not by.strip():
            raise StateError("a skip records who skipped: give a name")
        skips[stage] = Skip(by.strip(), at or _now(), note.strip()[:MAX_NOTE])
    else:
        skips.pop(stage, None)
    _write(state_path(board), dumps(skips, state.signoff, state.drc_exclusions))
    return skips
