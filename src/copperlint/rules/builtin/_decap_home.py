"""Which IC a decoupling capacitor was fitted for: from an approved intent entry, or from the netlist.

The netlist names the supply pins of every IC on a rail, so a capacitor whose rail feeds exactly one IC
belongs to that IC, wherever the layout put it. On a rail with several ICs the schematic sheet can decide:
the symbol path of a part starts with the identifier of its hierarchical sheet, so when exactly one IC of
the rail shares the capacitor's sheet and another does not, that one is the home. Anything else is
ambiguous and is not guessed. Pure; the module name starts with an underscore, so the rule loader does not
import it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from copperlint.core.model import BoardStatic, Footprint
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _prox as px

PROX_RULE = "PROX-DECAP"
_SERIES = re.compile(r"^(R|FB|L)[A-Za-z]*\d", re.IGNORECASE)
DECLARED = "declared"
SOLE_IC = "sole_ic"
SHEET = "sheet"


@dataclass(frozen=True, slots=True)
class Home:
    cap: int
    """Footprint row of the capacitor."""
    net: str
    """Supply net the capacitor decouples."""
    ic: int
    """Footprint row of the IC it was fitted for."""
    pads: tuple[int, ...]
    """Pads of that IC the capacitor may serve (its supply pads on the net, or the one declared pin)."""
    source: str
    """``declared``, ``sole_ic`` or ``sheet``."""
    others: tuple[int, ...] = ()
    """Rows of the other ICs, the connectors and the rail-filter series parts on the net, which may explain a
    capacitor that sits beside them instead (empty for a declared home)."""


@dataclass(frozen=True, slots=True)
class Ambiguous:
    cap: int
    net: str
    ics: tuple[int, ...]


def sheet_of(fp: Footprint) -> str | None:
    """Hierarchical sheet part of the symbol path, or ``None`` without a path."""
    if fp.symbol_path is None:
        return None
    return fp.symbol_path.rsplit("/", 1)[0]


def _declared(
    static: BoardStatic, intent: Mapping[str, Any], cap_net: Mapping[int, str]
) -> tuple[dict[int, Home], list[str]]:
    resolver = px.Resolver(static, intent)
    fps = static.footprints
    out: dict[int, Home] = {}
    notes: list[str] = []
    for entry in px.approved_entries(intent, PROX_RULE):
        cap = resolver.row_of_token(str(entry.get("component", "")))
        target = px.as_map(entry.get("target"))
        if cap is None or not target:
            continue
        ic = resolver.row_of_token(str(target.get("ref", "")))
        if ic is None or cap in out:
            continue
        pin = target.get("pin")
        net = cap_net.get(cap)
        if pin is not None:
            pad = px.pad_by_token(fps[ic], str(pin))
            if pad is None or fps[ic].pads[pad].net is None:
                notes.append(f"intent entry {entry.get('id')}: target pin not found or unnetted")
                continue
            net = fps[ic].pads[pad].net
            pads: tuple[int, ...] = (pad,)
        else:
            pads = px.pads_on_net(fps[ic], net) if net is not None else ()
        if net is None or not pads or not px.pads_on_net(fps[cap], net):
            notes.append(f"intent entry {entry.get('id')}: capacitor and target share no supply net")
            continue
        out[cap] = Home(cap, net, ic, pads, DECLARED)
    return out, notes


def derive_homes(
    static: BoardStatic, intent: Mapping[str, Any], facts: Mapping[str, Any], *, netlist: bool
) -> tuple[list[Home], list[Ambiguous], list[str]]:
    """Homes of the capacitors, sorted by capacitor row: those an approved intent entry names, and with
    ``netlist`` also those the netlist or the sheet decides. Also the capacitors left ambiguous and notes
    about entries that could not be read."""
    fps = static.footprints
    roles = mx.roles_of(facts)
    resolver = px.Resolver(static, intent)
    cands: dict[int, tuple[str, str, list[tuple[int, int]]]] = {}
    for cand in px.as_list(facts.get("decap_candidates")):
        row = resolver.row_of_id(str(px.as_map(cand.get("component")).get("id")))
        nets = px.as_list(cand.get("nets"))
        if row is None or not nets:
            continue
        pins: list[tuple[int, int]] = []
        for pin in px.as_list(cand.get("pins")):
            p_row = resolver.row_of_id(str(pin["id"]))
            p_pad = px.pad_by_number(fps[p_row], str(pin["pad"])) if p_row is not None else None
            if p_row is not None and p_pad is not None:
                pins.append((p_row, p_pad))
        cands[row] = (str(cand.get("class")), str(nets[0]), pins)
    homes, notes = _declared(static, intent, {r: c[1] for r, c in cands.items()})
    ambiguous: list[Ambiguous] = []

    def on_net(net: str, role: str) -> list[int]:
        return [r for r, fp in enumerate(fps) if roles.get(fp.key) == role and px.pads_on_net(fp, net)]

    kinds = px.facts_nets(facts)

    def filters(net: str) -> list[int]:
        """Two-pad resistors, ferrites and inductors from the rail to another power net: the series element of
        a rail filter, beside which a capacitor of the rail is a filter capacitor, not an IC's decoupling."""
        out: list[int] = []
        for r, fp in enumerate(fps):
            nets = [p.net for p in fp.pads if p.net is not None]
            if len(fp.pads) == 2 and _SERIES.match(fp.ref) and len(nets) == 2 and net in nets:
                other = nets[0] if nets[1] == net else nets[1]
                if other != net and kinds.get(other) == "power":
                    out.append(r)
        return out

    if netlist:
        for row in sorted(cands):
            klass, net, pins = cands[row]
            if klass != "decap" or row in homes or not px.pads_on_net(fps[row], net):
                continue
            # every IC with a pad on the rail counts, not only those whose pin metadata says power input:
            # a part with an unlabelled supply pin must make the rail ambiguous, never be skipped
            ics = sorted({r for r, _ in pins} | {r for r in on_net(net, "ic") if r != row})
            if not pins:
                continue
            home: int | None = None
            source = SOLE_IC
            if len(ics) == 1:
                home = ics[0]
            else:
                mine = sheet_of(fps[row])
                same = [r for r in ics if mine is not None and sheet_of(fps[r]) == mine]
                if len(same) == 1:
                    home, source = same[0], SHEET
            if home is None:
                ambiguous.append(Ambiguous(row, net, tuple(ics)))
                continue
            # every pad of the home IC on the rail, not only those labelled power input: pin metadata is
            # often incomplete and a capacitor next to an unlabelled supply pin is next to its IC
            pads = px.pads_on_net(fps[home], net)
            if not pads:
                continue
            others = tuple(
                sorted({*(r for r in ics if r != home), *on_net(net, "connector"), *filters(net)} - {row})
            )
            homes[row] = Home(row, net, home, pads, source, others)
    return [homes[r] for r in sorted(homes)], ambiguous, notes
