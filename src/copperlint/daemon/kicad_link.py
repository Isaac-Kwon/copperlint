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


def sheet_of(static: BoardStatic) -> dict[str, str]:
    """``footprint uuid -> sheet id`` of every part that is on a sheet."""
    return {
        static.footprints[r].fp_uuid: sheet_id(path)
        for path, rows in sheet_parts(static).items()
        for r in rows
    }


def is_echo(
    selection: Sequence[str],
    echo: tuple[tuple[str, ...], float] | None,
    now: float,
    sheets: Mapping[str, str] | None = None,
) -> bool:
    """Whether ``selection`` is copperlint's own select seen back: the same set, or (eeschema shows one sheet
    and sends back only that sheet's parts) all of one sheet's parts of it. With ``sheets`` a smaller set
    counts only when it is exactly that: a pick of one of several selected parts on a sheet is a real pick."""
    if echo is None or now - echo[1] > ECHO_S:
        return False
    mine = set(echo[0])
    got = set(selection)
    if got == mine:
        return True
    if not got or not got <= mine:
        return False
    if sheets is None:
        return True
    on = {sheets.get(u) for u in got}
    if None in on:  # a part with no sheet: nothing says which sheet eeschema showed
        return True
    if len(on) != 1:
        return False
    return got == {u for u in mine if sheets.get(u) in on}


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
    if not rows:  # an id of the board digest is the last segment of a nested sheet's id
        found = sorted({sheet_id(p) for p in by if sheet_id(p).rsplit("/", 1)[-1] == sheet})
        if len(found) > 1:
            raise ServiceError(
                "invalid_arguments",
                f"sheet {sheet!r} is on several sheet instances; use one of the full ids",
                details={"candidates": found},
            )
        rows = {r for p, listed in by.items() if sheet_id(p) in found for r in listed}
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
