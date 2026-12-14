"""KiCad's selection as copperlint reads and sets it. Pure.

There is no schematic call: with both editors opened from the KiCad project manager, KiCad's own
cross-probing carries a pick in the schematic into the board selection, and a board selection into the
schematic, one sheet at a time.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from copperlint.core.model import BoardStatic
from copperlint.daemon.errors import ServiceError
from copperlint.intent.assembly import model
from copperlint.intent.assembly.tree import sheet_id, sheet_label, sheet_parts

ECHO_S: Final = 1.0
"""A selection copperlint set is recognised as its own when it is seen back within this time."""
SCHEMATIC_EVERY_S: Final = 10.0
"""How often a live session asks whether a schematic is open in the same KiCad."""


def is_echo(selection: Sequence[str], echo: tuple[tuple[str, ...], float] | None, now: float) -> bool:
    """Whether ``selection`` is copperlint's own select seen back: the same set, or a part of it (eeschema
    shows one sheet and may send back only that sheet's parts)."""
    if echo is None or now - echo[1] > ECHO_S:
        return False
    mine = set(echo[0])
    got = set(selection)
    return got == mine or (bool(got) and got <= mine)


def cluster_ids(doc: Mapping[str, Any] | None, static: BoardStatic, cluster: str) -> list[str]:
    """The ids of the parts of ``cluster`` and of every cluster below it that are on the board."""
    if doc is None:
        raise ServiceError("no_plan", "there is no assembly plan")
    try:
        plan = model.normalize(doc, static)
    except model.PlanError as exc:
        raise ServiceError("no_plan", f"the assembly plan cannot be read: {exc.message}") from exc
    clusters: dict[str, dict[str, Any]] = {c["id"]: c for c in plan["clusters"]}
    if cluster not in clusters:
        raise ServiceError("unknown_cluster", f"no cluster {cluster!r}")
    kids: dict[str, list[str]] = {}
    for cid, c in clusters.items():
        if c.get("parent") is not None:
            kids.setdefault(c["parent"], []).append(cid)
    out: list[str] = []
    todo = [cluster]
    while todo:
        cid = todo.pop(0)
        out.extend(m["id"] for m in clusters[cid]["members"] if m["id"] in static.index)
        todo.extend(sorted(kids.get(cid, [])))
    return out


def on_sheet(static: BoardStatic, uuids: Sequence[str], sheet: str) -> list[str]:
    """The footprints of ``uuids`` on the sheet instance with id ``sheet``."""
    by = sheet_parts(static)
    rows = {r for path, listed in by.items() if sheet_id(path) == sheet for r in listed}
    if not rows:
        raise ServiceError("invalid_arguments", f"no sheet {sheet!r} with parts")
    wanted = {static.footprints[r].fp_uuid for r in rows}
    return [u for u in uuids if u in wanted]


def sheet_counts(static: BoardStatic, uuids: Sequence[str]) -> list[dict[str, Any]]:
    """``[{sheet, name, n}]`` of the parts in ``uuids`` by sheet instance, in sheet path order. Board-only
    parts have no sheet."""
    picked = set(uuids)
    out: list[dict[str, Any]] = []
    for path, rows in sorted(sheet_parts(static).items()):
        n = sum(1 for r in rows if static.footprints[r].fp_uuid in picked)
        if n:
            out.append({"sheet": sheet_id(path), "name": sheet_label(static, rows), "n": n})
    return out
