"""``FlowInputs`` from what the caller already has: the board model, the last lint report, the intent file.

No file access here: the command line (``copperlint.flow.cli``) and the daemon read the files and pass the
results in, so the two judge a board the same way.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from copperlint.core.geometry import point_in, to_board
from copperlint.core.model import BoardStatic, Placement
from copperlint.core.units import nm_to_mm
from copperlint.flow.model import DEFAULT_ASSEMBLE_MIN_PARTS, AssemblyInputs, EdgeTab, FlowInputs, Mode, Skip
from copperlint.flow.signoff import Signoff
from copperlint.intent.entries import as_map, entries_by_ref, priorities_status, status_of
from copperlint.intent.found import found_placement
from copperlint.io.documents import DocInfo
from copperlint.rules.builtin._edge_tab import bulges_out, edge_distance, measure, tab_points, tip_index
from copperlint.rules.builtin._outline import OutlineIndex

EDGE_TOL_NM = 50_000
"""How close a tab end or tip must be to the outline to count as on it (HARD-EDGE-TAB's default)."""
BOARD_ONLY = "board_only"


def _inside(idx: OutlineIndex, p: tuple[int, int]) -> bool:
    if point_in(p, idx.outline.outer) < 0:
        return False
    return all(point_in(p, h) <= 0 for h in idx.outline.holes)


def off_board(static: BoardStatic, placement: Placement) -> list[str]:
    """Movable parts that sit wholly off the board: origin and every pad centre outside the outline region.

    Edge connectors with a tab are judged by the tab instead (their origin often lies past the edge)."""
    return sorted(static.footprints[i].ref for i in off_board_rows(static, placement))


def off_board_rows(static: BoardStatic, placement: Placement) -> list[int]:
    """Rows of ``off_board``: parts parked beside the board rather than placed on it."""
    idx = OutlineIndex(placement.outline)
    out: list[int] = []
    for i, fp in enumerate(static.footprints):
        if bool(placement.locked[i]) or fp.edge_tab is not None:
            continue
        x, y, rot, side = (
            int(placement.x[i]),
            int(placement.y[i]),
            int(placement.rot[i]),
            int(placement.side[i]),
        )
        if _inside(idx, (x, y)):
            continue
        if fp.pads:
            centres = to_board(np.array([p.at for p in fp.pads], dtype=np.int64), x, y, rot, side)
            if any(_inside(idx, (int(a), int(b))) for a, b in centres.tolist()):
                continue
        out.append(i)
    return out


def edge_tabs(static: BoardStatic, placement: Placement, tol: int = EDGE_TOL_NM) -> list[EdgeTab]:
    """Every part with an Edge.Cuts tab or notch: on the edge yet, and whether the outline runs around it."""
    idx = OutlineIndex(placement.outline)
    ox, oy = static.origin
    out: list[EdgeTab] = []
    for i, fp in enumerate(static.footprints):
        if fp.edge_tab is None:
            continue
        pts = tab_points(
            fp, int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i])
        )
        if len(pts) < 3:
            continue
        m = measure(idx, pts, tip_index(fp.edge_tab), bulges_out(fp))
        joined = all(edge_distance(idx, p)[0] <= tol for p in pts)
        a, b = pts[0], pts[-1]
        ends = (
            (nm_to_mm(a[0] + ox), nm_to_mm(a[1] + oy)),
            (nm_to_mm(b[0] + ox), nm_to_mm(b[1] + oy)),
        )
        out.append(EdgeTab(fp.ref, joined, m.shortfall(tol) == 0, ends))
    return sorted(out, key=lambda t: t.ref)


def intent_counts(doc: Mapping[str, Any]) -> tuple[int, int]:
    """``(proposed, approved)`` entries of an intent document (priorities count as one entry)."""
    proposed = approved = 0
    for e in entries_by_ref(doc).values():
        s = status_of(e.entry)
        if s == "proposed":
            proposed += 1
        elif s == "approved":
            approved += 1
    ps = priorities_status(doc)
    if ps == "proposed":
        proposed += 1
    elif ps == "approved":
        approved += 1
    return proposed, approved


def key_part_rows(static: BoardStatic, records: Sequence[DocInfo]) -> list[dict[str, Any]]:
    """The part groups with an IC, as ``copperlint documents missing`` lists them."""
    from copperlint.intent.facts import classify_role
    from copperlint.tools.documents_cli import missing_rows

    ics = {fp.ref for fp in static.footprints if classify_role(fp) == "ic"}
    return [r for r in missing_rows(static, records, all_parts=False) if ics & set(r["refs"])]


def movable_count(static: BoardStatic, placement: Placement) -> int:
    """Movable parts that still lie off the board (not locked, not an edge connector tab): what the
    ``assemble`` stage counts, so a board that is already placed does not stay on ``assemble``."""
    return len(off_board_rows(static, placement))


