"""AC-coupling capacitors on differential pairs, shared by ACCAP-POS and ACCAP-SYM.

A *leg* is one series capacitor of a pair net: a two-pad capacitor with one pad on the pair net and the
other on a different signal net (not ground, not a supply). A *link* is a differential pair with the legs of
its two nets. The *ends* of a leg are the pads of active parts (facts role ``ic`` or ``connector``) on either
net of the capacitor: where the line starts and where it ends.

Which pairs count: an approved ``diff_pairs`` entry or a name candidate of the facts, when one of its nets
has a fast-signal or serial-converter name, or an approved net class of kind ``high_speed`` / ``clock``
holds it, and neither net is marked analog by the intent. A series capacitor on an analog input pair is a
coupling choice of the analog design, not a serial-link rule. Pure; reads facts and the netlist only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from copperlint.core.model import BoardStatic, Footprint
from copperlint.intent.facts import parse_capacitance, ref_prefix
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _return_common as rc
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._soft_common import fact_components, fact_nets

ACTIVE_ROLES: Final = frozenset({"ic", "connector"})
_SERDES: Final = re.compile(
    r"JESD|SERDES|SGMII|SFP|MGT|GT[XHPY]|SSTX|SSRX|SS_?(TX|RX)|PCIE|SATA|LANE|TMDS|HDMI|MIPI|USB3|XAUI|LVDS|CML",
    re.IGNORECASE,
)

Cell = tuple[int, int]
"""``(footprint row, pad index)``."""


@dataclass(frozen=True, slots=True)
class Leg:
    net: str
    far_net: str
    cap: int
    near_pad: int
    far_pad: int
    ends: tuple[Cell, ...]
    value_pf: int | None
    package: str


@dataclass(frozen=True, slots=True)
class Link:
    key: str
    p: str
    n: str
    legs_p: tuple[Leg, ...]
    legs_n: tuple[Leg, ...]


def capacitance_pf(value: str | None) -> int | None:
    f: Decimal | None = parse_capacitance(value)
    return None if f is None else int((f * Decimal(10) ** 12).to_integral_value())


def _pairs(intent: Mapping[str, Any], ctx: RuleContext) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[frozenset[str]] = set()
    for e in approved(intent, "diff_pairs"):
        p, n = str(e.get("p", "")), str(e.get("n", ""))
        if p and n and frozenset((p, n)) not in seen:
            out.append((p, n))
            seen.add(frozenset((p, n)))
    for c in as_list(ctx.facts.get("diff_pair_candidates")):
        p, n = str(as_map(c).get("p", "")), str(as_map(c).get("n", ""))
        if p and n and frozenset((p, n)) not in seen:
            out.append((p, n))
            seen.add(frozenset((p, n)))
    return out


def find_links(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> list[Link]:
    fps = static.footprints
    comps = fact_components(ctx.facts)
    kinds = fact_nets(ctx.facts)
    analog = rc.analog_nets(static, intent, ctx)
    classed: set[str] = set()
    for e in approved(intent, "net_classes"):
        if e.get("kind") in rc.SCOPE_KINDS:
            classed.update(str(n) for n in as_list(e.get("nets")))

    def role(row: int) -> str:
        return str(comps.get(fps[row].key, {}).get("role", ""))

    pads_by_net: dict[str, list[Cell]] = {}
    for row, fp in enumerate(fps):
        for pi, pad in enumerate(fp.pads):
            if pad.net is not None:
                pads_by_net.setdefault(pad.net, []).append((row, pi))

    def cap_pads(fp: Footprint) -> tuple[int, int] | None:
        netted = [i for i, p in enumerate(fp.pads) if p.net is not None]
        if ref_prefix(fp.ref) != "C" or len(netted) != 2:
            return None
        return netted[0], netted[1]

    def ends_of(*nets: str, skip: int) -> tuple[Cell, ...]:
        found: list[Cell] = []
        for n in nets:
            found.extend(c for c in pads_by_net.get(n, []) if c[0] != skip and role(c[0]) in ACTIVE_ROLES)
        return tuple(sorted(found))

    def legs(net: str, mate: str) -> tuple[Leg, ...]:
        out: list[Leg] = []
        for row, pi in pads_by_net.get(net, []):
            fp = fps[row]
            cp = cap_pads(fp)
            if cp is None or role(row) != "passive":
                continue
            other = cp[1] if pi == cp[0] else cp[0]
            far = fp.pads[other].net
            if far is None or far in (net, mate) or kinds.get(far, {}).get("kind", "signal") != "signal":
                continue
            c = comps.get(fp.key, {})
            out.append(
                Leg(
                    net,
                    far,
                    row,
                    pi,
                    other,
                    ends_of(net, far, skip=row),
                    capacitance_pf(str(c.get("value") or fp.field("Value") or "")),
                    str(c.get("package_class", "unknown")),
                )
            )
        return tuple(sorted(out, key=lambda leg: (fps[leg.cap].key, leg.near_pad)))

    fast = rc.scope_nets(static, intent, ctx, frozenset(), "classified")
    links: list[Link] = []
    for p, n in _pairs(intent, ctx):
        if p not in pads_by_net or n not in pads_by_net:
            continue
        if p in analog or n in analog:
            continue
        if (
            kinds.get(p, {}).get("kind", "signal") != "signal"
            or kinds.get(n, {}).get("kind", "signal") != "signal"
        ):
            continue
        if not (
            p in fast or n in fast or p in classed or n in classed or _SERDES.search(p) or _SERDES.search(n)
        ):
            continue
        lp, ln = legs(p, n), legs(n, p)
        if lp or ln:
            links.append(Link(f"{p}/{n}", p, n, lp, ln))
    return sorted(links, key=lambda k: k.key)
