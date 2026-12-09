"""One site search for moving a footprint out of HARD violations (pure; used by the placer and the daemon).

Candidates are grid points on square rings around a centre, nearest ring first, each at every rotation of
the caller's list. For each candidate the caller's cheap ``prefilter`` runs first, then the HARD rules'
change is the truth: a candidate is accepted only when the HARD key gets strictly better, so a legalise
never makes HARD worse. With ``clear`` (the row's HARD involvement per rule now) a candidate must also
leave the row in no HARD violation at all. Among the accepted candidates of the first ring that has one
the lowest ``(hard count, hard magnitude, soft + shaping)`` change wins, ties by enumeration order.

The search is bounded by counts only (exact checks, enumerated points, optional work units), never by
time, so its result is the same on every machine.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np

from copperlint.rules.base import Move
from copperlint.solver.evaluate import Evaluator

STOP_POLL = 2048
"""Enumerated points between two polls of ``stop`` (a count, so the poll itself is deterministic)."""

__all__ = ["Site", "clears", "ring_points", "search_site"]

Status = Literal["found", "none", "budget", "spent"]
PosRot = tuple[int, int, int]


def ring_points(k: int) -> Iterable[tuple[int, int]]:
    """Integer points on the square ring of radius ``k`` from the north-west corner, clockwise (y down)."""
    if k == 0:
        yield (0, 0)
        return
    for i in range(-k, k):
        yield (i, -k)
    for j in range(-k, k):
        yield (k, j)
    for i in range(k, -k, -1):
        yield (i, k)
    for j in range(k, -k, -1):
        yield (-k, j)


@dataclass(frozen=True, slots=True)
class Site:
    """Outcome of one search. ``pose`` is ``(x, y, rot)`` when ``status`` is ``found``.

    ``budget``: a count budget ran out; ``spent``: the caller's ``spend`` hook refused; ``none``: no ring
    up to the radius holds an accepted candidate. ``checks`` is the number of exact HARD checks used and
    ``work_left`` what remains of the work budget."""

    status: Status
    pose: PosRot | None
    checks: int
    work_left: int


def clears(ev: Evaluator, rules: Sequence[str], move: Move, clear: Mapping[str, int]) -> bool:
    """``move`` is a legal site: the row takes part in no HARD violation after it and the HARD key does not
    get worse. Moving one row changes only the violations it takes part in, so per rule the count after is
    the count now plus the delta. Rules are asked cheapest first and the first failing rule ends the check."""
    dc = dm = 0
    for rid in rules:
        d = ev.rule_delta(rid, move)
        if clear.get(rid, 0) + d.hard_count != 0:
            return False
        dc += d.hard_count
        dm += d.hard_magnitude
    return (dc, dm) < (0, 0) or not clear


def search_site(
    ev: Evaluator,
    row: int,
    *,
    centre: tuple[int, int],
    rots: Sequence[int],
    spacing: int,
    rings: int,
    ring: Callable[[int], Iterable[tuple[int, int]]] = ring_points,
    prefilter: Callable[[int, int, int], bool] | None = None,
    ring_mask: Callable[[Sequence[tuple[int, int]]], Sequence[int] | None] | None = None,
    charge: Callable[[int, int, int], int] | None = None,
    max_checks: int,
    max_enum: int | None = None,
    work_budget: int | None = None,
    spend: Callable[[], bool] | None = None,
    stop: Callable[[], bool] | None = None,
    clear: Mapping[str, int] | None = None,
    must_move: bool = False,
    shaping_scale: float = 0.0,
) -> Site:
    """Search around ``centre`` (board-local nm) for a pose of ``row`` that lowers HARD (see the module
    docstring). ``ring(k)`` lists the unit offsets of ring ``k`` and ``spacing`` scales them. ``rots`` are
    tried in order at every point. A candidate equal to the row's current pose is never taken, except in
    ``clear`` mode when the row has no involvement (it is already legal there). ``prefilter(x, y, rot)``
    drops a candidate without cost; ``ring_mask(points)``, when given, answers for a whole ring at once
    (``points`` are absolute ``(x, y)``): one entry per point and rotation, point-major, 0 meaning the
    prefilter would drop it (it must never say 0 for a candidate the prefilter keeps; ``None`` means no
    answer for this ring). Survivors still go through ``prefilter``. ``charge`` prices the exact check in
    work units against ``work_budget``;
    ``spend()`` is called before each exact check and may refuse (``spent``). ``stop()`` is polled every
    ``STOP_POLL`` enumerated points, also those the prefilter drops, and ends the search as ``spent``: it is
    how a wall-clock cap reaches a search that finds no candidate to price. ``must_move`` (with ``clear``):
    the row's current pose is never the answer, even when it is legal there (a row that must leave its pose
    for a reason the HARD rules do not see, such as a fence)."""
    x0, y0, rot0, side = ev.pose(row)
    cx, cy = centre
    rules = ev.hard_rule_ids() if clear is not None else ()
    left_work = work_budget if work_budget is not None else 1 << 62
    checks = 0
    enumerated = 0
    n_rots = len(rots)
    # the row's own pose as a lattice offset (it is checked before the mask, so it is never skipped)
    own: tuple[int, int] | None = None
    if spacing > 0 and (x0 - cx) % spacing == 0 and (y0 - cy) % spacing == 0:
        own = ((x0 - cx) // spacing, (y0 - cy) // spacing)
    own_rots = [r for r, rot in enumerate(rots) if rot == rot0]

    def advance(lo: int, hi: int) -> Site | None:
        """Account the enumerated candidates ``lo + 1 .. hi`` as the per-candidate loop does: the polls of
        ``stop`` at multiples of ``STOP_POLL``, then the enumeration limit."""
        top = hi if max_enum is None else min(hi, max_enum)
        if stop is not None:
            for q in range((lo // STOP_POLL + 1) * STOP_POLL, top + 1, STOP_POLL):
                if q > lo and stop():
                    return Site("spent", None, checks, left_work)
        if max_enum is not None and hi > max_enum:
            return Site("budget", None, checks, left_work)
        return None

    for k in range(rings + 1):
        best: tuple[tuple[int, int, float], int, PosRot] | None = None
        order: int = 0
        offsets: Sequence[tuple[int, int]] = list(ring(k))
        total = len(offsets) * n_rots
        mask: Sequence[int] | None = None
        if ring_mask is not None:
            mask = ring_mask([(cx + i * spacing, cy + j * spacing) for i, j in offsets])
        if mask is None:
            idxs: Iterable[int] = range(total)
        else:
            # only the candidates the mask keeps (and the row's own pose) are visited; the skipped ones are
            # still counted, polled and held to the enumeration limit (``advance``)
            flags = np.asarray(
                bytearray(mask) if isinstance(mask, (bytes, bytearray)) else mask, dtype=np.uint8
            )
            kept: list[int] = np.flatnonzero(flags).tolist()  # pyright: ignore[reportUnknownMemberType]
            if (
                own is not None
                and own_rots
                and (ring is not ring_points or max(abs(own[0]), abs(own[1])) == k)
            ):
                extra = [p * n_rots + r for p, o in enumerate(offsets) if o == own for r in own_rots]
                if extra:
                    kept = sorted(set(kept).union(extra))
            idxs = kept
        done = enumerated
        for c in idxs:
            e = enumerated + c + 1
            if e - 1 > done:
                halt = advance(done, e - 1)
                if halt is not None:
                    return halt
            done = e
            if max_enum is not None and e > max_enum:
                return Site("budget", None, checks, left_work)
            if stop is not None and e % STOP_POLL == 0 and stop():
                return Site("spent", None, checks, left_work)
            p, r = divmod(c, n_rots)
            i, j = offsets[p]
            x, y, rot = cx + i * spacing, cy + j * spacing, rots[r]
            if (x, y, rot) == (x0, y0, rot0):
                if clear is not None and not clear and not must_move:
                    return Site("found", (x, y, rot), checks, left_work)
                continue
            if mask is not None and not mask[c]:
                continue
            if prefilter is not None and not prefilter(x, y, rot):
                continue
            if checks >= max_checks or left_work <= 0:
                return Site("budget", None, checks, left_work)
            if spend is not None and not spend():
                return Site("spent", None, checks, left_work)
            checks += 1
            if charge is not None:
                left_work -= charge(x, y, rot)
            move = Move((row,), (x,), (y,), (rot,), (side,))
            if clear is not None:
                if not clears(ev, rules, move, clear):
                    continue
            elif ev.hard_delta(move) >= (0, 0):
                continue
            ev_ = ev.evaluate(move, exact=False, shaping=shaping_scale > 0)
            cost = (ev_.dc, ev_.dm, ev_.dsoft + shaping_scale * ev_.dshape)
            order += 1
            if best is None or cost < best[0]:
                best = (cost, order, (x, y, rot))
        end_ = enumerated + total
        if end_ > done:
            halt = advance(done, end_)
            if halt is not None:
                return halt
        enumerated = end_
        if best is not None:
            return Site("found", best[2], checks, left_work)
    return Site("none", None, checks, left_work)
