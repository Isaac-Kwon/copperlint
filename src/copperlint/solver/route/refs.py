"""Reference-plane prices for the router: what a fast or medium net pays where its detour leaves its plane.

With partition zones the router sends a net round a zone; this module makes that detour pay what the lint
would report for it, and nothing else (the router optimises only reported quantities):

* ``gap`` (RET-PATH): a track cell over no reference plane, on a layer that has one. A cell is covered when a
  plane-net zone outline on a qualifying adjacent layer holds its centre and it is not on the border between
  two plane nets (a split: both sides of the border are gap cells, so a diagonal step cannot jump it). A
  layer's adjacent layer qualifies when its plane outlines cover at least ``min_ref_coverage`` of the board's
  cells. The outlines are what KiCad fills, so the plan does not wait for a refill; antipads, thermal reliefs
  and the escape allowance around pads are not modelled.
* ``layer`` (STACK-REF): a track layer with no qualifying adjacent plane. Only a via landing on it is priced:
  the rule reports one cost per layer over all the nets it judges, so a net's own share is not a quantity.
  Not built when every track layer would be priced (a board with no plane gains nothing from it).
* ``via`` (RET-VIA): a via between two track layers that both have a reference and share none (with
  ``common_reference: exempt``), and a via between such a layer and a layer that takes no track (so a change
  cannot hop through a pour-only plane unpriced). Per cell the cost the rule would report for a via there: 0
  when ``min_return_vias`` eligible return vias (ground or plane-net vias spanning the reference layers, the
  fanout's vias, THT pads of those nets) lie within ``max_return_via_mm``, else the distance to the needed one
  over the radius (twice the radius when there are too few), weighted.

Per net a bit per term, only for nets the rule judges (its own scope) that are fast or medium
(``_signal.speed_rank`` 2 or 3) or that an approved ``net_signals`` record brings into the rule's scope
(``_signal.record_scope`` with the rule's ``scope_max_rise_ps``, whatever their rank), never for poured
nets, and not for a net whose limits of the term differ from the board's (one field cannot follow them;
noted). Nets a rule judges by name or class at speed rank 0 or 1 (RET-PATH's analog inputs) are not
priced. Weights and parameters come from the engine's ``active_rules`` as in the lint run; a rule that is
off or cannot run gives no term.

Search prices are in via costs: one weighted reported cost unit costs one via (the plan's via cost). The
kernel's key adds the reported costs it can measure on a route to ``soft`` (``negotiate._ref_soft``).
``RefPlan.section`` is the ``REFS`` payload (tag 6) for a kernel call; it is empty when no net of the call is
judged, so that call is as it was.

Core purity: no KiCad, network or file-writing module; integers only in the cells and prices.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from copperlint.copper import CopperModel
from copperlint.core.model import BoardStatic, PadKind, Placement, Polygon, Routing
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import Param, RuleContext
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin import _signal, ret_path, ret_via, stack_ref
from copperlint.rules.builtin._signal import record_scope
from copperlint.rules.engine import ActiveRule
from copperlint.rules.params import OverrideIndex, net_key, with_overrides
from copperlint.solver.pour import PourZone
from copperlint.solver.route.grid import Grid
from copperlint.solver.route.key import LIM
from copperlint.solver.route.zones import MAX_FACTOR, Q16, active_of, polygon_mask, rule_ctx, to_runs, w_q16

REFS_TAG: Final = 6
"""Tag of the ``REFS`` aux section."""
REF_GAP: Final = 1
REF_LAYER: Final = 2
REF_VIA: Final = 4
MIN_RANK: Final = 2
"""Fast (3) and medium (2) nets are priced; a slow or quiet net detours as before."""
_CELLS_X_RETURNS: Final = 1 << 22
"""Cells times return vias per block of the return-via distance pass: about 32 MB per int64 temporary."""


@dataclass(frozen=True, slots=True)
class RefPlan:
    """The reference prices of one routing call, ready to serialise."""

    head: tuple[int, ...]
    """The ``REFS`` payload words before the per-net masks."""
    masks: tuple[int, ...]
    """Per net (in the plan's net order) its bits."""
    gap_cells: int
    flat_layers: tuple[str, ...]
    """Track layers priced for STACK-REF (no reference plane)."""
    via_pairs: tuple[tuple[str, str], ...]
    """Layer pairs whose vias are priced for RET-VIA."""
    field_cells: int
    """Cells where a judged via would be reported."""
    weights: Mapping[str, int]
    """Rule -> weight in Q16 of the terms built."""
    notes: tuple[str, ...]

    def section(self, indices: Sequence[int] | None = None) -> list[int]:
        """``[tag, length, *payload]`` for a kernel call on the nets ``indices`` (default all); empty when no
        net of the call has a bit."""
        masks = list(self.masks) if indices is None else [self.masks[i] for i in indices]
        if not any(masks):
            return []
        return [REFS_TAG, len(self.head) + len(masks), *self.head, *masks]

    def summary(self, names: Sequence[str]) -> dict[str, Any]:
        """Counts for a report: JSON-able, deterministic. ``names``: the plan's net names (mask order)."""
        per = {"gap": REF_GAP, "layer": REF_LAYER, "via": REF_VIA}
        return {
            "nets": {
                k: sorted(n for n, m in zip(names, self.masks, strict=True) if m & b) for k, b in per.items()
            },
            "gap_cells": self.gap_cells,
            "flat_layers": list(self.flat_layers),
            "via_pairs": [list(p) for p in self.via_pairs],
            "field_cells": self.field_cells,
            "notes": list(self.notes),
        }


def _usable(act: ActiveRule) -> bool:
    """A rule that runs, or one that only lacks what routing and its pours are about to produce."""
    if act.status == "ran":
        return True
    return act.status == "not_applicable" and not (act.rule.needs - {"tracks", "vias", "zones"})


def _own_limit(ctx: RuleContext, params: Mapping[str, Param], names: Sequence[str], net: str) -> bool:
    """The net has a limit of its own for one of ``names`` (a per-net override of the board's value)."""
    return any(
        ctx.limit_for(p, params, (net_key(net),)).value != ctx.limit_for(p, params).value for p in names
    )


def _clamp(v: int, hi: int) -> int:
    return max(0, min(v, hi))


def _isqrt(d2: NDArray[np.int64]) -> NDArray[np.int64]:
    """Exact floor square roots of non-negative int64 values below 2^62."""
    s = np.floor(np.sqrt(d2.astype(np.float64))).astype(np.int64)
    s -= (s * s > d2).astype(np.int64)
    s += ((s + 1) * (s + 1) <= d2).astype(np.int64)
    return s


def _layer_cover(
    grid: Grid,
    model: CopperModel,
    routing: Routing,
    pours: Sequence[PourZone],
    plane: frozenset[str],
    notes: list[str],
) -> dict[int, NDArray[np.int32]]:
    """Per model layer with plane copper, per cell the id (1..) of the plane net whose highest-priority
    outline holds the cell centre, 0 where none does."""
    ids = {n: i + 1 for i, n in enumerate(sorted(plane))}
    found: dict[int, list[tuple[int, int, Polygon]]] = {}
    hatched: set[str] = set()
    for z in routing.zones:
        if z.teardrop or z.net not in plane:
            continue
        names = model.layers if "*.Cu" in z.layers else z.layers
        for name in names:
            li = model.layer_of(name)
            if li is None:
                continue
            if z.hatched:
                hatched.add(name)
                continue
            found.setdefault(li, []).append((z.priority, ids[z.net], z.outline))
    for pz in pours:
        li = model.layer_of(pz.layer)
        if li is None or pz.net not in plane or len(pz.outline) < 3:
            continue
        pts = np.array(pz.outline, dtype=np.int64)
        found.setdefault(li, []).append((pz.priority, ids[pz.net], Polygon(pts)))
    for name in sorted(hatched):
        notes.append(f"{name}: a hatched plane zone is not a reference here")
    out: dict[int, NDArray[np.int32]] = {}
    for li, rows in sorted(found.items()):
        cover: NDArray[np.int32] = np.zeros((grid.ny, grid.nx), dtype=np.int32)
        for _prio, nid, poly in sorted(rows, key=lambda r: (r[0], r[1])):  # higher priority painted last
            cover[polygon_mask((poly,), grid)] = nid
        out[li] = cover
    return out


def _solid(cover: NDArray[np.int32]) -> NDArray[np.bool_]:
    """Covered cells that are not on a border between two plane nets."""
    ny, nx = cover.shape
    padded: NDArray[np.int32] = np.zeros((ny + 2, nx + 2), dtype=np.int32)
    padded[1:-1, 1:-1] = cover
    border = np.zeros((ny, nx), dtype=np.bool_)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy or dx:
                other = padded[1 + dy : 1 + dy + ny, 1 + dx : 1 + dx + nx]
                border |= (other != 0) & (other != cover)
    return (cover != 0) & ~border


def _islands(solid: NDArray[np.bool_]) -> NDArray[np.int64]:
    """8-connected components of ``solid`` (``(ny, nx)``), labelled 1.. in scan order of their first cell; 0
    elsewhere. Union-find over the row runs."""
    ny, nx = solid.shape
    runs: list[tuple[int, int, int]] = []  # (row, i0, i1) inclusive
    row_at: list[int] = []
    for j in range(ny):
        row_at.append(len(runs))
        flat = np.zeros(nx + 2, dtype=np.int8)
        flat[1:-1] = solid[j]
        delta = flat[1:] - flat[:-1]
        starts: list[int] = np.nonzero(delta == 1)[0].tolist()
        ends: list[int] = np.nonzero(delta == -1)[0].tolist()
        runs += [(j, a, b - 1) for a, b in zip(starts, ends, strict=True)]
    row_at.append(len(runs))
    up = list(range(len(runs)))

    def root(k: int) -> int:
        while up[k] != k:
            up[k] = up[up[k]]
            k = up[k]
        return k

    for k, (j, a, b) in enumerate(runs):
        if j == 0:
            continue
        for q in range(row_at[j - 1], row_at[j]):
            _, c, d = runs[q]
            if c <= b + 1 and d >= a - 1:  # touching, diagonals included
                ra, rb = root(k), root(q)
                if ra != rb:
                    up[max(ra, rb)] = min(ra, rb)
    out: NDArray[np.int64] = np.zeros((ny, nx), dtype=np.int64)
    ids: dict[int, int] = {}
    for k, (j, a, b) in enumerate(runs):
        out[j, a : b + 1] = ids.setdefault(root(k), len(ids) + 1)
    return out


def _id_runs(labels: NDArray[np.int64]) -> list[tuple[int, int, int]]:
    """``(start, length, id)`` runs of the non-zero values of a flat label array, ascending."""
    if labels.size == 0:
        return []
    change = labels[1:] != labels[:-1]
    edge: list[int] = (np.nonzero(change)[0] + 1).tolist()
    starts, stops = [0, *edge], [*edge, int(labels.size)]
    return [(a, b - a, int(labels[a])) for a, b in zip(starts, stops, strict=True) if labels[a]]


def _board_mask(placement: Placement, grid: Grid) -> NDArray[np.bool_]:
    inside = polygon_mask((placement.outline.outer,), grid)
    if placement.outline.holes:
        inside &= ~polygon_mask(placement.outline.holes, grid)
    return inside


def build_refs(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    *,
    model: CopperModel,
    grid: Grid,
    layers: Sequence[int],
    track: Sequence[int],
    nets: Sequence[str],
    facts: Mapping[str, Any],
    via_cost: int,
    fab: Mapping[str, Any] | None = None,
    active: Mapping[str, ActiveRule] | None = None,
    overrides: OverrideIndex | None = None,
    pours: Sequence[PourZone] = (),
    returns: Sequence[tuple[str, tuple[int, int], tuple[int, ...]]] = (),
    skip: frozenset[str] = frozenset(),
    via_radius: int = 0,
    terms_off: Mapping[str, Collection[str]] | None = None,
) -> RefPlan | None:
    """The reference prices of one routing call, or None when no net of ``nets`` is judged by a term.

    ``layers`` are the grid's model layer indices, ``track`` the grid layer indices that take tracks, ``nets``
    the plan's net names in kernel order, ``pours`` the zones the router adds (their outlines count as
    planes), ``returns`` extra return vias ``(net, at, model layers spanned)`` (the fanout's), ``skip`` the
    nets that get no bit (poured), ``via_radius`` the largest via radius of the call (added to RET-PATH's
    ``escape_mm``: a gap step that close to the path's vias or ends is not counted), ``terms_off`` per rule
    id (RET-PATH, RET-VIA, STACK-REF) the nets a routing entry's ``terms`` switched that rule's price off for
    (a note per rule says how many). Deterministic: nets in the given order, cells as integers."""
    if len(model.layers) < 2 or not track:
        return None
    base = RuleContext(ret_path.RULE_ID, 1.0, fab or {}, facts=facts)
    acts = {
        rid: active_of(rid, active, intent) for rid in (ret_path.RULE_ID, ret_via.RULE_ID, stack_ref.RULE_ID)
    }
    ctxs = {
        rid: with_overrides(rule_ctx(base, act, intent, overrides), static, intent, mod.PARAMS)
        for (rid, act), mod in zip(acts.items(), (ret_path, ret_via, stack_ref), strict=True)
    }
    # STACK-REF reads its parameters without the intent's per-instance overrides; so does its price
    ctxs[stack_ref.RULE_ID] = rule_ctx(base, acts[stack_ref.RULE_ID], intent, overrides)
    use = {rid: _usable(act) and w_q16(act) > 0 for rid, act in acts.items()}
    if not any(use.values()):
        return None
    speed = _signal.speed_rank(static, intent, replace(base, unknowns=[]))
    free = [n for n in nets if n not in skip]
    fast = {n for n in free if speed.get(n, 0) >= MIN_RANK}
    mods = ((ret_path.RULE_ID, ret_path), (ret_via.RULE_ID, ret_via), (stack_ref.RULE_ID, stack_ref))
    # a net an approved record brings into a rule's scope is priced whatever its rank: with the rule's
    # scope_max_rise_ps raised past the medium bound the rule judges it, so the router prices it too
    records = {
        rid: set(free)
        & record_scope(static, intent, ctxs[rid], float(ctxs[rid].param("scope_max_rise_ps", mod.PARAMS)))
        if use[rid]
        else set[str]()
        for rid, mod in mods
    }
    if not fast and not any(records.values()):
        return None
    notes: list[str] = []
    scope = {
        rid: ((fast | records[rid]) & set(mod.judged_nets(static, intent, ctxs[rid])))
        if use[rid]
        else set[str]()
        for rid, mod in mods
    }
    for rid, _mod in mods:
        gone = scope[rid] & set((terms_off or {}).get(rid, ()))
        if gone:
            scope[rid] -= gone
            notes.append(
                f"{rid}: no reference price for {len(gone)} net(s) (switched off by a routing entry's terms)"
            )
    if not any(scope.values()):
        return None

    plane = rc.plane_nets(ctxs[ret_via.RULE_ID], static)
    kinds = rc.net_kinds(ctxs[ret_via.RULE_ID])
    ground = frozenset(n for n, k in kinds.items() if k == "ground")
    covers = _layer_cover(grid, model, routing, pours, plane, notes)
    board = _board_mask(placement, grid)
    total = int(board.sum())
    if total == 0:
        return None
    nl, n = len(layers), grid.n
    names = [model.layers[b] for b in layers]

    def qualifying(li: int, min_cov: Fraction) -> tuple[int, ...]:
        out: list[int] = []
        for c in model.adjacent_layers(li):
            cov = covers.get(c)
            if cov is not None and Fraction(int(((cov != 0) & board).sum()), total) >= min_cov:
                out.append(c)
        return tuple(out)

    def min_cov_of(rid: str, params: Mapping[str, Param]) -> Fraction:
        return Fraction(str(float(ctxs[rid].param("min_ref_coverage", params))))

    # ---- gap cells (RET-PATH)
    gap: NDArray[np.bool_] = np.zeros((nl, n), dtype=np.bool_)
    island: NDArray[np.int64] = np.zeros((nl, n), dtype=np.int64)
    rp_ctx = ctxs[ret_path.RULE_ID]
    escape = mm_to_nm(float(rp_ctx.param("escape_mm", ret_path.PARAMS))) + via_radius
    rp_w = w_q16(acts[ret_path.RULE_ID])
    min_void = mm_to_nm(float(rp_ctx.limit_for("min_void_run_mm", ret_path.PARAMS).value))
    if scope[ret_path.RULE_ID]:
        need = min_cov_of(ret_path.RULE_ID, ret_path.PARAMS)
        for gl in track:
            refs = qualifying(layers[gl], need)
            if not refs:
                continue
            solid = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
            for r in refs:
                solid |= _solid(covers[r])
            gap[gl] = (board & ~solid).ravel()
            labels = _islands(solid & board)
            island[gl] = (labels + int(island.max()) * (labels > 0)).ravel()
        for net in sorted(scope[ret_path.RULE_ID]):
            if _own_limit(rp_ctx, ret_path.PARAMS, ("min_ref_coverage",), net):
                scope[ret_path.RULE_ID].discard(net)
                notes.append(f"net {net}: no reference-gap price (it has a reference coverage of its own)")
    gap_cells = int(gap.sum())
    if not gap_cells:
        scope[ret_path.RULE_ID] = set()

    # ---- layers without a reference (STACK-REF)
    entry = [0] * nl
    flat: list[str] = []
    if scope[stack_ref.RULE_ID]:
        need = min_cov_of(stack_ref.RULE_ID, stack_ref.PARAMS)
        no_ref = [gl for gl in track if not qualifying(layers[gl], need)]
        if no_ref and len(no_ref) < len(track):
            price = _clamp(w_q16(acts[stack_ref.RULE_ID]) * via_cost // Q16, MAX_FACTOR)
            for gl in no_ref:
                entry[gl] = price
                flat.append(names[gl])
        elif no_ref:
            notes.append("no track layer has a reference plane: no layer price")
    if not any(entry):
        scope[stack_ref.RULE_ID] = set()

    # ---- judged layer changes (RET-VIA)
    vpair = [0] * nl
    pairs: list[tuple[str, str]] = []
    field: NDArray[np.int64] = np.zeros(0, dtype=np.int64)
    rv_ctx = ctxs[ret_via.RULE_ID]
    if scope[ret_via.RULE_ID]:
        need = min_cov_of(ret_via.RULE_ID, ret_via.PARAMS)
        exempt = str(rv_ctx.param("common_reference", ret_via.PARAMS)) == "exempt"
        radius = mm_to_nm(float(rv_ctx.limit_for("max_return_via_mm", ret_via.PARAMS).value))
        count = int(rv_ctx.limit_for("min_return_vias", ret_via.PARAMS).value)
        spans: list[tuple[int, int]] = []
        for a_i, a in enumerate(track):
            ra = qualifying(layers[a], need)
            for b in track[a_i + 1 :]:
                rb = qualifying(layers[b], need)
                if not ra or not rb or (exempt and set(ra) & set(rb)):
                    continue
                vpair[a] |= 1 << b
                vpair[b] |= 1 << a
                pairs.append((names[a], names[b]))
                both = sorted({*ra, *rb})
                spans.append((both[0], both[-1]))
        for net in sorted(scope[ret_via.RULE_ID]):
            if _own_limit(rv_ctx, ret_via.PARAMS, ("max_return_via_mm", "min_return_vias"), net):
                scope[ret_via.RULE_ID].discard(net)
                notes.append(f"net {net}: no return-via price (it has a return-via limit of its own)")
        # a judged change must not dodge its price by hopping through a layer without tracks (a pour-only
        # plane): a via between a judged track layer and such a layer is priced too
        judged_layers = [li for li in track if vpair[li]]
        for t in (li for li in range(nl) if li not in track):
            for a in judged_layers:
                vpair[a] |= 1 << t
                vpair[t] |= 1 << a
        if pairs and scope[ret_via.RULE_ID] and radius > 0:
            field = _field(grid, model, routing, returns, plane | ground, spans, radius, count,
                           w_q16(acts[ret_via.RULE_ID]))  # fmt: skip
        else:
            vpair = [0] * nl
            pairs = []
    if not pairs:
        scope[ret_via.RULE_ID] = set()

    masks = tuple(
        (REF_GAP if net in scope[ret_path.RULE_ID] else 0)
        | (REF_LAYER if net in scope[stack_ref.RULE_ID] else 0)
        | (REF_VIA if net in scope[ret_via.RULE_ID] else 0)
        for net in nets
    )
    if not any(masks):
        return None
    on_gap = bool(scope[ret_path.RULE_ID])
    runs = to_runs(gap) if on_gap else ()
    isles = _id_runs(island.ravel()) if on_gap else []
    gap_mult = _clamp(rp_w * via_cost * grid.p // (Q16 * min_void), MAX_FACTOR)
    gap_entry = _clamp(rp_w * via_cost // Q16, MAX_FACTOR)
    head: list[int] = [grid.p, min(rp_w, LIM), max(min_void, 1), gap_mult, gap_entry, min(escape, LIM)]
    head.append(len(runs))
    for start, length in runs:
        head += [start, length]
    head.append(len(isles))
    for start, length, ident in isles:
        head += [start, length, ident]
    head += entry
    head += vpair
    judged = any(vpair)
    head += [_clamp(via_cost, MAX_FACTOR), n if judged else 0]
    if judged:
        head += field.tolist()
    weights = {
        rid: w_q16(acts[rid])
        for rid, bit in (
            (ret_path.RULE_ID, REF_GAP),
            (stack_ref.RULE_ID, REF_LAYER),
            (ret_via.RULE_ID, REF_VIA),
        )
        if any(m & bit for m in masks)
    }
    return RefPlan(
        tuple(head),
        masks,
        gap_cells if scope[ret_path.RULE_ID] else 0,
        tuple(flat) if scope[stack_ref.RULE_ID] else (),
        tuple(pairs),
        int((field > 0).sum()) if judged else 0,
        weights,
        tuple(notes),
    )


def _field(
    grid: Grid,
    model: CopperModel,
    routing: Routing,
    returns: Sequence[tuple[str, tuple[int, int], tuple[int, ...]]],
    eligible: frozenset[str],
    spans: Sequence[tuple[int, int]],
    radius: int,
    count: int,
    weight: int,
) -> NDArray[np.int64]:
    """Per cell the weighted RET-VIA cost (Q16) of a judged via there: the largest over the judged layer
    pairs (``spans``: the reference layers each pair's return vias must span)."""
    n = grid.n
    out: NDArray[np.int64] = np.zeros(n, dtype=np.int64)
    cells = np.arange(n, dtype=np.int64)
    cx = grid.x0 + (cells % grid.nx) * grid.p
    cy = grid.y0 + (cells // grid.nx) * grid.p
    for lo, hi in sorted(set(spans)):
        need = set(range(lo, hi + 1))
        pts: list[tuple[int, int]] = []
        for net in sorted(eligible):
            for vi in model.net_vias(net):
                via = routing.vias[vi]
                if need <= set(model.via_span(via)):
                    pts.append((int(via.at[0]), int(via.at[1])))
            for ref in model.net_pads(net):
                pc = model.pad(ref)
                if pc.kind is PadKind.THT and need <= set(pc.layers):
                    pts.append((int(pc.center[0]), int(pc.center[1])))
        for net, at, span in returns:
            if net in eligible and need <= set(span):
                pts.append((int(at[0]), int(at[1])))
        if len(pts) < count:
            out = np.maximum(out, 2 * weight)
            continue
        px = np.array([p[0] for p in pts], dtype=np.int64)
        py = np.array([p[1] for p in pts], dtype=np.int64)
        chunk = max(1, _CELLS_X_RETURNS // len(pts))  # bounded memory however many returns there are
        for s in range(0, n, chunk):
            e = min(s + chunk, n)
            d2 = (cx[s:e, None] - px[None, :]) ** 2 + (cy[s:e, None] - py[None, :]) ** 2
            d2.partition(count - 1, axis=1)
            kth = d2[:, count - 1]
            d = _isqrt(kth)
            cost = (d > radius).astype(np.int64) * np.minimum(weight * d // radius, LIM)
            out[s:e] = np.maximum(out[s:e], cost)
    return out


__all__ = ["REFS_TAG", "REF_GAP", "REF_LAYER", "REF_VIA", "RefPlan", "build_refs"]