def unlocked_count(static: BoardStatic, placement: Placement) -> int:
    """Parts the placer may move wherever they stand: not locked, not an edge connector tab."""
    return sum(
        1 for i, fp in enumerate(static.footprints) if not bool(placement.locked[i]) and fp.edge_tab is None
    )


def _plan_placement(doc: Mapping[str, Any]) -> str:
    from copperlint.intent.assembly.params import ParamError, from_doc

    try:
        return from_doc(doc.get("params")).placement
    except ParamError:
        return "trusted"


def assembly_inputs(path: str | None, doc: Mapping[str, Any] | None) -> AssemblyInputs | None:
    """``AssemblyInputs`` of a parsed assembly plan; ``None`` when the caller does not look for one."""
    if path is None and doc is None:
        return None
    if doc is None:
        return AssemblyInputs(path=path, exists=False)
    from copperlint.intent.assembly.model import summary

    s = summary(doc)
    return AssemblyInputs(
        path=path,
        exists=True,
        counts=dict(s["counts"]),
        review_effective=str(s["review"]),
        placement=_plan_placement(doc),
    )


def assemble_min_parts(doc: Mapping[str, Any] | None) -> int:
    """The plan's ``params.assemble_min_parts``, else the default."""
    if doc is None:
        return DEFAULT_ASSEMBLE_MIN_PARTS
    from copperlint.intent.assembly.params import from_doc

    return from_doc(doc.get("params")).assemble_min_parts


def hard_by_rule(body: Mapping[str, Any]) -> dict[str, int]:
    """Counts of the HARD rules in a lint report body (HARD rows carry a magnitude, SOFT rows a cost)."""
    by_rule = as_map(as_map(body.get("summary")).get("by_rule"))
    return {
        str(r): int(as_map(v).get("count", 0))
        for r, v in by_rule.items()
        if "magnitude" in as_map(v) and int(as_map(v).get("count", 0))
    }


def build(
    *,
    mode: Mode,
    board_path: str | None,
    intent_path: str | None,
    static: BoardStatic,
    placement: Placement,
    warnings: Sequence[str],
    report_body: Mapping[str, Any],
    intent_doc: Mapping[str, Any] | None,
    intent_errors: int,
    records: Sequence[DocInfo],
    drc_hard: int | None,
    skipped: Mapping[str, Skip],
    assembly_path: str | None = None,
    assembly_doc: Mapping[str, Any] | None = None,
    drc_excluded: int = 0,
    signoff: Signoff | None = None,
) -> FlowInputs:
    """``warnings``: the reader's warning kinds (``outline_missing`` when there is no Edge.Cuts outline).
    ``unlinked`` lists parts with copper on a net but no schematic symbol (logos and mounting holes are not
    listed)."""
    used = {p.net for fp in static.footprints for p in fp.pads if p.net}
    unlinked = sorted(
        fp.ref
        for fp in static.footprints
        if fp.symbol_path is None and BOARD_ONLY not in fp.attributes and any(p.net for p in fp.pads)
    )
    keys = key_part_rows(static, records)
    summary = as_map(report_body.get("summary"))
    doc = intent_doc or {}
    proposed, approved = intent_counts(doc)
    fab = as_map(doc.get("project")).get("fab_profile")
    return FlowInputs(
        mode=mode,
        board_path=board_path,
        intent_path=intent_path,
        footprints=len(static.footprints),
        unlinked=tuple(unlinked),
        nets=len(used),
        outline="outline_missing" not in warnings,
        off_board=tuple(off_board(static, placement)),
        fab_profile=str(fab) if isinstance(fab, str) and fab else None,
        key_parts=len(keys),
        missing_docs=tuple(str(r["part"]) for r in keys if r["status"] == "missing"),
        intent_exists=intent_doc is not None,
        proposed=proposed,
        approved=approved,
        intent_errors=intent_errors,
        hard=int(summary.get("hard", 0)),
        hard_rules=hard_by_rule(report_body),
        soft_cost=float(summary.get("soft_cost", 0.0)),
        edge_tabs=tuple(edge_tabs(static, placement)),
        drc_hard=drc_hard,
        skipped=dict(skipped),
        movable=movable_count(static, placement),
        assembly=assembly_inputs(assembly_path, assembly_doc),
        assemble_min_parts=assemble_min_parts(assembly_doc),
        found_placement=found_placement(intent_doc),
        unlocked=unlocked_count(static, placement),
        drc_excluded=drc_excluded,
        signoff=signoff,
        state_hash=str(report_body.get("state_hash", "")),
        attestations_hash=str(as_map(report_body.get("inputs")).get("attestations_hash", "")),
    )
