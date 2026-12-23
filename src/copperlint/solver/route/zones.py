"""Zones for the router: where a net may not go, built once per call from the intent and the placement.

A zone is a set of grid cells with a layer mask. This module turns what the lint rules already measure into
that model and nothing else, so the router's zones and the lint's findings cannot drift:

* ``partition`` zones: the approved analog / digital partitions with the region PART-AD judges them by
  (``part_ad.zone_layout``), the relation of every net to each (``own``, ``crossing``, ``foreign``, ``none``:
  PART-AD's own foreign list and its pin test), and the crossing windows (``gnd_policy.bridge_windows``:
  boundary components, and ground-domain bridge parts on ``solid_partitioned`` partitions, grown by
  ``bridge_margin_mm``; PART-CROSS's windows, ``gnd_policy.window_rows``).
* ``body`` zones: the courtyards of the AN-DIG-UNDER subjects, closed to the digital nets not attached to
  them (``an_dig_under.subjects`` / ``foreign_digital_nets``).

Per zone three cell sets are computed with an integer scanline (no floats): ``interior`` (cell centre strictly
inside the region, the reading ``Ring.contains(centre) > 0`` gives), ``gate`` (interior cells with an
8-neighbour outside, minus the window cells; a one-cell band a diagonal cannot jump) and ``window`` (cells
inside a boundary courtyard or within the margin of it, ``gnd_policy.Windows.contains``). Cell sets are run
length encoded over the flat cell index ``j * nx + i``.

A foreign net is walled on the interior only: the window cells outside the region stay open to it. The
window runs are in the section for the crossing cost and for validation, not for a wall.

Rules are read as the lint engine reads them: the caller passes the engine's ``active_rules`` result, and the
builder takes each rule's weight, its parameters (ruleset overrides included) and its per-instance overrides
from it. A partition zone is built only for a PART-AD that runs, a body zone only for an AN-DIG-UNDER that
runs (a rule that only lacks tracks, which routing is about to make, counts as running).

Crossing walls follow what the crossing rule (PART-CROSS) judges, while it runs, through
``part_cross.judged_partitions`` (one definition): per partition the outline it measures and the judged
nets, signal, supply and ground alike (a plane or poured net is not judged). ``crossing`` nets, and ``own``
nets of a partition with a drawn outline (``region_mm`` or a split ground), get the gate wall of the
partition's zone. A split-ground partition without ``region_mm`` is crossed on the pour's outline: its
crossing nets go on a zone ``<pid>:outline`` built on that outline (no PART-AD price). Digital signal nets of
parts outside every partition (``unzoned``) go on a twin zone ``<pid>:unzoned`` of an analog partition: no
window, a gate band all round, no PART-AD price. The rule's ``foreign`` nets of such a split outline (where it
differs from PART-AD's region) go on a twin ``<pid>:foreign`` built the same way: the rule allows them no
crossing of the pour's outline at all.

The wall and the count are two cell sets, each wrong only to its safe side. The *wall* (``gate``) is exact:
every move between two neighbouring cells that meets the outline is cut as the crossing rule cuts copper
(``part_cross.cut``), and a move is refused when a point where its copper outside the region meets the outline
lies in no window of the zone's own partition (for an ``unzoned`` zone: when copper inside the region meets
the outline at all). Of a refused move the cell nearer the inside is walled (inside before on the outline
before outside; both when equal), and so is every cell of the inner band with no accepted move out. A route
that keeps off those cells therefore has no crossing the rule reports outside the windows, and a corner the
committer chamfers between two free cells is one more accepted move. The gate opens only at the zone's own
windows, with one exception. Where two partitions share an outline the rule reads a crossing of both as one
and accepts a window of either, so the nets both partitions judge by their windows go on a twin
``<pid>:shared`` whose gate also opens at the other partition's windows, at the points where the two outlines
are one straight line with the regions on opposite sides for the excursion length and two pitches around
(``part_cross.mirrored``): there a crossing of one outline is a crossing of the other, read alike by both.
The twin is built only when that opens a move the zone's own windows refuse; every other net of the zone
keeps the gate of its own windows. The other partition is chosen per net: a partition with several such
neighbours gets one twin per set of neighbours that judge the same nets (``<pid>:shared:<neighbour ids
joined by +>``), each open at the windows of its own neighbours only. The *count* leaves out more
than the rule does: the uncounted cells (``window``) are the windows grown by one cell, the ends of every move
that meets the outline within a window of any zone of the family, and, for the later of two zones that share
an outline (a cell of one within one cell of the other's), the earlier zone's cells there, which counts the
crossing once; a ``window`` zone next to a ``:foreign`` twin leaves out the twin's cells whatever their order,
as the rule reports such a crossing once, as the stricter ``foreign`` one (for every net of the zone, not only
the twin's: the count leaves out more, never less). The ``CROSS`` section (tag 7, ``ZonePlan.cross_section``)
gives the kernel per zone the cells it reads as lying on the outline (their centre is on it, or a move from
them meets the outline in a way the sides of its two ends do not tell: a clipped corner, a gap between two
hulls narrower than the pitch, a crossing at the centre of a diagonal) and the fold length
``min_excursion_mm`` plus two pitches, so the kernel counts the rule's places and folds the excursions the
rule folds; the count is never above what the rule reports on the same copper.

Per (net, zone) the net gets a mask bit in one of four masks: ``wall_in`` (closed on the interior),
``wall_gate`` (closed on the gate band), ``price_in`` / ``price_gate`` (a search price instead of a wall).
A pair is priced instead of walled when walling it cannot work (a pad of the net lies in the walled cells, no
window opens the band of a crossing net's zone, or its nearest opening lies far off its pads' straight way),
when the mode is ``cost``, or when ``zone_wall_min_speed`` says so;
each such pair is listed in ``ZonePlan.cost_only`` and in the notes, never silently. A digital net with a
``max_under_mm`` of its own under a body gets no pair on that body zone at all (a note says so): the zone
holds one allowance, the subject's, and a wall, a price or a cost by it would be none the lint reports.
A routing entry's ``terms`` switch a rule's walls and prices off for the entry's nets (``terms_off``).

Nothing here reads copper or writes a file: the builder returns a value; ``ZonePlan.aux_section`` is the
``ZONES`` payload the kernel call takes (tag 4), as ints, and ``ZonePlan.section`` the same for a call on
some of the nets. The kernel walls a net off its ``wall_*`` cells except its own access cells, prices its
``price_*`` cells, retries a connection with no path once with its walls as prices, and reads gate masks
only on zones whose crossing weight is not 0.

Who gives way where the zones leave a conflict (``yield_by_speed``, spec zone routing section 9): each net
gets a yield factor in thousandths from its yield rank (``_signal.yield_ranked``: the speed rank, with crystal
nets and nets the intent claims analog at 0 whatever their speed) and the order, by its position in the
order: 2000, 1500, 1000, 500 (heuristic). ``analog_first`` (default) puts slow, medium, fast digital nets,
then quiet ones (analog, reference, guard, crystal, ground, power); ``faster`` fast, medium, slow, quiet;
``slower`` quiet, slow, medium, fast; ``off`` gives no factor. ``ZonePlan.yield_section`` is the
``NET_YIELD`` payload (tag 5); only a call that carries zones carries it. A factor below ``YIELD_KEEPS``
(the last in the order, 500) never gives its wall away. Inside a plan tier the commit order stays the
plan's unless ``yield_commit_order`` is ``quiet_first`` (:func:`quiet_first` then puts such nets first).

Core purity: this module imports no KiCad, network or file-writing code. Unknowns of the rules it reads go
to throw-away contexts and come back as notes, once, so they do not pile up in a caller's report.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Final, Literal

import numpy as np
from numpy.typing import NDArray

from copperlint.copper.kernels import Ring
from copperlint.core.geometry import pad_box_on_board
from copperlint.core.model import BoardStatic, Placement, Polygon
from copperlint.core.units import mm_to_nm
from copperlint.intent.zone_params import (
    DEFAULT_MODE,
    DEFAULT_YIELD,
    DEFAULT_ZONE_MULT,
    MAX_FACTOR,
    MODES,
    YIELD_ORDERS,
    ZoneParams,
    intent_zone_params,
    read_zone_params,
)
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _signal
from copperlint.rules.builtin import an_dig_under as adu
from copperlint.rules.builtin import gnd_policy as gnd
from copperlint.rules.builtin import part_ad as pad
from copperlint.rules.builtin import part_cross as pcr
from copperlint.rules.builtin._soft_common import poses
from copperlint.rules.copper_terms import crossing_limit
from copperlint.rules.engine import ActiveRule, rule_context
from copperlint.rules.params import OverrideIndex, net_key, resolve_params, with_overrides
from copperlint.rules.registry import REGISTRY
from copperlint.solver.route.grid import Grid
from copperlint.solver.route.key import LIM

if TYPE_CHECKING:
    from copperlint.solver.route.refs import RefPlan

MAX_ZONES: Final = 16
"""At most 16 zones (heuristic, as ``MAX_CLASSES``): the kernel masks are 16 bits. Past it the partitions'
main zones are kept first, then the twins (``:outline``, ``:unzoned``, ``:foreign``, ``:shared``) and the
body zones in build order; each dropped zone gets a note. The nets of a dropped ``:shared`` twin go back to
the zone they came from, behind its own windows: they lose the other partition's windows, not their gate."""
SEAM_PITCHES: Final = 2
"""HEURISTIC. A point of a shared outline opens a ``:shared`` twin at the other partition's window only when
the two outlines are one line with the regions on opposite sides within the crossing rule's
``min_excursion_mm`` plus this many pitches of it: no run the rule folds (shorter than the excursion) leaves
that stretch, and a move (under 1.5 pitches) lies in it whole."""
FAR_WINDOW_FACTOR: Final = 3
"""A crossing net is priced on a zone's gate band, not walled, when the shortest way between a pad inside and
a pad outside through an open gate cell is longer than this many times the straight distance between any pad
inside and any pad outside (octile cell distance, obstacles not counted; heuristic) and longer than it by
more than ``FAR_WINDOW_MIN_EXTRA_NM``. Such a wall forces a long detour, and its search floods the board."""
FAR_WINDOW_MIN_EXTRA_NM: Final = 10_000_000
"""HEURISTIC. A walled way less than this much (10 mm) longer than the straight one is never far: a short
detour floods nothing, and a pair of pads close to the outline would otherwise be priced by the ratio
alone."""
SHARED_TOL: Final = pcr.SHARED_TOL
"""The crossing rule's distance within which crossings of two outlines are one."""
MODE_CODE: Final = {"cost": 1, "wall": 2}
"""Mode word of the ``ZONES`` section."""
ZONES_TAG: Final = 4
"""Tag of the ``ZONES`` aux section (spec zone routing §8)."""
YIELD_TAG: Final = 5
"""Tag of the ``NET_YIELD`` aux section."""
CROSS_TAG: Final = 7
"""Tag of the ``CROSS`` aux section: how the kernel counts crossings of each zone's outline."""
YIELD_RANKS: Final = {"analog_first": (1, 2, 3, 0), "faster": (3, 2, 1, 0), "slower": (0, 1, 2, 3)}
"""Speed ranks (3 fast, 2 medium, 1 slow, 0 quiet) in yield order, most first."""
YIELD_PERMILLE: Final = (2000, 1500, 1000, 500)
"""HEURISTIC. The factor of each position in the yield order (the kernel's bounds are 250..4000)."""
YIELD_KEEPS: Final = 1000
"""A net whose factor is below this never gives way (the kernel's rule): it never routes through its wall for
another net, and it is first in its plan tier."""
YIELD_STALL: Final = 3
"""HEURISTIC. The kernel's stall count before a walled net gives way (reported in route@0)."""
Q16: Final = 65536

