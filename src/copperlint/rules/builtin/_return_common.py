"""Shared by the return-path rules (RET-VIA, ANTIPAD-WEB): which nets are judged, which adjacent layers are
reference planes, and the plane copper near a point. Pure: reads the copper model, writes nothing."""

from __future__ import annotations

import re
from collections.abc import Mapping
from fractions import Fraction
from typing import Any, Final

from copperlint.copper import CopperModel
from copperlint.copper.kernels import Pt
from copperlint.core.model import BoardStatic
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._mixed import expand_nets, net_domains, quiet, read_ground_domains
from copperlint.rules.builtin._prox import as_list

SCOPE_KINDS: Final = frozenset({"high_speed", "clock"})
"""Intent net class kinds that opt a net in explicitly. ``sensitive`` is analog, so it does not."""

# Fast or converter-side nets by name: clocks, SPI and serial-converter lines, USB, Ethernet, MIPI, SD / QSPI,
# LVDS, memory-less interfaces. Provisional; a net class in the intent overrides it in both directions.
_FAST_NAME = re.compile(
    r"(?:^|[/_.\-])(?:\w*CLK\w*|SCK|SCLK|MCLK|BCLK|LRCK|BCK|XTAL\d?|MOSI|MISO|SDI|SDO|CNV|CONVST"
    r"|USB_?D[PM+\-]?|D[PM]|ETH\w*|RMII\w*|RGMII\w*|MDI\w*|MIPI\w*|CSI\w*|DSI\w*|SDIO\w*|QSPI\w*|LVDS\w*"
    r"|TMDS\w*|HDMI\w*|PCIE\w*|SATA\w*)(?:[/_.\-]|\d|$)",
    re.IGNORECASE,
)


def plane_nets(ctx: RuleContext, static: BoardStatic) -> frozenset[str]:
    """Plane nets as the facts decide them (the static flag is the fallback)."""
    nets = as_list(ctx.facts.get("nets"))
    if nets:
        return frozenset(str(as_map(n).get("name")) for n in nets if as_map(n).get("plane_net"))
    return frozenset(n.name for n in static.nets if n.plane_net)


def net_kinds(ctx: RuleContext) -> dict[str, str]:
    return {
        str(as_map(n).get("name")): str(as_map(n).get("kind", "")) for n in as_list(ctx.facts.get("nets"))
    }


def analog_nets(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> frozenset[str]:
    """Nets the intent marks as slow analog, never judged by name alone: converter analog and reference
    pin nets and other analog nets of the mixed-signal reading, analog-role ground-domain nets, the nets of
    ``symmetric_pairs``, ``guards`` (guarded and guard) and ``sensor_chains``."""
    q = quiet(ctx)
    out: set[str] = set(net_domains(static, intent, q).analog)
    for gd in read_ground_domains(static, intent, q, "RET"):
        out.update(gd.role_nets("analog"))
    for e in approved(intent, "symmetric_pairs"):
        for n in as_list(e.get("nets")):
            out.update(expand_nets(static, str(n).split("+")))
    for e in approved(intent, "guards"):
        out.update(expand_nets(static, [*as_list(e.get("guarded")), e.get("guard")]))
    for e in approved(intent, "sensor_chains"):
        out.update(expand_nets(static, [e.get("p"), e.get("n")]))
    return frozenset(out)


def claimed_analog_nets(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> frozenset[str]:
    """:func:`analog_nets` plus the nets an analog claim names that another claim contests (also claimed
    digital): a contested net is no digital net either."""
    return analog_nets(static, intent, ctx) | net_domains(static, intent, quiet(ctx)).claimed_analog


def scope_nets(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, plane: frozenset[str], mode: str
) -> list[str]:
    """Sorted names of the nets to judge: nets with a fast-signal name (a +/- pair candidate counts only when
    one of its nets has such a name), and nets an intent class marks high_speed or clock (the explicit
    opt-in). Nets the intent marks as slow analog are skipped unless a class opts them in; ``all_signals``
    adds every signal net."""
    known = {n.name for n in static.nets}
    kinds = net_kinds(ctx)
    classed: set[str] = set()
    for entry in approved(intent, "net_classes"):
        if entry.get("kind") in SCOPE_KINDS:
            classed.update(str(n) for n in as_list(entry.get("nets")) if str(n) in known)
    fast = {n for n in known if kinds.get(n, "signal") == "signal" and _FAST_NAME.search(n)}
    found: set[str] = set(fast)
    for pair in as_list(ctx.facts.get("diff_pair_candidates")):
        p, n = str(as_map(pair).get("p")), str(as_map(pair).get("n"))
        if p in known and n in known and (p in fast or n in fast or p in classed or n in classed):
            found.update(x for x in (p, n) if kinds.get(x, "signal") == "signal")
    found -= analog_nets(static, intent, ctx)
    found |= classed
    if mode == "all_signals":
        found.update(n for n, k in kinds.items() if k == "signal")
    return sorted(n for n in found if n not in plane)


def reference_layers(
    cm: CopperModel, layer: int, min_cov: Fraction, plane: frozenset[str]
) -> tuple[tuple[int, ...], bool]:
    """``(qualifying adjacent plane layers, any adjacent layer is unknown)`` of a copper layer."""
    qual: list[int] = []
    unknown = False
    for c in cm.adjacent_layers(layer):
        if cm.ref_unknown(c, plane):
            unknown = True
        elif cm.plane_coverage(c, plane) >= min_cov:
            qual.append(c)
    return tuple(qual), unknown


def nets_near(cm: CopperModel, layer: int, at: Pt, radius: int, plane: frozenset[str]) -> list[str]:
    """Nets of the plane islands on the layer that hold ``at`` or have an edge within ``radius`` of it,
    sorted; all plane nets of the layer when none is that close."""
    near: set[str] = set()
    box = (at[0] - radius, at[1] - radius, at[0] + radius, at[1] + radius)
    for isl in cm.plane_islands(layer, plane):
        if isl.net is None:
            continue
        if isl.ring.contains(at) >= 0 or isl.ring.edges_in_box(*box):
            near.add(isl.net)
    if not near:
        near = {i.net for i in cm.plane_islands(layer, plane) if i.net is not None}
    return sorted(near)


def connection_layers(cm: CopperModel, net: str, via_index: int) -> tuple[int, ...]:
    """Copper layers on which the net's own copper reaches the via: a track or arc end inside the via disc,
    or a pad of the net under the via centre. Sorted."""
    via = cm.routing.vias[via_index]
    at = via.at
    r2 = (via.size // 2) ** 2
    out: set[int] = set()

    def inside(p: Pt) -> bool:
        return (p[0] - at[0]) ** 2 + (p[1] - at[1]) ** 2 <= r2

    for ti in cm.net_tracks(net):
        t = cm.routing.tracks[ti]
        layer = cm.layer_of(t.layer)
        if layer is not None and (inside(t.start) or inside(t.end)):
            out.add(layer)
    for ai in cm.net_arcs(net):
        a = cm.routing.arcs[ai]
        layer = cm.layer_of(a.layer)
        if layer is not None and (inside(a.start) or inside(a.end)):
            out.add(layer)
    for ref in cm.net_pads(net):
        pc = cm.pad(ref)
        if pc.smd and pc.ring.contains(at) >= 0:
            out.update(pc.layers)
    return tuple(sorted(out))
