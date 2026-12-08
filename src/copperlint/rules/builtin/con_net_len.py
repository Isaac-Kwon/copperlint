"""CON-NET-LEN: a net, or the way between two of its pins, is not longer than a given length.

An entry names a ``net`` (the length of the whole net) or two pins ``from`` and ``to`` on one net (the length
between them), and ``max_length_mm``. Two stages:

* placement: before the net is routed, a Manhattan estimate from the pad centres: the distance between the
  two pins (the nearest pad pair when a pin names several pads), or the rectilinear minimum spanning tree over
  every pad of the net. A move changes it exactly, so the placer can use it.
* routed: the shortest copper path between the two pins, or the total track and arc length of the net, read
  from the copper model. Copper does not move with a part, so this value is held at its start value
  (``holds_routing``).

``stage: auto`` (the default) uses the routed length when every hop has copper (the two pins are joined, or
the whole net is connected) and the placement estimate otherwise; ``placement`` and ``routed`` force one. A
routed entry on a net that is not routed is an unknown. The cost is the relative excess over the limit.

Use the named rule instead for nets in an approved matched group or differential pair (TIMING-PROXY,
TIMING-LEN, DIFF-COUPLE); the intent linter reports those entries as duplicates.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from copperlint.copper import PadRef
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules.base import FixAction, Param, RuleContext, Violation
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._con import (
    ConRule,
    Entry,
    FieldError,
    Item,
    PoseOf,
    Val,
    choice,
    endpoint,
    mm,
    mm_field,
    over_cost,
    pin_text,
    skip,
    usable_entries,
)
from copperlint.rules.builtin._prox import pad_centre
from copperlint.rules.registry import REGISTRY

RULE_ID = "CON-NET-LEN"
STAGES = ("auto", "placement", "routed")
BIG = 1 << 62


@dataclass(frozen=True, slots=True)
class LenItem(Item):
    net: str
    max_nm: int
    pads: tuple[tuple[int, int], ...]
    """Placement estimate: ``(row, pad)`` of every pad of the net (net form), or of both pins."""
    from_pads: tuple[tuple[int, int], ...]
    to_pads: tuple[tuple[int, int], ...]
    pin_from: str
    pin_to: str
    held: Val | None
    """The routed value (copper does not move with a part); ``None`` = placement estimate."""


def mst_length(pts: Sequence[tuple[int, int]]) -> int:
    """Length of the rectilinear (Manhattan) minimum spanning tree of ``pts``; exact integers."""
    n = len(pts)
    if n < 2:
        return 0
    a = np.array(pts, dtype=np.int64)
    used = np.zeros(n, dtype=np.bool_)
    used[0] = True
    best = np.abs(a - a[0]).sum(axis=1)
    total = 0
    for _ in range(n - 1):
        cand = best.copy()
        cand[used] = BIG
        j = int(cand.argmin())
        total += int(cand[j])
        used[j] = True
        best = np.minimum(best, np.abs(a - a[j]).sum(axis=1))
    return total


def estimate(static: BoardStatic, it: LenItem, pose: PoseOf) -> int:
    def centre(rp: tuple[int, int]) -> tuple[int, int]:
        return pad_centre(static.footprints[rp[0]], rp[1], pose(rp[0]))

    if it.pin_from:
        a = [centre(p) for p in it.from_pads]
        b = [centre(p) for p in it.to_pads]
        return min(abs(p[0] - q[0]) + abs(p[1] - q[1]) for p in a for q in b)
    return mst_length([centre(p) for p in it.pads])


def _net_pads(static: BoardStatic, net: str) -> tuple[tuple[int, int], ...]:
    return tuple(
        (r, i) for r, fp in enumerate(static.footprints) for i, pad in enumerate(fp.pads) if pad.net == net
    )


class ConNetLen(ConRule):
    id = RULE_ID
    unit = "mm"
    params: Mapping[str, Param] = {}
    holds_routing = True

    def build(
        self,
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        record: bool,
    ) -> tuple[list[Any], Any]:
        out: list[Any] = []
        has_copper = bool(routing.tracks or routing.arcs)
        for entry in usable_entries(RULE_ID, static, intent, ctx, record):
            try:
                out.append(self._item(static, placement, routing, intent, ctx, entry, has_copper))
            except FieldError as exc:
                skip(RULE_ID, entry, ctx, record, str(exc))
        return out, None

    @staticmethod
    def _item(
        static: BoardStatic,
        placement: Placement,
        routing: Routing,
        intent: Mapping[str, Any],
        ctx: RuleContext,
        entry: Entry,
        has_copper: bool,
    ) -> LenItem:
        limit = mm_field(entry, "max_length_mm", required=True)
        assert limit is not None
        stage = choice(entry, "stage", STAGES, "auto")
        d = entry.data
        if d.get("from") is not None or d.get("to") is not None:
            ra, pa, pin_a = endpoint(static, intent, d.get("from"), "from")
            rb, pb, pin_b = endpoint(static, intent, d.get("to"), "to")
            if pa is None or pb is None or pin_a is None or pin_b is None:
                raise FieldError("from and to must be pins")
            if ra == rb:
                raise FieldError("from and to are on the same part")
            nets = {static.footprints[ra].pads[i].net for i in pa} | {
                static.footprints[rb].pads[i].net for i in pb
            }
            if len(nets) != 1 or None in nets:
                raise FieldError("from and to are not on one net")
            net = str(next(iter(nets)))
            if d.get("net") is not None and d.get("net") != net:
                raise FieldError(f"from and to are on {net}, not {d.get('net')}")
            fp_, tp_ = tuple((ra, i) for i in pa), tuple((rb, i) for i in pb)
            rows = (ra, rb)
            pads = fp_ + tp_
        else:
            net = d.get("net")
            if not isinstance(net, str) or not net:
                raise FieldError("needs net, or from and to")
            pads = _net_pads(static, net)
            if len({r for r, _ in pads}) < 2:
                raise FieldError(f"net {net!r} has pads on fewer than two parts")
            fp_ = tp_ = ()
            pin_a = pin_b = ""
            rows = tuple(sorted({r for r, _ in pads}))
        pin_a, pin_b = pin_a or "", pin_b or ""
        held: Val | None = None
        if stage != "placement":
            held = _routed(static, placement, routing, ctx, net, limit, fp_, tp_) if has_copper else None
            if held is None and stage == "routed":
                raise FieldError(f"net {net} is not routed between the named pins")
        rows_out = () if held is not None else rows
        return LenItem(entry, rows_out, net, limit, pads, fp_, tp_, pin_a, pin_b, held)

    def measure(self, static: BoardStatic, aux: Any, item: Any, pose: PoseOf) -> Val:
        it: LenItem = item
        if it.held is not None:
            return it.held
        length = estimate(static, it, pose)
        return Val(length, over_cost(length, it.max_nm) if length > it.max_nm else 0.0)

    def violation(
        self, static: BoardStatic, placement: Placement, aux: Any, item: Any, val: Val, pose: PoseOf
    ) -> Violation:
        it: LenItem = item
        rows = sorted({r for r, _ in it.pads}, key=lambda r: static.footprints[r].key)
        pts = [pad_centre(static.footprints[r], i, pose(r)) for r, i in it.pads]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        first = it.from_pads[0] if it.from_pads else None
        last = it.to_pads[0] if it.to_pads else None
        pins: list[str] = []
        if first is not None and last is not None:
            pins = [
                pin_text(static.footprints[first[0]], first[1]),
                pin_text(static.footprints[last[0]], last[1]),
            ]
        routed = it.held is not None
        a = static.footprints[first[0]] if first else None
        b = static.footprints[last[0]] if last else None
        return Violation(
            RULE_ID,
            tuple(static.footprints[r].key for r in rows),
            tuple(static.footprints[r].ref for r in rows),
            it.entry.id,
            val.measured,
            it.max_nm,
            "mm",
            ((min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2),
            cost=val.cost,
            nets=(it.net,),
            pins=tuple(pins),
            extra={
                "entry": it.entry.ref,
                "stage": "routed" if routed else "placement",
                "from_ref": a.ref if a else "",
                "to_ref": b.ref if b else "",
                "to_pad": b.pads[last[1]].number if b and last else "",
                "locked_from": bool(a and placement.locked[first[0]]) if first else False,
            },
            limit_ref=it.entry.limit("max_length_mm", mm(it.max_nm)),
        )

    def hint(self, v: Violation) -> str:
        e = v.extra
        what = "routed copper" if e.get("stage") == "routed" else "pad-centre estimate"
        where = f"{e['from_ref']} to {e['to_ref']} on {v.nets[0]}" if e.get("from_ref") else v.nets[0]
        return (
            f"{where} is {mm(v.measured):.3f} mm long ({what}), more than the {mm(v.limit or 0):.3f} mm of "
            f"{e.get('entry')}."
        )

    def fix_actions(self, v: Violation) -> list[FixAction]:
        e = v.extra
        if e.get("stage") == "routed" or not e.get("from_ref") or e.get("locked_from"):
            return []
        args: dict[str, str] = {"ref": str(e["from_ref"]), "target_ref": str(e["to_ref"])}
        if e.get("to_pad"):
            args["target_pin"] = str(e["to_pad"])
        return [FixAction("place_adjacent", args)]


def _routed(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    ctx: RuleContext,
    net: str,
    limit: int,
    from_pads: tuple[tuple[int, int], ...],
    to_pads: tuple[tuple[int, int], ...],
) -> Val | None:
    """The routed length as a held value, or ``None`` when the net has no copper between what is named."""
    model = pp.copper_of(ctx, static, placement, routing)
    graph = model.net(net)
    if from_pads:
        length = graph.pad_distance([PadRef(r, i) for r, i in from_pads], [PadRef(r, i) for r, i in to_pads])
        if length is None:
            return None
    else:
        if not graph.is_fully_routed() or not (model.net_tracks(net) or model.net_arcs(net)):
            return None
        length = graph.total_length()
    return Val(length, over_cost(length, limit) if length > limit else 0.0)


REGISTRY.register(ConNetLen())