Relation = Literal["own", "crossing", "foreign", "none"]
Runs = tuple[tuple[int, int], ...]
"""``(start, length)`` runs over the flat cell index, ascending, disjoint, ``length >= 1``."""


# --------------------------------------------------------------------------- the plan


@dataclass(frozen=True, slots=True)
class Zone:
    index: int
    id: str
    kind: Literal["partition", "body"]
    layer_mask: int
    interior: Runs
    gate: Runs
    window: Runs
    cells: int
    gate_cells: int
    """Cells walled for a net walled on the gate: the inner band outside the openings, and the cells on or
    outside the outline from which a move would leave the region outside a window."""
    window_cells: int
    """Cells of the zone's crossing windows (its own, and those of a zone it shares an outline with, near it);
    0 when it has none. The ``window`` runs are the uncounted cells (``uncounted_cells``), not these."""
    w_q16: int
    min_nm: int
    """Partition zone: ``min_net_inside_mm`` in nm. Body zone: the allowance ``max_under_mm`` in nm."""
    l0_nm: int
    """Partition zone: the board's size constant. Body zone: ``max(allowance, 1 mm)``."""
    limit: int
    """Crossings outside the windows the crossing rule allows: 0 (``copper_terms.crossing_limit``)."""
    subject: str = ""
    """Partition id, or the key of the part whose body this is."""
    partition_kind: str = ""
    """``analog`` / ``digital`` for a partition zone."""
    w_cross_q16: int = 0
    """Weight of the crossing rule in Q16; 0 until a crossing rule is registered."""
    outline: Runs = ()
    """Cells the count reads as lying on the region's outline: their centre is on it, or a move from them
    meets the outline in a way the sides of its ends do not tell (such a cell may be an interior cell). A
    crossing that runs along them is one place, as the crossing rule reads it (``CROSS`` section)."""
    fold_nm: int = 0
    """A run of a path on one side of the outline, between two places where it meets the outline, shorter
    than this (nm) is no excursion: its two places are one (``CROSS`` section; 0 folds nothing)."""
    role: str = "inside"
    """``inside`` (the partition's PART-AD region: foreign nets, and crossing nets where the crossing rule
    measures the same outline), ``outline`` (the split ground's outline the crossing rule measures instead),
    ``unzoned`` (the analog region closed to nets of parts outside every partition, no windows), ``foreign``
    (the split outline closed to the crossing rule's foreign nets, no windows), ``shared`` (the nets two
    partitions with a shared outline both judge by their windows: the gate opens at the windows of either),
    ``body``."""
    uncounted_cells: int = 0
    """Cells of the ``window`` runs: where a move across the outline is not counted (the windows grown by one
    cell, the ends of the moves that meet the outline within a window, and the cells next to an earlier zone
    that shares the outline). The wall does not follow them: it opens only where the rule's own window test
    passes."""


@dataclass(frozen=True, slots=True)
class NetZones:
    """Masks of one net, bit ``z`` = zone index ``z``."""

    net: str
    wall_in: int = 0
    wall_gate: int = 0
    price_in: int = 0
    price_gate: int = 0
    mst_q16: tuple[int, ...] = ()
    """Per zone, the PART-AD cost of the net's pad MST inside the zone (0 when none)."""


@dataclass(frozen=True, slots=True)
class CostOnly:
    net: str
    zone: str
    reason: str


@dataclass(frozen=True, slots=True)
class ZonePlan:
    """The zones of one routing call, ready to serialise."""

    mode: str
    zone_mult: int
    zones: tuple[Zone, ...]
    nets: tuple[NetZones, ...]
    """One per net, in the order of the ``nets`` argument."""
    relations: Mapping[str, Mapping[str, Relation]]
    """Per zone id, the relation of every net the zone relates (``own`` / ``crossing`` / ``foreign`` /
    ``none``); body zones list only their foreign nets."""
    cost_only: tuple[CostOnly, ...]
    notes: tuple[str, ...]
    pitch_nm: int = 0
    """The grid pitch the cells are on: the kernel turns moves into nm with it."""
    partitions: int = 0
    """Approved analog / digital partitions the builder read (built into a zone or not)."""
    yield_by_speed: str = "off"
    """The yield order (``off``: no ``NET_YIELD`` section)."""
    yields: tuple[int, ...] = ()
    """Per net (in ``nets`` order) its yield factor in thousandths; empty when the order is ``off``."""
    ranks: tuple[int, ...] = ()
    """Per net (in ``nets`` order) the yield rank its factor comes from (0 quiet .. 3 fast); empty when the
    order is ``off``."""
    sources: tuple[str, ...] = ()
    """Per net (in ``nets`` order) why it has that rank (``_signal.speed_source``'s words, ``crystal:<ref>``,
    or ``given`` for a rank the caller passed); empty when the order is ``off``."""
    commit_order: str = "plan"
    """``plan`` (the plan order inside each tier) or ``quiet_first`` (with factors, the nets that never give
    way first inside each tier)."""
    reference: RefPlan | None = None
    """The reference-plane prices of the nets (``refs.build_refs``, in ``nets`` order), sent with the
    zones."""

    def payload(self, indices: Sequence[int] | None = None) -> list[int]:
        """The words of the ``ZONES`` section: ``[n_zones, mode, zone_mult, pitch_nm, per zone ..., per net
        ...]``, the nets of ``indices`` (positions in ``nets``, in call order; default all); empty when there
        is no zone."""
        if not self.zones:
            return []
        words = [len(self.zones), MODE_CODE[self.mode], self.zone_mult, self.pitch_nm]
        for z in self.zones:
            words.append(z.layer_mask)
            for runs in (z.interior, z.gate, z.window):
                words.append(len(runs))
                for start, length in runs:
                    words += [start, length]
            words += [z.w_q16, z.w_cross_q16, z.min_nm, z.l0_nm, z.limit, 0 if z.kind == "partition" else 1]
        for i in range(len(self.nets)) if indices is None else indices:
            nz = self.nets[i]
            words += [nz.wall_in, nz.wall_gate, nz.price_in, nz.price_gate, *nz.mst_q16]
        return words

    def cross_payload(self) -> list[int]:
        """The words of the ``CROSS`` section: per zone ``(fold_nm, n_on, (start, len) * n_on)``; empty when
        no zone folds or has outline cells (the kernel then counts every move across the outline)."""
        if not self.zones or not any(z.fold_nm or z.outline for z in self.zones):
            return []
        words: list[int] = []
        for z in self.zones:
            words += [z.fold_nm, len(z.outline)]
            for start, length in z.outline:
                words += [start, length]
        return words

    def cross_section(self) -> list[int]:
        """``[tag, length, *cross_payload()]``, empty when the payload is; the same for every call (no per-net
        part)."""
        body = self.cross_payload()
        return [CROSS_TAG, len(body), *body] if body else []

    def aux_section(self) -> list[int]:
        """``[tag, length, *payload]``; empty when there is no zone, so the call is as it was without zones.
        Tags in ``aux`` ascend: put the section in tag order with :func:`insert_section`."""
        return self.section(None)

    def section(self, indices: Sequence[int] | None) -> list[int]:
        """``[tag, length, *payload(indices)]`` for a kernel call on the nets ``indices``; empty when there
        is no zone."""
        body = self.payload(indices)
        if not body:
            return []
        return [ZONES_TAG, len(body), *body]

    def yield_section(self, indices: Sequence[int] | None = None) -> list[int]:
        """``[tag, length, (position, factor) ...]`` for a kernel call on the nets ``indices`` (positions in
        ``nets``, in call order; default all): the positions in the call whose factor is not 1000, ascending.
        Empty when the order is ``off`` or there is no zone, so such a call is as it was; an order whose nets
        all have 1000 still sends the section (``[5, 0]``): the stop rule under walls needs it."""
        if not self.zones or not self.yields:
            return []
        body: list[int] = []
        for at, i in enumerate(range(len(self.nets)) if indices is None else indices):
            if self.yields[i] != 1000:
                body += [at, self.yields[i]]
        return [YIELD_TAG, len(body), *body]

    def reordered(self, names: Sequence[str]) -> ZonePlan:
        """The plan with its nets (and their factors) in the order of ``names`` (the same set of nets); the
        reference prices, which follow the old order, are dropped (build them after reordering)."""
        at = {nz.net: i for i, nz in enumerate(self.nets)}
        idx = [at[n] for n in names]
        if sorted(idx) != list(range(len(self.nets))):
            raise ValueError("reordered: not the nets of the plan")
        return replace(
            self,
            nets=tuple(self.nets[i] for i in idx),
            yields=tuple(self.yields[i] for i in idx) if self.yields else (),
            ranks=tuple(self.ranks[i] for i in idx) if self.ranks else (),
            sources=tuple(self.sources[i] for i in idx) if self.sources else (),
            reference=None,
        )

    def yield_of(self) -> dict[str, tuple[int, int, str]]:
        """Per net name ``(yield rank, factor, rank source)``; empty when the order is ``off``."""
        if not self.yields:
            return {}
        return {
            nz.net: (r, f, src)
            for nz, r, f, src in zip(self.nets, self.ranks, self.yields, self.sources, strict=True)
        }

    def without(self, names: Iterable[str], why: str) -> ZonePlan:
        """The plan with no wall, price or pad-tree cost for the nets ``names`` (each one that had a pair is
        noted with ``why``)."""
        drop = set(names)
        nets: list[NetZones] = []
        notes = list(self.notes)
        for nz in self.nets:
            paired = nz.wall_in | nz.wall_gate | nz.price_in | nz.price_gate or any(nz.mst_q16)
            if nz.net in drop and paired:
                nz = NetZones(nz.net, mst_q16=(0,) * len(nz.mst_q16))
                notes.append(f"net {nz.net}: no zone wall or price ({why})")
            nets.append(nz)
        return replace(self, nets=tuple(nets), notes=tuple(notes))

    def walls(self, n: int, nl: int) -> tuple[NDArray[np.uint16], NDArray[np.uint16], list[int]]:
        """Per cell of a grid of ``n`` cells the interior and gate bits, and per grid layer (``nl``) the zones
        on it; with ``wall_masks`` the kernel's wall test."""
        zin = np.zeros(n, dtype=np.uint16)
        zgate = np.zeros(n, dtype=np.uint16)
        for z in self.zones:
            bit = np.uint16(1 << z.index)
            for runs, cells in ((z.interior, zin), (z.gate, zgate)):
                for start, length in runs:
                    cells[start : start + length] |= bit
        lmask = [sum(1 << z.index for z in self.zones if z.layer_mask >> li & 1) for li in range(nl)]
        return zin, zgate, lmask

    def wall_masks(self, i: int) -> tuple[int, int]:
        """``(wall_in, wall_gate)`` of net position ``i`` as the kernel reads them: none in cost mode, gate
        bits only on zones whose crossing weight is not 0."""
        if self.mode != "wall" or not self.zones:
            return 0, 0
        nz = self.nets[i]
        gate_on = sum(1 << z.index for z in self.zones if z.w_cross_q16)
        return nz.wall_in, nz.wall_gate & gate_on

    def summary(self) -> dict[str, Any]:
        """Counts for a report: JSON-able, deterministic."""
        pairs = {"wall": 0, "price": 0}
        for nz in self.nets:
            pairs["wall"] += _pairs(nz.wall_in, nz.wall_gate)
            pairs["price"] += _pairs(nz.price_in, nz.price_gate)
        rel: dict[str, int] = {"own": 0, "crossing": 0, "foreign": 0, "none": 0}
        for per in self.relations.values():
            for r in per.values():
                rel[r] += 1
        return {
            "mode": self.mode,
            "zone_mult": self.zone_mult,
            "yield_by_speed": self.yield_by_speed,
            "yield_commit_order": self.commit_order,
            "zones": [
                {
                    "id": z.id,
                    "kind": z.kind,
                    "cells": z.cells,
                    "gate_cells": z.gate_cells,
                    "window_cells": z.window_cells,
                    "uncounted_cells": z.uncounted_cells,
                    "layer_mask": z.layer_mask,
                    "role": z.role,
                }
                for z in self.zones
            ],
            "relations": rel,
            "walled_pairs": pairs["wall"],
            "priced_pairs": pairs["price"],
            "cost_only": [{"net": c.net, "zone": c.zone, "reason": c.reason} for c in self.cost_only],
            "notes": list(self.notes),
            **(
                {"detour_reference": self.reference.summary([nz.net for nz in self.nets])}
                if self.reference is not None
                else {}
            ),
        }


