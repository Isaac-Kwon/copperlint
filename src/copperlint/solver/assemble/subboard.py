"""Sub-board frame for staging one cluster, and the cluster-local lint over it (pure)."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from copperlint.core.model import BoardStatic, Footprint, Outline, Placement, Polygon, Routing
from copperlint.solver.assemble.routed import routed_hard
from copperlint.solver.evaluate import Evaluator, Key

__all__ = ["SubBoard", "box_polygon", "local_lint", "strip_frozen_intent", "sub_board"]

Box = tuple[int, int, int, int]


def box_polygon(box: Box) -> Polygon:
    x0, y0, x1, y1 = box
    return Polygon(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.int64))


@dataclass(frozen=True, slots=True)
class SubBoard:
    """The cut-down board: only ``rows`` (ascending parent rows), the slot as outline, empty routing.

    Footprint keys are the parent's; sub row ``i`` is parent row ``rows[i]``. Rule areas are dropped, edge
    tabs stripped and anchors / locks left out of intent (``strip_frozen_intent``), so the board-frame rules
    (HARD-ANCHOR, HARD-EDGE-TAB, HARD-KEEPOUT) have nothing to report; HARD-OUTLINE means "inside the slot".
    """

    static: BoardStatic
    facts: Mapping[str, Any]
    placement: Placement
    routing: Routing
    rows: tuple[int, ...]

    def sub_row(self, parent_row: int) -> int:
        return self.rows.index(parent_row)


def strip_frozen_intent(intent: Mapping[str, Any]) -> dict[str, Any]:
    """Intent without ``anchors`` and ``locks`` (their frozen state is passed explicitly)."""
    return {k: v for k, v in intent.items() if k not in ("anchors", "locks")}


def _ids(entry: Any) -> list[str]:
    out: list[str] = []
    if isinstance(entry, Mapping):
        if "id" in entry:
            out.append(str(entry["id"]))  # pyright: ignore[reportUnknownArgumentType]
        for v in entry.values():  # pyright: ignore[reportUnknownVariableType]
            if isinstance(v, Mapping):
                out += _ids(v)
    return out


def _restrict_facts(facts: Mapping[str, Any], keys: set[str], strict: bool) -> dict[str, Any]:
    out: dict[str, Any] = dict(facts)
    out["slot_outline"] = True  # the outline is a building slot, not a board edge (EDGE-COPPER)
    out["components"] = [c for c in facts.get("components", ()) if str(c["id"]) in keys]
    decaps: list[dict[str, Any]] = []
    for d in facts.get("decap_candidates", ()):
        if str(d["component"]["id"]) not in keys:
            continue
        pins = [p for p in d.get("pins", ()) if str(p["id"]) in keys]
        if pins and (not strict or len(pins) == len(d.get("pins", ()))):
            decaps.append({**d, "pins": pins})
    out["decap_candidates"] = decaps
    xt: list[dict[str, Any]] = []
    for c in facts.get("crystals", ()):
        if str(c["component"]["id"]) in keys:
            caps = [k for k in c.get("load_caps", ()) if str(k["id"]) in keys]
            if not strict or len(caps) == len(c.get("load_caps", ())):
                xt.append({**c, "load_caps": caps})
    out["crystals"] = xt
    for name in ("connectors", "diff_pair_candidates", "unknowns"):
        if name in facts:
            out[name] = [e for e in facts[name] if all(i in keys for i in _ids(e)) and _ids(e)]
    return out


def sub_board(
    static: BoardStatic,
    placement: Placement,
    facts: Mapping[str, Any],
    rows: Sequence[int],
    slot_box_nm: Box,
    *,
    poses: Mapping[int, tuple[int, int, int]] | None = None,
    strict: bool = True,
) -> SubBoard:
    """Cut ``rows`` out of the board. Nets are cut to the pads left (a net with one pad left is dropped from
    that pad, unless that would leave the part with no net at all: a part with no pad on a net reads as a
    marker, which HARD-OVERLAP exempts unless it is a mounting hole, so the local lint would miss its
    overlaps); net kinds, classes and plane flags stay those of the full board. ``poses`` overrides the pose
    of parent rows
    (``(x, y, rot)``, board-local nm / mdeg). ``strict``: a decap candidate or crystal stays only when every
    part it names is in (so the local lint equals the full lint of the members); otherwise it stays with the
    parts that are in (a packing target, the lint may then be stricter)."""
    keep = sorted(set(rows))
    count: dict[str, int] = {}
    for r in keep:
        for p in static.footprints[r].pads:
            if p.net is not None:
                count[p.net] = count.get(p.net, 0) + 1
    fps: list[Footprint] = []
    for r in keep:
        fp = static.footprints[r]
        pads = tuple(
            replace(p, net=None) if p.net is not None and count.get(p.net, 0) < 2 else p for p in fp.pads
        )
        if all(p.net is None for p in pads):
            pads = fp.pads
        fps.append(replace(fp, pads=pads, edge_tab=None))
    sub = BoardStatic(tuple(fps), static.nets, static.stackup, (), static.origin, static.grid_origin)
    idx = np.array(keep, dtype=np.int64)
    x, y, rot = placement.x[idx].copy(), placement.y[idx].copy(), placement.rot[idx].copy()
    for i, r in enumerate(keep):
        if poses is not None and r in poses:
            x[i], y[i], rot[i] = poses[r]
    pl = Placement(
        x,
        y,
        rot,
        placement.side[idx],
        placement.locked[idx],
        Outline(box_polygon(slot_box_nm)),
    )
    keys = {static.footprints[r].key for r in keep}
    return SubBoard(sub, _restrict_facts(facts, keys, strict), pl, Routing(), tuple(keep))


def local_lint(ev: Evaluator, member_keys: Collection[str]) -> tuple[Key, dict[str, tuple[int, int, float]]]:
    """Cluster-local lint of the evaluator's current placement: HARD findings that touch a member (a
    finding against a part outside the cluster still counts: it is the cluster's to fix), SOFT findings
    whose parts are all members. Returns the score key ``(hard_count, hard_magnitude_nm, soft)`` and, per
    rule, ``(count, magnitude_nm, weighted soft)``."""
    keys = set(member_keys)
    weights = ev.weights
    counts: dict[str, list[float]] = {}
    hard_terms: list[tuple[int, int]] = []
    soft_terms: list[float] = []
    for rule, v in ev.tagged_violations():
        row = counts.setdefault(rule.id, [0.0, 0.0, 0.0])
        if rule.tier == "HARD":
            if any(i in keys for i in v.ids):
                row[0] += 1
                row[1] += v.magnitude or 0
                hard_terms.append((1, v.magnitude or 0))
        elif v.ids and all(i in keys for i in v.ids):
            term = (v.cost or 0.0) * weights.get(rule.id, 0.0)
            row[0] += 1
            row[2] += term
            soft_terms.append(term)
    for v in routed_hard(ev):  # the routed HARD rules the loop leaves out, as the full lint counts them
        if any(i in keys for i in v.ids):
            row = counts.setdefault(v.rule, [0.0, 0.0, 0.0])
            row[0] += 1
            row[1] += v.magnitude or 0
            hard_terms.append((1, v.magnitude or 0))
    by_rule = {k: (int(c[0]), int(c[1]), c[2]) for k, c in sorted(counts.items()) if c[0]}
    key: Key = (
        len(hard_terms),
        sum(m for _, m in hard_terms),
        math.fsum(soft_terms),
    )
    return key, by_rule
