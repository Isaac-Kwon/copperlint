# ruff: noqa: E501
"""Shared reading of the ``clocks`` intent section and the routed link from a clock source to a receiver.

A link is the copper path from a source pad to a load pad on the same net, or through one series part (a
damping or termination resistor, a ferrite) whose two pads sit on the source's and the load's net. Pure:
reads the copper model, writes nothing. The module name starts with an underscore, so the rule loader does
not import it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import BoardStatic
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _paths as pp
from copperlint.rules.builtin._intent import approved
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._routed import pad_ref_of_pin

SECTION = "clocks"
_SERIES = re.compile(r"^(R|FB|L)[A-Za-z]*\d", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Clock:
    id: str
    sources: tuple[PadRef, ...]
    loads: tuple[PadRef, ...]
    kind: str
    """``sample`` or ``other``."""
    topology: str
    matched: bool
    rise_time_ns: float | None


@dataclass(frozen=True, slots=True)
class Link:
    source: PadRef
    load: PadRef
    route: pp.Route
    series: tuple[int, ...]
    """Footprint rows of the series parts the link passes (empty or one)."""
    nets: tuple[str, ...]
    """Nets of the link, source side first."""


def read_clocks(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, rule_id: str
) -> list[Clock]:
    """Approved ``clocks`` entries whose pins resolve; an entry with an unresolved pin is listed as an unknown
    and left out. ``kind`` defaults to ``sample`` when a load is a clock pin of a ``data_converters`` entry."""
    conv_clock: set[PadRef] = set()
    for c in mx.read_converters(static, intent, mx.quiet(ctx), rule_id):
        conv_clock.update(c.clock)
    out: list[Clock] = []
    for n, e in enumerate(approved(intent, SECTION)):
        eid = str(e.get("id", f"clock{n}"))
        toks = [*([e["source"]] if isinstance(e.get("source"), str) else []), *as_list(e.get("sources"))]
        refs: dict[str, list[PadRef]] = {"source": [], "load": []}
        bad = False
        for role, items in (("source", toks), ("load", as_list(e.get("loads")))):
            for tok in items:
                ref, why = pad_ref_of_pin(static, intent, str(tok))
                if ref is None:
                    ctx.unknown(f"{rule_id}:pin_missing", f"clocks/{eid}: {why}")
                    bad = True
                else:
                    refs[role].append(ref)
        if bad or not refs["source"] or not refs["load"]:
            continue
        loads = tuple(sorted(set(refs["load"])))
        kind = e.get("kind")
        if kind not in ("sample", "other"):
            kind = "sample" if any(r in conv_clock for r in loads) else "other"
        topo = e.get("topology")
        rt = e.get("rise_time_ns")
        out.append(
            Clock(
                eid,
                tuple(sorted(set(refs["source"]))),
                loads,
                str(kind),
                str(topo) if isinstance(topo, str) else "star",
                bool(e.get("matched")),
                float(rt) if isinstance(rt, (int, float)) and not isinstance(rt, bool) else None,
            )
        )
    return out


def series_rows(static: BoardStatic, net_a: str, net_b: str) -> list[tuple[int, int, int]]:
    """``(row, pad on net_a, pad on net_b)`` of every two-pad series part (resistor, ferrite, inductor by
    reference prefix) joining the two nets, sorted by row."""
    out: list[tuple[int, int, int]] = []
    for row, fp in enumerate(static.footprints):
        if not _SERIES.match(fp.ref):
            continue
        netted = [i for i, p in enumerate(fp.pads) if p.net is not None]
        if len(netted) != 2:
            continue
        a, b = netted
        na, nb = fp.pads[a].net, fp.pads[b].net
        if (na, nb) == (net_a, net_b):
            out.append((row, a, b))
        elif (nb, na) == (net_a, net_b):
            out.append((row, b, a))
    return out


def link_of(model: CopperModel, static: BoardStatic, src: PadRef, load: PadRef) -> Link | str:
    """The routed link from ``src`` to ``load``, or a reason: ``net`` (the pads share no net and no series
    part joins them), ``unrouted`` (copper does not connect them)."""
    na = static.footprints[src.fp].pads[src.pad].net
    nb = static.footprints[load.fp].pads[load.pad].net
    if na is None or nb is None:
        return "net"
    if na == nb:
        path = model.net(na).shortest_path(src, load)
        if path is None:
            return "unrouted"
        return Link(src, load, pp.route_of(path), (), (na,))
    why = "net"
    for row, pa, pb in series_rows(static, na, nb):
        first = model.net(na).shortest_path(src, PadRef(row, pa))
        second = model.net(nb).shortest_path(PadRef(row, pb), load)
        if first is None or second is None:
            why = "unrouted"
            continue
        return Link(src, load, pp.chain(pp.route_of(first), pp.route_of(second)), (row,), (na, nb))
    return why


def links_of_clock(
    model: CopperModel, static: BoardStatic, clock: Clock
) -> tuple[dict[PadRef, Link], dict[PadRef, str]]:
    """Per load the link from the first source that reaches it (sources in pad order), and per unreachable
    load the reason."""
    found: dict[PadRef, Link] = {}
    why: dict[PadRef, str] = {}
    for load in clock.loads:
        reasons: list[str] = []
        for src in clock.sources:
            r = link_of(model, static, src, load)
            if isinstance(r, Link):
                found[load] = r
                break
            reasons.append(r)
        else:
            why[load] = "unrouted" if "unrouted" in reasons else "net"
    return found, why


def pin_name(static: BoardStatic, ref: PadRef) -> str:
    return mx.pad_name(static, ref)