def _pairs(a: int, b: int) -> int:
    """Number of (net, zone) pairs in two masks (a pair in both counts once)."""
    return (a | b).bit_count()


# --------------------------------------------------------------------------- integer scanline


def ring_spans(pts: Sequence[tuple[int, int]], grid: Grid) -> dict[int, list[tuple[int, int]]]:
    """Per grid row, the inclusive ``(i_lo, i_hi)`` index spans of the cells whose centre is strictly inside
    the polygon ``pts``. Exact: crossings are fractions, nothing is rounded; a centre on the outline (a
    horizontal edge, a slanted edge, a vertex) is not inside, as with ``Ring.contains(centre) > 0``."""
    n = len(pts)
    if n < 3:
        return {}
    edges: list[tuple[int, int, int, int]] = []
    horizontal: list[tuple[int, int, int]] = []
    for k in range(n):
        xa, ya = pts[k]
        xb, yb = pts[(k + 1) % n]
        if ya == yb:
            if xa != xb:
                horizontal.append((ya, min(xa, xb), max(xa, xb)))
        else:
            edges.append((xa, ya, xb, yb))
    if not edges:
        return {}
    ymin = min(min(e[1], e[3]) for e in edges)
    ymax = max(max(e[1], e[3]) for e in edges)
    p, x0, y0 = grid.p, grid.x0, grid.y0
    j_lo = max(0, -((y0 - ymin) // p))
    j_hi = min(grid.ny - 1, (ymax - y0) // p)
    out: dict[int, list[tuple[int, int]]] = {}
    for j in range(j_lo, j_hi + 1):
        y = y0 + j * p
        cuts: list[Fraction] = []
        for xa, ya, xb, yb in edges:
            lo, hi = (ya, yb) if ya < yb else (yb, ya)
            if lo <= y < hi:
                cuts.append(Fraction(xa * (yb - ya) + (y - ya) * (xb - xa), yb - ya))
        if len(cuts) < 2:
            continue
        cuts.sort()
        spans: list[tuple[int, int]] = []
        for a, b in zip(cuts[0::2], cuts[1::2], strict=False):
            lo_i = (a.numerator - x0 * a.denominator) // (p * a.denominator) + 1
            hi_i = -((x0 * b.denominator - b.numerator) // (p * b.denominator)) - 1
            lo_i, hi_i = max(lo_i, 0), min(hi_i, grid.nx - 1)
            if lo_i <= hi_i:
                spans.append((lo_i, hi_i))
        for hy, hx0, hx1 in horizontal:
            if hy == y:
                spans = _minus(spans, -((x0 - hx0) // p), (hx1 - x0) // p)
        for vx, vy in pts:  # a vertex whose edges both end at this row cuts nothing but is on the outline
            if vy == y and (vx - x0) % p == 0:
                spans = _minus(spans, (vx - x0) // p, (vx - x0) // p)
        if spans:
            out[j] = spans
    return out


def _minus(spans: list[tuple[int, int]], lo: int, hi: int) -> list[tuple[int, int]]:
    """``spans`` without the indices ``lo..hi``."""
    out: list[tuple[int, int]] = []
    for a, b in spans:
        if b < lo or a > hi:
            out.append((a, b))
            continue
        if a < lo:
            out.append((a, lo - 1))
        if b > hi:
            out.append((hi + 1, b))
    return out


def polygon_mask(polys: Iterable[Polygon], grid: Grid) -> NDArray[np.bool_]:
    """``(ny, nx)`` mask of the cells whose centre is strictly inside any of ``polys``."""
    mask: NDArray[np.bool_] = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
    for poly in polys:
        pts = [(int(x), int(y)) for x, y in poly.pts.tolist()]
        if len(pts) > 1 and pts[0] == pts[-1]:
            pts.pop()
        for j, spans in ring_spans(pts, grid).items():
            for a, b in spans:
                mask[j, a : b + 1] = True
    return mask


def window_mask(windows: gnd.Windows, grid: Grid) -> NDArray[np.bool_]:
    """``(ny, nx)`` mask of the cells whose centre is in a bridge window (``Windows.contains``)."""
    mask: NDArray[np.bool_] = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
    for (bx0, by0, bx1, by1), _ in windows.rings:
        i0, i1 = grid.span(bx0, bx1, grid.x0, grid.nx)
        j0, j1 = grid.span(by0, by1, grid.y0, grid.ny)
        for j in range(j0, j1):
            y = grid.y0 + j * grid.p
            for i in range(i0, i1):
                if not mask[j, i] and windows.contains((grid.x0 + i * grid.p, y)):
                    mask[j, i] = True
    return mask


def gate_mask(inside: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """Cells of ``inside`` that have an 8-neighbour in the grid that is not inside."""
    ny, nx = inside.shape
    padded: NDArray[np.bool_] = np.ones((ny + 2, nx + 2), dtype=np.bool_)
    padded[1:-1, 1:-1] = inside  # off the grid counts as inside: nothing to cross into
    outside = np.zeros_like(inside)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy or dx:
                outside |= ~padded[1 + dy : 1 + dy + ny, 1 + dx : 1 + dx + nx]
    return inside & outside


def outline_mask(polys: Iterable[Polygon], grid: Grid) -> NDArray[np.bool_]:
    """``(ny, nx)`` mask of the cells whose centre lies exactly on an edge of any of ``polys`` (integers
    only). A centre on one polygon's edge that is strictly inside another is still on this mask; callers
    take the inside cells away."""
    mask: NDArray[np.bool_] = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
    p, x0, y0 = grid.p, grid.x0, grid.y0
    for poly in polys:
        pts = [(int(x), int(y)) for x, y in poly.pts.tolist()]
        if len(pts) > 1 and pts[0] == pts[-1]:
            pts.pop()
        for k in range(len(pts)):
            (xa, ya), (xb, yb) = pts[k], pts[(k + 1) % len(pts)]
            dx, dy = xb - xa, yb - ya
            if dx == 0 and dy == 0:
                continue
            if dy == 0:
                if (ya - y0) % p:
                    continue
                j = (ya - y0) // p
                i0, i1 = grid.span(min(xa, xb), max(xa, xb), x0, grid.nx)
                if 0 <= j < grid.ny and i0 < i1:
                    mask[j, i0:i1] = True
                continue
            j0, j1 = grid.span(min(ya, yb), max(ya, yb), y0, grid.ny)
            for j in range(j0, j1):
                num = (y0 + j * p - ya) * dx
                if num % dy:
                    continue
                x = xa + num // dy
                if (x - x0) % p == 0 and 0 <= (x - x0) // p < grid.nx:
                    mask[j, (x - x0) // p] = True
    return mask


def dilate(mask: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """``mask`` grown by one cell (8-neighbours)."""
    ny, nx = mask.shape
    padded: NDArray[np.bool_] = np.zeros((ny + 2, nx + 2), dtype=np.bool_)
    padded[1:-1, 1:-1] = mask
    out = mask.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy or dx:
                out |= padded[1 + dy : 1 + dy + ny, 1 + dx : 1 + dx + nx]
    return out


def to_runs(mask: NDArray[np.bool_]) -> Runs:
    """Runs of the true cells over the flat index ``j * nx + i``."""
    flat: NDArray[np.int8] = np.zeros(mask.size + 2, dtype=np.int8)
    flat[1:-1] = mask.ravel()
    delta = flat[1:] - flat[:-1]
    starts: list[int] = np.nonzero(delta == 1)[0].tolist()
    ends: list[int] = np.nonzero(delta == -1)[0].tolist()
    return tuple((a, b - a) for a, b in zip(starts, ends, strict=True))


def cells_in(grid: Grid, lo: tuple[int, int], hi: tuple[int, int]) -> list[int]:
    """Flat indices of the cells whose centre lies in the closed box ``lo``..``hi``; the cell nearest to the
    box centre when none does (a pad smaller than the pitch)."""
    i0, i1 = grid.span(lo[0], hi[0], grid.x0, grid.nx)
    j0, j1 = grid.span(lo[1], hi[1], grid.y0, grid.ny)
    found = [j * grid.nx + i for j in range(j0, j1) for i in range(i0, i1)]
    if found:
        return found
    cx, cy = (lo[0] + hi[0]) // 2, (lo[1] + hi[1]) // 2
    i = min(max((cx - grid.x0 + grid.p // 2) // grid.p, 0), grid.nx - 1)
    j = min(max((cy - grid.y0 + grid.p // 2) // grid.p, 0), grid.ny - 1)
    return [j * grid.nx + i]


# --------------------------------------------------------------------------- builder


@dataclass(slots=True)
class _Z:
    """A zone while it is built."""

    id: str
    kind: Literal["partition", "body"]
    subject: str
    partition_kind: str
    role: str
    inside: NDArray[np.bool_]
    on: NDArray[np.bool_]
    """Cells on the region's outline (for a zone with crossing nets; else none)."""
    windows: NDArray[np.bool_]
    """The zone's own window cells, before the windows of a zone it shares an outline with."""
    foreign: tuple[str, ...]
    crossing: tuple[str, ...]
    """Nets walled or priced on the gate band: the crossing rule's ``window``, ``unzoned`` or ``foreign``
    nets."""
    family: str
    """``window`` or ``unzoned`` (also a ``foreign`` twin: closed all round) for a zone with crossing nets
    (only zones of one family share an outline, but a ``window`` zone leaves out a ``foreign`` twin's cells),
    else empty."""
    w_q16: int
    min_nm: int
    l0_nm: int
    w_cross: int
    fold: int
    rings: tuple[Ring, ...] = ()
    """The outline the crossing rule measures (for a zone with crossing nets)."""
    own: gnd.Windows | None = None
    """The windows of the zone's own partition, as the crossing rule tests a point."""
    gate: NDArray[np.bool_] | None = None
    """The cells walled for a net walled on the gate (see ``_finish``)."""
    count_win: NDArray[np.bool_] | None = None
    """Cells where a move across the outline is not counted: windows grown by one cell, the ends of the moves
    that meet the outline within a window, and the cells of an earlier zone it shares an outline with (that
    zone counts the crossing)."""
    on_count: NDArray[np.bool_] | None = None
    """The cells the kernel's count reads as lying on the outline (``CROSS``)."""
    has_window: bool = False
    """A window opens a cell of the inner band to the outside (else a crossing net can only be priced)."""
    window_count: int = 0
    """Cells of the zone's windows (its own, and a zone's it shares an outline with, near it)."""
    opened: NDArray[np.bool_] | None = None
    """Cells of the inner band with an accepted move to the outside."""
    partners: tuple[tuple[gnd.Windows, tuple[Ring, ...]], ...] = ()
    """A ``shared`` twin: per partition it shares its outline with, that partition's windows and outline. A
    move may also leave the region where the two outlines mirror each other (``reach``) inside such a
    window."""
    reach: int = 0
    """How far round a point the two outlines must mirror each other (nm), for ``partners``."""

    def opens(self, q: tuple[int, int]) -> bool:
        """Copper that leaves the region at ``q`` is in a window the crossing rule accepts for every net of
        the zone: one of the zone's own partition, or, on a ``shared`` twin, one of a partner where a
        crossing of this outline is a crossing of the partner's too."""
        if self.own is not None and self.own.contains(q):
            return True
        return any(
            w.contains(q) and pcr.mirrored(self.rings, rings, q, self.reach) for w, rings in self.partners
        )


def _known(mask: NDArray[np.bool_] | None) -> NDArray[np.bool_]:
    if mask is None:
        raise ValueError("zone not finished")
    return mask


def _same_region(a: pad.Region, b: pad.Region) -> bool:
    """The two regions have the same polygons."""
    return len(a.hulls) == len(b.hulls) and all(
        p.pts.tolist() == q.pts.tolist() for p, q in zip(a.hulls, b.hulls, strict=True)
    )


@dataclass(frozen=True, slots=True)
class Move:
    """A move between two 8-neighbour cells (flat indices, ``a < b``) whose segment meets an outline, and how
    (``part_cross.cut``)."""

    a: int
    b: int
    cut: pcr.Cut


_HALF: Final = ((1, 0), (1, 1), (0, 1), (-1, 1))
"""One direction of each of the four move axes."""


def outline_moves(rings: Sequence[Ring], grid: Grid) -> list[Move]:
    """Every move between two 8-neighbour cells of ``grid`` whose segment meets the outline of the union of
    ``rings``, ascending, each cut exactly as the crossing rule cuts copper.

    Candidates come from a float test per outline edge (the cells within a row of the edge; a move whose two
    ends lie strictly on one side of the edge's line, or which has the edge's two ends strictly on one side
    of its own line, by more than 2 nm, cannot meet it), so the float error only adds candidates; the exact
    cut then drops the ones that do not touch the outline."""
    p, x0, y0, nx, ny = grid.p, grid.x0, grid.y0, grid.nx, grid.ny
    found: set[tuple[int, int]] = set()
    for ring in rings:
        for xa, ya, xb, yb in ring.edge_list():
            if (xa, ya) == (xb, yb):
                continue
            j_lo = max(-((y0 - min(ya, yb)) // p) - 1, 0)
            j_hi = min((max(ya, yb) - y0) // p + 1, ny - 1)
            if j_lo > j_hi:
                continue
            rows = np.arange(j_lo, j_hi + 1, dtype=np.int64)
            if ya == yb:
                lo = np.full(rows.shape, float(min(xa, xb)))
                hi = np.full(rows.shape, float(max(xa, xb)))
            else:
                # the edge's x range over the rows y - p .. y + p
                y = (y0 + rows * p).astype(np.float64)
                ylo = np.clip(y - p, min(ya, yb), max(ya, yb))  # pyright: ignore[reportUnknownMemberType]
                yhi = np.clip(y + p, min(ya, yb), max(ya, yb))  # pyright: ignore[reportUnknownMemberType]
                slope = (xb - xa) / (yb - ya)
                xl, xh = xa + (ylo - ya) * slope, xa + (yhi - ya) * slope
                lo, hi = np.minimum(xl, xh), np.maximum(xl, xh)
            i_lo = np.maximum(np.floor((lo - x0) / p).astype(np.int64) - 2, 0)
            i_hi = np.minimum(np.ceil((hi - x0) / p).astype(np.int64) + 2, nx - 1)
            width = np.maximum(i_hi - i_lo + 1, 0)
            if not int(width.sum()):
                continue
            jj = np.repeat(rows, width)  # pyright: ignore[reportUnknownMemberType]
            first = np.cumsum(width) - width  # pyright: ignore[reportUnknownMemberType]
            ii = np.arange(int(width.sum()), dtype=np.int64) - first.repeat(width) + i_lo.repeat(width)
            ax = (x0 - xa + ii * p).astype(np.float64)
            ay = (y0 - ya + jj * p).astype(np.float64)
            ex, ey = float(xb - xa), float(yb - ya)
            tol_e = 2.0 * (abs(ex) + abs(ey))
            sa = ex * ay - ey * ax
            for dx, dy in _HALF:
                ok = (ii + dx >= 0) & (ii + dx < nx) & (jj + dy < ny)
                rx, ry = float(dx * p), float(dy * p)
                sb = ex * (ay + ry) - ey * (ax + rx)
                tc = ry * ax - rx * ay
                td = rx * (ey - ay) - ry * (ex - ax)
                tol_r = 2.0 * (abs(rx) + abs(ry))
                ok &= ~((sa > tol_e) & (sb > tol_e)) & ~((sa < -tol_e) & (sb < -tol_e))
                ok &= ~((tc > tol_r) & (td > tol_r)) & ~((tc < -tol_r) & (td < -tol_r))
                a = (jj[ok] * nx + ii[ok]).tolist()
                step = dy * nx + dx
                found.update((c, c + step) for c in a)
    out: list[Move] = []
    for a, b in sorted(found):
        got = pcr.cut(grid.center(a), grid.center(b), rings)
        if got.points:
            out.append(Move(a, b, got))
    return out


def _regular(ka: int, kb: int, c: pcr.Cut) -> bool:
    """The move's cut is what the sides of its two end cells tell (``ka``, ``kb``: 1 inside, 0 on the outline,
    -1 outside): one crossing point between an inside and an outside cell; nothing but its own end on a move
    from a cell on the outline. Two cells on the outline tell nothing, so any cut is theirs. (Two diagonals
    of one block of cells may cross the outline at one point, the block's centre: the count leaves out a
    place where a net does both.)"""
    if ka == 0 and kb == 0:
        return True
    if ka == 0 or kb == 0:
        return c.sides == (ka or kb,) and len(c.points) == 1
    return ka != kb and c.sides == (ka, kb) and len(c.points) == 1


def _finish(live: Sequence[_Z], grid: Grid, moves: dict[int, list[Move]] | None = None) -> None:
    """The walled cells (``gate``), the uncounted cells and the outline cells of each zone.

    Wall (a zone with crossing nets): every move that meets the outline is cut exactly (``outline_moves``). A
    move is refused when a point where its copper outside the region meets the outline is in no window of the
    zone's own partition (a ``shared`` twin also takes a partner's window where the two outlines mirror each
    other, ``_Z.opens``); on an ``unzoned`` zone, when copper inside the region meets the outline. Of a
    refused move the cell nearer the inside is walled (both when equal). A cell of the inner band (an inside
    cell with a neighbour that is not) is walled too unless an accepted move leads from it to a free cell that
    is not inside; the whole band on an ``unzoned`` zone. So no route that keeps off the walled cells makes a
    crossing the rule reports outside the windows. ``opened``: the free band cells next to a free cell from
    which the outside is reached (an outside cell, or cells on the outline that lead to one).

    Count: a zone with crossing nets shares an outline with another zone of the same family when a cell of
    one (inside or on its outline) lies within one cell of the other's. The crossing rule reads a crossing
    there as one crossing, allowed in a window of either partition: so the uncounted cells of each hold the
    other's window cells that lie within one cell of it, and the later zone does not count a move across the
    outline that touches the earlier zone's cells next to it (the earlier zone counts it once). A ``window``
    zone next to a ``foreign`` twin of another partition leaves out the twin's cells there whatever the order:
    the rule reports such a crossing once, as the stricter ``foreign`` one. Window cells
    are grown by one cell, and the ends of every move that meets the outline within ``SHARED_TOL`` of a window
    of any zone of the family are uncounted as well, so a crossing the rule may read as in a window is never
    counted. A cell at an end of a move whose cut its ends' sides do not tell (``_regular``: a clipped corner,
    a gap narrower than the pitch) is read as on the outline and is uncounted: the count does not know which
    of the copper over such a cell meets the outline. Body zones have neither a gate band nor windows; a
    partition zone without crossing nets keeps the plain band outside its grown windows (no net is walled or
    counted on it)."""
    near = {id(z): dilate(z.inside | z.on) for z in live if z.family}
    if moves is None:
        moves = {}
    wide = {
        id(z): z.own.grown(SHARED_TOL)
        for z in live
        if z.family == "window" and z.own is not None and z.own.rings
    }
    for k, z in enumerate(live):
        z.on_count = z.on
        if z.kind == "body":
            z.gate = np.zeros_like(z.inside)
            z.count_win = np.zeros_like(z.inside)
            z.opened = np.zeros_like(z.inside)
            continue
        cwin = z.windows.copy()
        exempt = np.zeros_like(z.inside)
        if z.family:
            here = near[id(z)]
            for m, o in enumerate(live):
                # a foreign zone's crossing is the stricter one: a window zone next to it leaves it out
                stricter = z.family == "window" and o.role == "foreign"
                if o is z or (o.family != z.family and not stricter) or o.subject == z.subject:
                    continue
                if not (here & (o.inside | o.on)).any():
                    continue
                if o.family == z.family:
                    cwin |= o.windows & here
                if m < k or stricter:
                    exempt |= (o.inside | o.on) & here
        grown = dilate(cwin) if cwin.any() else cwin
        band = gate_mask(z.inside)
        z.window_count = int(cwin.sum())
        if not z.family:
            z.gate = band & ~grown
            z.count_win = grown | exempt
            z.opened = band & grown
            z.has_window = bool(z.opened.any())
            continue
        mine = _moves_of(z.rings, grid, moves)
        shape = z.inside.shape
        side = (z.inside.astype(np.int64) - (~z.inside & ~z.on).astype(np.int64)).ravel()
        wall = np.zeros(z.inside.size, dtype=np.bool_)
        uncounted = np.zeros(z.inside.size, dtype=np.bool_)
        on_count = z.on.ravel().copy()
        accepted: list[Move] = []
        windows = [w for w in (wide.get(id(o)) for o in live if o.family == z.family) if w is not None]
        for mv in mine:
            ka, kb = int(side[mv.a]), int(side[mv.b])
            if z.family == "unzoned":
                bad = mv.cut.enters
            else:
                bad = not all(z.opens(q) for q in mv.cut.exits)
            if bad:
                wall[mv.a] |= ka >= kb
                wall[mv.b] |= kb >= ka
            else:
                accepted.append(mv)
            if any(w.contains(q) for w in windows for q in mv.cut.points):
                uncounted[mv.a] = uncounted[mv.b] = True
            if not _regular(ka, kb, mv.cut):
                on_count[mv.a] = on_count[mv.b] = True
                uncounted[mv.a] = uncounted[mv.b] = True
        free = np.zeros(z.inside.size, dtype=np.bool_)
        for mv in accepted:
            for c, d in ((mv.a, mv.b), (mv.b, mv.a)):
                if side[c] == 1 and side[d] != 1 and not wall[c] and not wall[d]:
                    free[c] = True
        wall2 = wall.reshape(shape)
        z.gate = wall2 | band if z.family == "unzoned" else wall2 | (band & ~free.reshape(shape))
        # the cells off the inside from which the outside is reached without a walled cell
        out = (~z.inside & ~z.on & ~wall2).ravel()
        ring_free = (z.on & ~wall2).ravel()
        ny, nx = shape
        stack = [int(c) for c in np.flatnonzero(ring_free & dilate(out.reshape(shape)).ravel())]  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType, reportUnknownVariableType]
        reached = np.zeros(z.inside.size, dtype=np.bool_)
        reached[stack] = True
        while stack:
            c = stack.pop()
            x, y = c % nx, c // nx
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if 0 <= x + dx < nx and 0 <= y + dy < ny:
                        c2 = (y + dy) * nx + x + dx
                        if ring_free[c2] and not reached[c2]:
                            reached[c2] = True
                            stack.append(c2)
        z.opened = band & ~z.gate & dilate((out | reached).reshape(shape))
        z.has_window = z.family == "window" and bool(z.opened.any())
        z.count_win = grown | exempt | uncounted.reshape(shape)
        z.on_count = on_count.reshape(shape)


def _moves_of(rings: tuple[Ring, ...], grid: Grid, cache: dict[int, list[Move]]) -> list[Move]:
    """``outline_moves`` of ``rings``, once per outline (zones of one partition hold the same tuple)."""
    got = cache.get(id(rings))
    if got is None:
        got = cache[id(rings)] = outline_moves(rings, grid)
    return got


@dataclass(frozen=True, slots=True, eq=False)
class _Twin:
    """A ``shared`` twin, the zone its nets came from, that zone's crossing nets before any twin took some,
    and the twin's note."""

    zone: _Z
    source: _Z
    before: tuple[str, ...]
    note: str


def _shared_twins(built: list[_Z], grid: Grid, reach: int, moves: dict[int, list[Move]]) -> list[_Twin]:
    """Put the nets two partitions both judge by their windows on ``shared`` twins, in place in ``built``;
    the twins come back, each with the zone its nets came from.

    A zone of ``window`` nets has a partner in every other partition's zone of ``window`` nets that lies
    within a cell of it, has windows, and whose windows would open a move across this zone's outline that
    the zone's own windows refuse (``_Z.opens`` with that partner, ``reach`` nm of mirrored outline). The
    partners are chosen per net: a net goes on a twin that holds the partners that judge that net, and no
    other, so its gate opens at the windows of exactly the partitions the crossing rule accepts for it. The
    nets with the same partners share one twin; a net no partner judges stays on the zone, behind its own
    windows. One twin of a zone is ``<pid>:shared``; several are ``<pid>:shared:<partner ids, joined by
    +>`` (a partition id holds neither ``:`` nor ``+``). The twins follow the partition's other zones, by
    their partners' build order, so the order of the zones stays by partition."""
    found: list[tuple[_Z, list[tuple[tuple[_Z, ...], tuple[str, ...]]]]] = []
    for z in built:
        if z.family != "window" or z.own is None or z.kind != "partition":
            continue
        here = dilate(z.inside | z.on)
        partners: list[_Z] = []
        for o in built:
            if (
                o is z
                or o.family != "window"
                or o.subject == z.subject
                or o.own is None
                or not o.own.rings
                or not set(z.crossing) & set(o.crossing)
                or not (here & (o.inside | o.on)).any()
            ):
                continue
            trial = replace(z, partners=((o.own, o.rings),), reach=reach)
            if any(
                not all(z.opens(q) for q in mv.cut.exits) and all(trial.opens(q) for q in mv.cut.exits)
                for mv in _moves_of(z.rings, grid, moves)
            ):
                partners.append(o)
        # the nets by the partners that judge them (partners in build order, so the groups sort by it)
        groups: dict[tuple[int, ...], list[str]] = {}
        for n in z.crossing:
            key = tuple(k for k, o in enumerate(partners) if n in o.crossing)
            if key:
                groups.setdefault(key, []).append(n)
        if groups:
            found.append(
                (z, [(tuple(partners[k] for k in key), tuple(groups[key])) for key in sorted(groups)])
            )
    out: list[_Twin] = []
    for z, sets in found:
        before = z.crossing
        for with_, nets in sets:
            names = sorted({o.subject for o in with_})
            twin = replace(
                z,
                id=f"{z.subject}:shared" if len(sets) == 1 else f"{z.subject}:shared:{'+'.join(names)}",
                role="shared",
                foreign=(),
                crossing=nets,
                w_q16=0,
                partners=tuple((o.own, o.rings) for o in with_ if o.own is not None),
                reach=reach,
            )
            judge = "judges" if len(names) == 1 else "judge"
            note = (
                f"zone {twin.id}: {len(nets)} net(s) that {', '.join(names)} {judge} too may cross the "
                "shared outline at a window of either partition"
            )
            out.append(_Twin(twin, z, before, note))
    # the partners are read above from the zones as built: only now do the nets move
    for t in out:
        z = t.source
        z.crossing = tuple(n for n in z.crossing if n not in t.zone.crossing)
        if not z.crossing:  # as a zone built without crossing nets
            z.family, z.fold, z.rings, z.own = "", 0, (), None
            z.on = np.zeros_like(z.inside)
        last = max(i for i, o in enumerate(built) if o.subject == z.subject and o.kind == "partition")
        built.insert(last + 1, t.zone)
    return out


def _untwin(built: list[_Z], t: _Twin) -> None:
    """Take a ``shared`` twin out of ``built`` again and put its nets back on the zone they came from, in
    their old order, behind that zone's own windows (as before the twin was made)."""
    z, twin = t.source, t.zone
    back = {*z.crossing, *twin.crossing}
    z.crossing = tuple(n for n in t.before if n in back)
    z.family, z.fold, z.rings, z.own, z.on = twin.family, twin.fold, twin.rings, twin.own, twin.on
    built[:] = [o for o in built if o is not twin]


def active_of(rule_id: str, active: Mapping[str, ActiveRule] | None, intent: Mapping[str, Any]) -> ActiveRule:
    """The engine's view of ``rule_id``; without a caller's map, the rule as it runs with weight 1 and the
    intent's board-level parameters."""
    if active is not None and rule_id in active:
        return active[rule_id]
    rule = REGISTRY.get(rule_id)
    resolved, issues = resolve_params(rule, intent, {})
    return ActiveRule(rule, None, 1.0, "ran", None, resolved, tuple(issues))


def _usable(act: ActiveRule) -> bool:
    """A rule that runs, or one that only lacks inputs routing is about to produce (tracks, vias)."""
    if act.status == "ran":
        return True
    return act.status == "not_applicable" and not (act.rule.needs - {"tracks", "vias"})


def rule_ctx(
    base: RuleContext,
    act: ActiveRule,
    intent: Mapping[str, Any],
    overrides: OverrideIndex | None,
) -> RuleContext:
    """A context of its own for ``act``, as the engine builds one (weight, resolved parameters, per-instance
    overrides, the lint's facts), with collectors of its own, so its unknowns are not the caller's."""
    ctx = rule_context(
        act,
        base.fab,
        base.facts,
        unknowns=list(act.issues),
        overrides=overrides,
    )
    return ctx


def w_q16(act: ActiveRule) -> int:
    return round(float(act.weight) * Q16)


@dataclass(frozen=True, slots=True)
class _Cross:
    """The crossing rule as the builder needs it: its weight, ``min_excursion_mm`` (nm) and the allowance
    for crossings outside the windows, which the term table's ``zone:cross`` row gives (0: the rule allows
    none, so no limit of the rule changes a wall or a price)."""

    w_q16: int
    excursion_nm: int = 0
    limit: int = 0


CROSSING_RULE: Final = "PART-CROSS"
PART_AD_RULE: Final = "PART-AD"


def _crossing_rule(
    intent: Mapping[str, Any],
    base: RuleContext,
    active: Mapping[str, ActiveRule] | None,
    overrides: OverrideIndex | None,
    notes: list[str],
) -> _Cross | None:
    """The registered crossing rule; ``None`` (reason in ``notes``) while there is none or it is off."""
    if CROSSING_RULE not in REGISTRY:
        notes.append("no crossing rule is registered: crossing nets are neither walled nor priced")
        return None
    limit = crossing_limit(CROSSING_RULE)
    if limit is None:
        notes.append(
            f"{CROSSING_RULE} has no crossing row in the router's term table: crossing nets are neither "
            "walled nor priced"
        )
        return None
    act = active_of(CROSSING_RULE, active, intent)
    if not _usable(act):
        notes.append(f"{CROSSING_RULE} does not run: crossing nets are neither walled nor priced")
        return None
    ctx = rule_ctx(base, act, intent, overrides)
    excursion = pcr.min_excursion(ctx) if "min_excursion_mm" in act.rule.params else 0
    return _Cross(w_q16(act), excursion, limit)


def fold_nm(excursion: int, pitch: int) -> int:
    """The kernel's fold length for the crossing rule's ``min_excursion_mm`` (nm) on a grid of ``pitch``:
    the excursion plus two pitches (a grid run is shorter than the copper the lint measures by the parts of
    its two end moves, and corner chamfers shorten it; heuristic), 0 when the rule folds nothing; at most
    ``LIM``, the largest fold the kernel takes (a longer one folds every run all the same)."""
    return min(excursion + 2 * pitch, LIM) if excursion > 0 else 0


def build_zones(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    *,
    grid: Grid,
    layers: Sequence[int],
    nets: Sequence[str],
    facts: Mapping[str, Any],
    fab: Mapping[str, Any] | None = None,
    params: ZoneParams | None = None,
    active: Mapping[str, ActiveRule] | None = None,
    overrides: OverrideIndex | None = None,
    speed_rank: Mapping[str, int] | None = None,
    terms_off: Mapping[str, Collection[str]] | None = None,
) -> ZonePlan | None:
    """The zones of one routing call; ``None`` in mode ``off``. When no zone relates any net to a zone the
    plan has no zones and its ``aux_section`` is empty: the kernel call carries no ``ZONES`` section and its
    bytes stay as they were (the notes still say why).

    ``grid`` is the routing grid, ``layers`` the grid layer indices that take tracks (every zone is built
    on all of them: PART-AD and AN-DIG-UNDER project every layer), ``nets`` the net names in the kernel's
    net order (the per-net masks follow it). ``params`` defaults to mode ``wall`` here (the intent's own
    default is ``off``, see ``intent_zone_params``). ``active`` is the engine's ``active_rules`` result by
    rule id and ``overrides`` its per-instance override index: weights, parameters and the on / off state
    come from them as in the lint run (a rule that is off gives no zone). ``speed_rank`` replaces the
    ranks of the nets it lists (0 quiet .. 3 fast); every other net has the rank ``_signal.speed_rank``
    gives it, so a quiet net is never taken for a slow one. ``terms_off`` gives per rule id (PART-AD,
    AN-DIG-UNDER, the crossing rule) the nets a routing entry's ``terms`` switched that rule's router term
    off for: they get no wall, no price and no cost of that rule (a note per rule says how many). The rules'
    unknowns come back in ``notes``; nothing is logged elsewhere.
    Deterministic: zones by partition id then part key, nets in the given order, no floats in the cell sets.
    """
    zp = params or ZoneParams(mode="wall")
    if zp.mode == "off" or not layers:
        return None
    base = RuleContext("PART-AD", 1.0, fab or {}, facts=facts)
    notes: list[str] = []
    cost_only: list[CostOnly] = []
    layer_mask = sum(1 << int(li) for li in layers)
    wanted = {n: k for k, n in enumerate(nets)}
    off = {rid: frozenset(n for n in v if n in wanted) for rid, v in (terms_off or {}).items()}
    off_ad, off_adu, off_cross = (
        off.get(rid, frozenset[str]()) for rid in (PART_AD_RULE, adu.RULE_ID, CROSSING_RULE)
    )

    # ---- the rules' own views, each with a context of its own
    ad_act = active_of(PART_AD_RULE, active, intent)
    adu_act = active_of(adu.RULE_ID, active, intent)
    ad_ctx = with_overrides(rule_ctx(base, ad_act, intent, overrides), static, intent, pad.PARAMS)
    gnd_ctx = rule_ctx(base, active_of(gnd.RULE_ID, active, intent), intent, overrides)
    adu_ctx = with_overrides(rule_ctx(base, adu_act, intent, overrides), static, intent, adu.PARAMS)
    speed_ctx = replace(base, unknowns=[])
    cross_notes: list[str] = []
    cross = _crossing_rule(intent, base, active, overrides, cross_notes)
    use_ad, use_adu = _usable(ad_act), _usable(adu_act)
    if not use_ad:
        notes.append(f"{PART_AD_RULE} is off or not applicable: no partition zone")
    if not use_adu:
        notes.append(f"{adu.RULE_ID} is off or not applicable: no body zone")
    lay = pad.zone_layout(static, placement, intent, ad_ctx)  # the pad lists serve the body zones too
    relations = pad.relations_of(lay) if use_ad else {}
    mst = pad.mst_inside(static, lay) if use_ad else {}
    include = bool(ad_ctx.param("validity_include_proposed", pad.PARAMS))
    zone_cost = pad.zone_cost(static, intent, ad_ctx)
    win_polys = (
        gnd.bridge_windows(static, placement, intent, gnd_ctx, include_proposed=include) if use_ad else {}
    )
    margin = gnd.bridge_margin(static, intent, gnd_ctx)
    # what the crossing rule judges on each partition: its outline and its nets (one definition)
    judged = (
        {
            j.spec.pid: j
            for j in pcr.judged_partitions(
                static, placement, intent, lay, replace(gnd_ctx, unknowns=[]), replace(base, unknowns=[])
            )
        }
        if use_ad and cross is not None
        else {}
    )
    fold = fold_nm(cross.excursion_nm, grid.p) if cross is not None else 0
    w_cross = cross.w_q16 if cross is not None else 0

    # ---- pad cells of each net, for the pin-inside rule
    fps = static.footprints
    pose = poses(placement)
    pad_cells: dict[str, NDArray[np.int64]] = {}

    def cells_of(net: str) -> NDArray[np.int64]:
        got = pad_cells.get(net)
        if got is None:
            found: set[int] = set()
            for row, pi in lay.net_pads.get(net, ()):
                x, y, rot, side = pose[row]
                pts = pad_box_on_board(fps[row].pads[pi], x, y, rot, side).pts
                lo, hi = pts.min(axis=0), pts.max(axis=0)
                found.update(cells_in(grid, (int(lo[0]), int(lo[1])), (int(hi[0]), int(hi[1]))))
            got = pad_cells[net] = np.array(sorted(found), dtype=np.int64)
        return got

    built: list[_Z] = []
    rel_of: dict[str, dict[str, Relation]] = {}
    mst_of: dict[str, dict[str, int]] = {}
    none = np.zeros((grid.ny, grid.nx), dtype=np.bool_)
    switched: dict[str, set[str]] = {}
    """Rule id -> the nets that lost a pair of that rule to ``terms_off``."""

    def term_on(rid: str, names: Iterable[str], gone: frozenset[str]) -> tuple[str, ...]:
        """``names`` without the nets ``gone`` (the rule's term is switched off for them)."""
        every = tuple(names)
        if gone:
            switched.setdefault(rid, set()).update(n for n in every if n in gone)
        return tuple(n for n in every if n not in gone)

    def partition_zone(
        zid: str,
        sp: pad.Spec,
        role: str,
        inside: NDArray[np.bool_],
        windows: NDArray[np.bool_],
        foreign: tuple[str, ...],
        crossing: tuple[str, ...],
        family: str,
        on: NDArray[np.bool_],
        rings: tuple[Ring, ...],
        own: gnd.Windows,
    ) -> _Z:
        return _Z(
            zid,
            "partition",
            sp.pid,
            sp.kind,
            role,
            inside,
            on if crossing else none,
            windows,
            foreign,
            crossing,
            family if crossing else "",
            w_q16(ad_act) if role == "inside" else 0,
            zone_cost.min_net_nm,
            zone_cost.l0,
            w_cross,
            fold if crossing else 0,
            rings if crossing else (),
            own if crossing and family == "window" else None,
        )

    # ---- partition zones (by partition id): the region, then the split outline, then the unzoned twin
    for sp, reg in zip(lay.specs if use_ad else (), lay.regions if use_ad else (), strict=True):
        per = relations[sp.pid]
        if reg is None:
            notes.append(f"zone {sp.pid}: the partition has no region; no zone")
            continue
        inside = polygon_mask(reg.hulls, grid)
        if not inside.any():
            notes.append(f"zone {sp.pid}: the region holds no cell centre at pitch {grid.p} nm; no zone")
            continue
        windows = gnd.window_rings(win_polys.get(sp.pid, ()), margin)
        wmask = window_mask(windows, grid) if windows.rings else none
        rel_of[sp.pid] = {n: r for n, r in per.items() if n in wanted}
        mst_of[sp.pid] = mst.get(sp.pid, {})
        foreign = term_on(PART_AD_RULE, (n for n in sp.foreign if n in wanted), off_ad)
        jd = judged.get(sp.pid)
        judges = {n: j for n, j in jd.judges.items() if n in wanted} if jd is not None else {}
        win_nets = term_on(CROSSING_RULE, (n for n, j in judges.items() if j == "window"), off_cross)
        unz_nets = term_on(CROSSING_RULE, (n for n, j in judges.items() if j == "unzoned"), off_cross)
        for_nets = term_on(CROSSING_RULE, (n for n, j in judges.items() if j == "foreign"), off_cross)
        same = jd is None or jd.region is None or _same_region(jd.region, reg)
        cinside = inside
        if not same and jd is not None and jd.region is not None and (win_nets or unz_nets or for_nets):
            cinside = polygon_mask(jd.region.hulls, grid)
            if not cinside.any():
                notes.append(
                    f"zone {sp.pid}: the split ground's outline holds no cell centre at pitch {grid.p} nm; "
                    "its crossing nets are neither walled nor priced"
                )
                win_nets, unz_nets, for_nets = (), (), ()
        measured = jd.region if not same and jd is not None and jd.region is not None else reg
        on = outline_mask(measured.hulls, grid) & ~cinside if win_nets or unz_nets or for_nets else none
        main_cross = win_nets if same else ()
        rings = measured.rings
        built.append(
            partition_zone(
                sp.pid, sp, "inside", inside, wmask, foreign, main_cross, "window", on, rings, windows
            )
        )
        if not same and win_nets:
            built.append(
                partition_zone(
                    f"{sp.pid}:outline",
                    sp,
                    "outline",
                    cinside,
                    wmask,
                    (),
                    win_nets,
                    "window",
                    on,
                    rings,
                    windows,
                )
            )
        if unz_nets:
            built.append(
                partition_zone(
                    f"{sp.pid}:unzoned",
                    sp,
                    "unzoned",
                    cinside,
                    none,
                    (),
                    unz_nets,
                    "unzoned",
                    on,
                    rings,
                    windows,
                )
            )
        if for_nets:
            # the crossing rule's foreign nets of a split outline: no crossing is allowed, as for unzoned
            built.append(
                partition_zone(
                    f"{sp.pid}:foreign",
                    sp,
                    "foreign",
                    cinside,
                    none,
                    (),
                    for_nets,
                    "unzoned",
                    on,
                    rings,
                    windows,
                )
            )

    # ---- body zones (by part key)
    subs = adu.subjects(static, intent, adu_ctx) if use_adu else []
    digital = mx.net_domains(static, intent, adu_ctx).digital
    for sub in sorted(subs, key=lambda s: static.footprints[s.row].key):
        fp = static.footprints[sub.row]
        polys = adu.body_polygons(static, placement, sub)
        zid = f"body:{fp.key}"
        if not polys:
            notes.append(f"zone {zid}: {fp.ref} has no courtyard and no pads; no zone")
            continue
        foreign = term_on(
            adu.RULE_ID, (n for n in adu.foreign_digital_nets(fp, digital) if n in wanted), off_adu
        )
        if not foreign:
            continue
        inside = polygon_mask(polys, grid)
        if not inside.any():
            notes.append(f"zone {zid}: the body holds no cell centre at pitch {grid.p} nm; no zone")
            continue
        allow = _allowance(adu_ctx, sub)
        # a net with an allowance of its own: the zone holds one allowance (the subject's), so a wall, a
        # price or a cost by it would be none the lint reports for that net; it gets no pair here
        own = tuple(
            n
            for n in foreign
            if mm_to_nm(float(adu_ctx.limit_for("max_under_mm", adu.PARAMS, (*sub.keys, net_key(n))).value))
            != allow
        )
        for n in own:
            notes.append(
                f"net {n}, zone {zid}: no wall and no price (the net has a max_under_mm of its own, which "
                "the zone's one allowance cannot follow)"
            )
        foreign = tuple(n for n in foreign if n not in own)
        if not foreign:
            continue
        rel_of[zid] = dict.fromkeys(foreign, "foreign")
        mst_of[zid] = {}
        built.append(
            _Z(
                zid,
                "body",
                fp.key,
                "",
                "body",
                inside,
                none,
                none,
                foreign,
                (),
                "",
                w_q16(adu_act),
                allow,
                max(allow, 1_000_000),
                0,
                0,
            )  # fmt: skip
        )

    if cross is None and any("crossing" in r.values() for r in rel_of.values()):
        notes.extend(cross_notes)
    for rid in sorted(switched):
        if switched[rid]:
            notes.append(
                f"{rid}: no zone wall, price or cost for {len(switched[rid])} net(s) (switched off by a "
                "routing entry's terms)"
            )
    moves: dict[int, list[Move]] = {}
    twins = (
        _shared_twins(built, grid, cross.excursion_nm + SEAM_PITCHES * grid.p, moves)
        if cross is not None
        else []
    )

    # ---- relate: zones with no net pair are no zone at all
    undone: list[str] = []
    while True:
        live = [z for z in built if z.foreign or z.crossing]
        # a partition's main zone first, then the twins and the body zones, each in build order
        keep = set(
            sorted(
                range(len(live)), key=lambda i: (live[i].role != "inside" or live[i].kind != "partition", i)
            )[:MAX_ZONES]
        )
        cut = [z for i, z in enumerate(live) if i not in keep]
        lost = [t for t in twins if any(t.zone is z for z in cut)]
        if not lost:
            break
        # a shared twin past the limit gives its nets back: they stay on the gate of the zone's own windows
        for t in lost:
            _untwin(built, t)
            undone.append(
                f"zone {t.zone.id}: past {MAX_ZONES} zones, not built; its {len(t.zone.crossing)} net(s) "
                f"stay on zone {t.source.id}, behind that partition's own windows"
            )
        twins = [t for t in twins if not any(t is u for u in lost)]
    notes.extend(t.note for t in twins)
    notes.extend(undone)
    notes.extend(f"zone {z.id}: past {MAX_ZONES} zones, not built" for z in cut)
    live = [z for i, z in enumerate(live) if i in keep]
    if not live:
        _unknowns(notes, (ad_ctx, gnd_ctx, adu_ctx, speed_ctx))
        return ZonePlan(zp.mode, zp.zone_mult, (), (), {}, (), tuple(notes), grid.p, len(lay.specs))
    _finish(live, grid, moves)
    zones = tuple(
        Zone(
            k,
            z.id,
            z.kind,
            layer_mask,
            to_runs(z.inside),
            to_runs(_known(z.gate)),
            to_runs(_known(z.count_win)),
            int(z.inside.sum()),
            int(_known(z.gate).sum()),
            z.window_count,
            z.w_q16,
            z.min_nm,
            z.l0_nm,
            cross.limit if cross is not None and z.kind == "partition" else 0,
            z.subject,
            z.partition_kind,
            z.w_cross if z.kind == "partition" else 0,
            to_runs(_known(z.on_count)),
            z.fold,
            z.role,
            int(_known(z.count_win).sum()),
        )
        for k, z in enumerate(live)
    )

    # ---- per net masks
    masks: dict[str, list[int]] = {n: [0, 0, 0, 0] for n in nets}
    mst_words: dict[str, list[int]] = {n: [0] * len(zones) for n in nets}
    ranks: dict[str, int] = {}
    if zp.wall_min_speed > 0:
        ranks = {**_signal.speed_rank(static, intent, speed_ctx), **(speed_rank or {})}
    for zone, z in zip(zones, live, strict=True):
        inside_f, gate_f = z.inside.ravel(), _known(z.gate).ravel()
        bit = 1 << zone.index
        for net in z.foreign:
            row = masks[net]
            reason = ""
            if zp.mode == "cost":
                reason = "mode"
            elif zp.wall_min_speed > 0 and ranks.get(net, 0) < zp.wall_min_speed:
                reason = "speed"
            elif cells_of(net).size and bool(inside_f[cells_of(net)].any()):
                reason = "pin_inside"
            if reason:
                row[2] |= bit
                if reason != "mode":
                    _cost_only(cost_only, notes, net, zone.id, reason)
            else:
                row[0] |= bit
            if zone.kind == "partition":
                x = mst_of[zone.subject].get(net, 0)
                if x > zone.min_nm:
                    mst_words[net][zone.index] = zone.w_q16 + (
                        zone.w_q16 * x // zone.l0_nm if zone.l0_nm > 0 else 0
                    )
        for net in z.crossing:
            row = masks[net]
            reason = ""
            if zp.mode == "cost":
                reason = "mode"
            elif z.family == "unzoned" and zp.wall_min_speed > 0 and ranks.get(net, 0) < zp.wall_min_speed:
                reason = "speed"
            elif z.family == "window" and not z.has_window:
                reason = "no_window"
            elif cells_of(net).size and bool(
                (inside_f if z.family == "unzoned" else gate_f)[cells_of(net)].any()
            ):
                reason = "pin_inside"
            elif z.family == "window" and far_window(
                cells_of(net), inside_f, _known(z.opened), grid.nx, grid.p
            ):
                reason = "far_window"
            if reason:
                row[3] |= bit
                if reason != "mode":
                    _cost_only(cost_only, notes, net, zone.id, reason)
            else:
                row[1] |= bit

    # a net priced and walled in one zone cannot happen (one relation per pair), but the section forbids it
    for row in masks.values():
        row[0] &= ~row[2]
        row[1] &= ~row[3]
    order = zp.yield_by_speed
    yranked: dict[str, tuple[int, str]] = {}
    if order != "off":
        yranked = {
            **_signal.yield_ranked(static, intent, speed_ctx),
            **{n: (r, "given") for n, r in (speed_rank or {}).items()},
        }
        for n in nets:
            r, src = yranked.get(n, (0, "quiet"))
            if src.startswith("conflict:"):
                notes.append(
                    f"net {n}: the intent claims it analog ({src.removeprefix('conflict:')}) and the "
                    f"partitions or a digital entry claim it digital; yield rank {r}, it never gives way"
                )
    _unknowns(notes, (ad_ctx, gnd_ctx, adu_ctx, speed_ctx))
    nz = tuple(
        NetZones(n, masks[n][0], masks[n][1], masks[n][2], masks[n][3], tuple(mst_words[n])) for n in nets
    )
    kept = {z.id for z in zones} | {z.subject for z in zones if z.kind == "partition"}
    yrank = [yranked.get(n, (0, "quiet")) for n in nets] if order != "off" else []
    return ZonePlan(
        zp.mode,
        zp.zone_mult,
        zones,
        nz,
        {zid: dict(r) for zid, r in sorted(rel_of.items()) if zid in kept},
        tuple(cost_only),
        tuple(notes),
        grid.p,
        len(lay.specs),
        order,
        tuple(yield_permille(order, r) for r, _ in yrank),
        tuple(r for r, _ in yrank),
        tuple(src for _, src in yrank),
        zp.commit_order,
    )


def quiet_first(tiers: Sequence[int], factors: Sequence[int]) -> list[int]:
    """Positions of a plan's nets (``tiers`` and ``factors`` in plan order, tiers ascending) in commit order:
    inside each tier the nets that never give way (factor below ``YIELD_KEEPS``) first, every other net in
    its old place relative to the others (the full sort by factor is not used)."""
    return sorted(range(len(tiers)), key=lambda i: (tiers[i], factors[i] >= YIELD_KEEPS, i))


def yield_permille(order: str, rank: int) -> int:
    """The yield factor (thousandths) of a net of speed ``rank`` (0..3) under ``order``: by its position in
    the order, ``YIELD_PERMILLE``; 1000 when the order is ``off``."""
    if order == "off":
        return 1000
    return YIELD_PERMILLE[YIELD_RANKS[order].index(rank)]


def insert_section(aux: Sequence[int], section: Sequence[int]) -> list[int]:
    """``aux`` (framed ``[tag, length, *payload]`` sections, tags ascending) with ``section`` put in tag
    order; ``aux`` as it was when ``section`` is empty."""
    if not section:
        return list(aux)
    tag = section[0]
    out: list[int] = []
    at = 0
    placed = False
    while at < len(aux):
        t, n = aux[at], aux[at + 1]
        if not placed and t > tag:
            out.extend(section)
            placed = True
        if t == tag:
            raise ValueError(f"aux already has a section with tag {tag}")
        out.extend(aux[at : at + 2 + n])
        at += 2 + n
    if not placed:
        out.extend(section)
    return out


def _unknowns(notes: list[str], ctxs: Sequence[RuleContext]) -> None:
    """The unknowns the rules logged while the zones were read, once each, as notes."""
    seen = set(notes)
    for c in ctxs:
        for u in c.unknowns:
            text = f"{u.kind}: {u.detail}"
            if text not in seen:
                seen.add(text)
                notes.append(text)


def _cost_only(out: list[CostOnly], notes: list[str], net: str, zone: str, reason: str) -> None:
    out.append(CostOnly(net, zone, reason))
    why = {
        "pin_inside": "a pad of the net lies in the walled cells",
        "no_window": "no crossing window opens the zone's boundary band",
        "speed": "its speed rank is below zone_wall_min_speed",
        "far_window": (
            f"its nearest window is over {FAR_WINDOW_FACTOR} times farther than its straight way and more "
            f"than {FAR_WINDOW_MIN_EXTRA_NM // 1_000_000} mm longer"
        ),
    }[reason]
    notes.append(f"net {net}, zone {zone}: priced, not walled ({why})")


def _min_octile(p: NDArray[np.int64], q: NDArray[np.int64], nx: int) -> NDArray[np.int64]:
    """Per cell of ``p``, the octile distance (10 per orthogonal, 14 per diagonal step) to the nearest cell of
    ``q`` (flat indices, both non-empty)."""
    qx, qy = q % nx, q // nx
    out = np.empty(p.size, dtype=np.int64)
    for at in range(0, p.size, 256):
        c = p[at : at + 256]
        dx = np.abs(c[:, None] % nx - qx[None, :])
        dy = np.abs(c[:, None] // nx - qy[None, :])
        out[at : at + 256] = (10 * np.maximum(dx, dy) + 4 * np.minimum(dx, dy)).min(axis=1)
    return out


def far_window(
    cells: NDArray[np.int64], inside: NDArray[np.bool_], opened: NDArray[np.bool_], nx: int, pitch: int
) -> bool:
    """The net's pads (``cells``, flat) lie on both sides of ``inside`` and the way through the nearest open
    gate cell (``opened``) is longer than ``FAR_WINDOW_FACTOR`` times the straight way between them, and
    longer than it by more than ``FAR_WINDOW_MIN_EXTRA_NM`` (octile cells of ``pitch`` nm)."""
    on = inside[cells]
    a, b = cells[on], cells[~on]
    w = np.flatnonzero(opened).astype(np.int64)  # pyright: ignore[reportUnknownMemberType]
    if not a.size or not b.size or not w.size:
        return False
    straight = int(_min_octile(a, b, nx).min())
    detour = int((_min_octile(w, a, nx) + _min_octile(w, b, nx)).min())
    return (
        detour > FAR_WINDOW_FACTOR * straight and (detour - straight) * pitch > 10 * FAR_WINDOW_MIN_EXTRA_NM
    )


def _allowance(ctx: RuleContext, sub: adu.Subject) -> int:
    """``max_under_mm`` of a subject in nm (its entry and part keys; a per-net value is not modelled)."""
    return mm_to_nm(float(ctx.limit_for("max_under_mm", adu.PARAMS, sub.keys).value))


__all__ = [
    "DEFAULT_MODE",
    "DEFAULT_YIELD",
    "DEFAULT_ZONE_MULT",
    "MAX_FACTOR",
    "MAX_ZONES",
    "MODES",
    "YIELD_KEEPS",
    "YIELD_ORDERS",
    "YIELD_PERMILLE",
    "YIELD_RANKS",
    "YIELD_STALL",
    "YIELD_TAG",
    "ZONES_TAG",
    "CostOnly",
    "NetZones",
    "Relation",
    "Zone",
    "ZoneParams",
    "ZonePlan",
    "active_of",
    "build_zones",
    "gate_mask",
    "insert_section",
    "intent_zone_params",
    "polygon_mask",
    "quiet_first",
    "read_zone_params",
    "ring_spans",
    "rule_ctx",
    "to_runs",
    "w_q16",
    "window_mask",
    "yield_permille",
]
