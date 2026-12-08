# ruff: noqa: E501
"""Proposer for the ``regulators`` section: switching regulators read from the board.

Runs inside ``tools.mixed_proposer.propose_mixed`` and reads the same board indexes. Every entry is
``status: proposed``, ``provenance.by: auto`` with an evidence string. Nothing electrical is invented: an entry
names parts, pins and nets the board shows; topology, switching frequency and every distance limit are left out.

A regulator is an inductor of two distinct, non-ground nets with an IC pad on one side. That side is the switch
node when the IC's pin there is named like one (SW, LX, PH, VSW, ...); a board whose pins carry no names
gives the same answer only when exactly one side carries IC pads and no capacitor to ground (the other side is
the output and has them) and a feedback divider confirms it; otherwise the inductor is listed in the summary as
ambiguous and not proposed. From the output
net the proposer follows a resistor to a net on a feedback-named IC pin (or, without pin names, on an IC pad
of the regulator that also reaches ground through a resistor) to read the divider, and lists the capacitors from the output net to ground.

Pure: no files, no network. Deterministic: entries sorted by IC reference, inductor reference and pad number.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Final

from copperlint.core.geometry import pad_center_on_board
from copperlint.core.model import Footprint, Placement
from copperlint.intent.facts import ref_prefix
from copperlint.tools.afe_proposer import _FERRITE_VALUE

if TYPE_CHECKING:
    from copperlint.tools.mixed_proposer import _Board

_I = re.IGNORECASE
_SWITCH_FN: Final = re.compile(
    r"^(SW\d*|LX\d*|PH\d*|PHASE\d*|VSW\d*|SWITCH\d*|SWOUT|SWA|SWB|L\d?X|SW_?\w*|LX_?\w*)$", _I
)
_FEEDBACK_FN: Final = re.compile(r"^(FB\d*|VFB\d*|FBK|ADJ|VADJ|VSENSE|SENSE|FB_?\w*|VOS|VOUT_?SENSE)$", _I)
_INPUT_FN: Final = re.compile(r"^(VIN\d*|IN\d*|VCC\d*|PVIN\d*|AVIN|VBUS|VI|VDD)$", _I)
MIN_IC_PADS: Final = 4
"""A regulator IC has at least this many pads (a 3-pin part is a linear regulator or a diode)."""
_IC_ROLES: Final = ("ic", "other", "")
_FERRITE_PREFIXES: Final = frozenset({"FB", "FL", "BD"})


def _fn(fp: Footprint, idx: int) -> str:
    from copperlint.tools.mixed_proposer import _clean_fn

    return _clean_fn(fp.pads[idx].pinfunction)


def _two_term(fp: Footprint) -> tuple[str, str] | None:
    pads = [p for p in fp.pads if p.number and p.net is not None]
    if len(fp.pads) != 2 or len(pads) != 2 or pads[0].net == pads[1].net:
        return None
    return str(pads[0].net), str(pads[1].net)


def propose_regulators(
    b: _Board,
    al: Callable[[Footprint], str],
    skip_rows: set[int],
    entry_id: Callable[[str, str], str],
    source: str,
    placement: Placement | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """``(regulators entries, hot_loops entries, summary)``. ``skip_rows`` are parts already read as data
    converters. A main hot loop (input pin, nearest input capacitor, ground pin) is proposed only when the IC's
    pins carry names for both the input and the ground."""
    fps = b.static.footprints
    found: dict[int, dict[str, Any]] = {}
    ambiguous: list[str] = []

    def desc(row: int) -> str:
        fp = fps[row]
        return f"{fp.ref} {(fp.field('Value') or '').strip()}".strip()

    def parts_on(net: str) -> list[int]:
        return sorted({r for r, _ in b.pads_by_net.get(net, ())})

    def ic_pads(net: str) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        for r, i in b.pads_by_net.get(net, ()):
            fp = fps[r]
            if r in skip_rows or len(fp.pads) < MIN_IC_PADS or b.role(fp) not in _IC_ROLES:
                continue
            if ref_prefix(fp.ref) in (
                "J",
                "JP",
                "P",
                "SW",
                "TP",
                "H",
                "MH",
                "Q",
                "D",
                "LED",
                "X",
                "Y",
                "FL",
                "T",
                "K",
            ):
                continue
            out.append((r, i))
        return sorted(out, key=lambda t: (fps[t[0]].ref, t[0], t[1]))

    def shunt_caps(net: str) -> list[int]:
        out: list[int] = []
        for r in parts_on(net):
            fp = fps[r]
            tt = _two_term(fp)
            if tt is None or not b.is_cap(fp):
                continue
            other = tt[1] if tt[0] == net else tt[0]
            if b.is_ground(other):
                out.append(r)
        return sorted(out, key=lambda r: (fps[r].ref, r))

    def _to_ground(row: int, net: str) -> bool:
        """A resistor whose other end is ground."""
        fp = fps[row]
        tt = _two_term(fp)
        if tt is None or ref_prefix(fp.ref) != "R" or net not in tt:
            return False
        return b.is_ground(tt[1] if tt[0] == net else tt[0])

    def divider_from(irow: int, out: str) -> tuple[int, int, str, int] | None:
        """``(top resistor row, IC pad, feedback net, bottom resistor row)`` of a divider from ``out`` to ground."""
        ic = fps[irow]
        for r in parts_on(out):
            fp = fps[r]
            tt = _two_term(fp)
            if tt is None or ref_prefix(fp.ref) != "R":
                continue
            mid = tt[1] if tt[0] == out else tt[0]
            if b.is_ground(mid) or mid == out:
                continue
            hit = [i for rr, i in b.pads_by_net.get(mid, ()) if rr == irow]
            if not hit:
                continue
            names = [i for i in hit if _FEEDBACK_FN.match(_fn(ic, i))]
            if not names and any(_fn(ic, i) for i in range(len(ic.pads))):
                continue  # the IC has pin names and this pad is not a feedback pin
            bottom = next((rb for rb in parts_on(mid) if rb != r and _to_ground(rb, mid)), None)
            if bottom is not None:
                return r, (names or hit)[0], mid, bottom
        return None

    inductors = [
        r
        for r, fp in sorted(enumerate(fps), key=lambda t: (t[1].ref, t[0]))
        if (ref_prefix(fp.ref) == "L" or b.role(fp) == "inductor")
        and ref_prefix(fp.ref) not in _FERRITE_PREFIXES
        and not _FERRITE_VALUE.search(fp.field("Value") or "")
        and _two_term(fp) is not None
    ]
    for lrow in inductors:
        a_net, c_net = _two_term(fps[lrow])  # type: ignore[misc]
        if b.is_ground(a_net) or b.is_ground(c_net):
            continue
        sides: list[tuple[str, str, int, int, bool]] = []  # (sw net, out net, ic row, pad, named)
        for sw, out in ((a_net, c_net), (c_net, a_net)):
            for r, i in ic_pads(sw):
                if _SWITCH_FN.match(_fn(fps[r], i)):
                    sides.append((sw, out, r, i, True))
        if not sides:
            # no pin names: the side with IC pads and no capacitor to ground is the switch node
            cand = [
                (sw, out, ic_pads(sw))
                for sw, out in ((a_net, c_net), (c_net, a_net))
                if ic_pads(sw) and not shunt_caps(sw)
            ]
            both = [c for c in cand if c[2]]
            if len(both) == 1 and len({r for r, _ in both[0][2]}) == 1 and not ic_pads(both[0][1]):
                sw, out, pads = both[0]
                sides.append((sw, out, pads[0][0], pads[0][1], False))
            else:
                if cand or ic_pads(a_net) or ic_pads(c_net):
                    ambiguous.append(fps[lrow].ref)
                continue
        sw, out, irow, ipad, named = min(sides, key=lambda s: (fps[s[2]].ref, s[2], s[3]))
        e = found.get(irow)
        if e is None:
            e = {"_ic": irow, "_sw": [], "_ind": [], "_out": out, "_named": named, "_pad": ipad}
            found[irow] = e
        if sw not in e["_sw"]:
            e["_sw"].append(sw)
        if named and any(r == irow and _SWITCH_FN.match(_fn(fps[r], i)) for r, i in ic_pads(out)):
            # the inductor runs between two switch pins of one IC (an H-bridge or buck-boost stage): there is no output side
            if out not in e["_sw"]:
                e["_sw"].append(out)
            e["_out"] = None
        e["_ind"].append(lrow)

    entries: list[dict[str, Any]] = []
    loops: list[dict[str, Any]] = []
    for irow in sorted(found, key=lambda r: (fps[r].ref, r)):
        e = found[irow]
        ic = fps[irow]
        out: str | None = e["_out"]
        entry: dict[str, Any] = {
            "id": entry_id("REG", ic.ref),
            "ic": al(ic),
            "switch_nets": sorted(e["_sw"]),
            "inductor": al(fps[e["_ind"][0]]),
        }
        evidence = [
            f"inductor {desc(e['_ind'][0])} joins {', '.join(sorted(e['_sw']))}"
            + (f" and {out}" if out is not None else " (both ends are switch pins of one IC)")
            + "; "
            + (
                f"{ic.ref} pin {ic.pads[e['_pad']].number} ({ic.pads[e['_pad']].pinfunction}) is named like a switch pin"
                if e["_named"]
                else f"{ic.ref} is the only part with pads on {sorted(e['_sw'])[0]} and no capacitor to ground sits there (pin names absent)"
            )
        ]
        if out is not None and not b.is_ground(out):
            entry["output_net"] = out
        # input net: an IC pad named like an input
        for i, p in enumerate(ic.pads):
            if p.net is not None and p.number and _INPUT_FN.match(_fn(ic, i)) and not b.is_ground(p.net):
                entry["input_net"] = str(p.net)
                break
        in_caps = shunt_caps(entry["input_net"]) if "input_net" in entry else []
        shared = sorted({fps[r].ref for r, _ in ic_pads(entry["input_net"]) if r != irow}) if in_caps else []
        if shared:
            # a rail that feeds other ICs too: its capacitors serve all of them, so their order at this
            # regulator's pin is not defined; no input_caps are proposed
            evidence.append(
                f"input_caps not proposed: {entry['input_net']} also feeds {', '.join(shared[:4])}"
            )
            in_caps = []
        if in_caps:
            entry["input_caps"] = [al(fps[r]) for r in in_caps]
            evidence.append(
                f"capacitors to ground on {entry['input_net']}: {', '.join(desc(r) for r in in_caps)}"
            )
        # feedback: a resistor from the output net to a net on a feedback-named IC pad of this IC; a boost
        # stage has its output behind a diode on the switch node, so the far side of such a diode is tried next
        fb = divider_from(irow, out) if out is not None else None
        if fb is None:
            for sw_net in sorted(e["_sw"]):
                for r in parts_on(sw_net):
                    tt = _two_term(fps[r])
                    if tt is None or ref_prefix(fps[r].ref) != "D" or sw_net not in tt:
                        continue
                    far = tt[1] if tt[0] == sw_net else tt[0]
                    got = divider_from(irow, far)
                    if got is not None and not b.is_ground(far):
                        fb, out = got, far
                        entry["output_net"] = far
                        evidence.append(f"output {far} is behind diode {desc(r)} on the switch node")
                        break
                if fb is not None:
                    break
        direct: int | None = None
        if fb is None and out is not None and not b.is_ground(out):
            # fixed output: a feedback-named pin of this IC sits on the output net itself (no divider)
            for r_, i_ in sorted(b.pads_by_net.get(out, ())):
                if r_ == irow and fps[r_].pads[i_].number and _FEEDBACK_FN.match(_fn(ic, i_)):
                    direct = i_
                    break
        caps = shunt_caps(out) if out is not None else []
        if caps:
            entry["output_caps"] = [al(fps[r]) for r in caps]
            evidence.append(f"capacitors to ground on {out}: {', '.join(desc(r) for r in caps)}")
        if fb is None and direct is None and not e["_named"]:
            ambiguous.append(
                ic.ref
            )  # no pin names and no divider: an LC filter or a bias inductor looks the same
            continue
        if fb is not None:
            top, fpad, mid, bottom = fb
            entry["feedback_net"] = mid
            entry["feedback_pin"] = f"{al(ic)}.{ic.pads[fpad].number}"
            entry["divider"] = [al(fps[top]), al(fps[bottom])]
            evidence.append(
                f"divider {desc(top)} / {desc(bottom)} from {out} to ground, midpoint {mid} on {ic.ref} pin {ic.pads[fpad].number}"
                + (" (feedback-named)" if _FEEDBACK_FN.match(_fn(ic, fpad)) else " (pin names absent)")
            )
        if direct is not None and out is not None:
            entry["feedback_net"] = out
            entry["feedback_pin"] = f"{al(ic)}.{ic.pads[direct].number}"
            evidence.append(
                f"fixed output: {ic.ref} pin {ic.pads[direct].number} ({ic.pads[direct].pinfunction}) is feedback-named and sits on {out}, no divider"
            )
        extra_ind = e["_ind"][1:]
        if extra_ind:
            evidence.append("further inductors on the same IC: " + ", ".join(fps[r].ref for r in extra_ind))
        evidence.append("topology, switching frequency and distance limits not proposed")
        entry["provenance"] = {"by": "auto", "source": source, "evidence": "; ".join(evidence)}
        entry["status"] = "proposed"
        entries.append(entry)
        loop = _main_loop(b, al, irow, entry.get("input_net"), placement, entry_id, source, desc)
        if loop is not None:
            loops.append(loop)
    summary = {"regulators": len(entries), "regulator_inductors_ambiguous": sorted(ambiguous)}
    return entries, loops, summary


def _main_loop(
    b: _Board,
    al: Callable[[Footprint], str],
    irow: int,
    input_net: str | None,
    placement: Placement | None,
    entry_id: Callable[[str, str], str],
    source: str,
    desc: Callable[[int], str],
) -> dict[str, Any] | None:
    """Input pin, nearest input capacitor (both pads), ground pin of the IC, as a ``hot_loops`` entry."""
    from copperlint.rules.builtin._mixed import GROUND_FUNCTION

    fps = b.static.footprints
    ic = fps[irow]
    if input_net is None or placement is None:
        return None
    vin = [
        i for i, p in enumerate(ic.pads) if p.net == input_net and p.number and _INPUT_FN.match(_fn(ic, i))
    ]
    gnd = [
        i
        for i, p in enumerate(ic.pads)
        if p.number and p.net is not None and b.is_ground(p.net) and GROUND_FUNCTION.match(_fn(ic, i))
    ]
    if not vin or not gnd:
        return None

    def centre(row: int, idx: int) -> tuple[int, int]:
        fp = fps[row]
        return pad_center_on_board(
            fp.pads[idx],
            int(placement.x[row]),
            int(placement.y[row]),
            int(placement.rot[row]),
            int(placement.side[row]),
        )

    caps: list[tuple[int, int, int, int]] = []  # (distance, cap row, in pad, ground pad)
    v0 = centre(irow, vin[0])
    for r in sorted({r for r, _ in b.pads_by_net.get(input_net, ())}):
        fp = fps[r]
        tt = _two_term(fp)
        if tt is None or not b.is_cap(fp) or input_net not in tt:
            continue
        pads = {p.net: i for i, p in enumerate(fp.pads) if p.number}
        other = tt[1] if tt[0] == input_net else tt[0]
        if not b.is_ground(other):
            continue
        c = centre(r, pads[input_net])
        caps.append(((c[0] - v0[0]) ** 2 + (c[1] - v0[1]) ** 2, r, pads[input_net], pads[other]))
    if not caps:
        return None
    _, crow, cin, cgnd = min(caps, key=lambda t: (t[0], fps[t[1]].ref))
    cap = fps[crow]
    g = min(
        gnd,
        key=lambda i: (
            (centre(irow, i)[0] - centre(crow, cgnd)[0]) ** 2
            + (centre(irow, i)[1] - centre(crow, cgnd)[1]) ** 2
        ),
    )
    return {
        "id": entry_id("HL", ic.ref),
        "kind": "main",
        "pins": [
            f"{al(ic)}.{ic.pads[vin[0]].number}",
            f"{al(cap)}.{cap.pads[cin].number}",
            f"{al(cap)}.{cap.pads[cgnd].number}",
            f"{al(ic)}.{ic.pads[g].number}",
        ],
        "provenance": {
            "by": "auto",
            "source": source,
            "evidence": f"input pin {ic.ref}.{ic.pads[vin[0]].number} ({ic.pads[vin[0]].pinfunction}), nearest input capacitor {desc(crow)}, "
            f"ground pin {ic.ref}.{ic.pads[g].number} ({ic.pads[g].pinfunction}); the loop of an IC with integrated switches. "
            "Area and via limits not proposed",
        },
        "status": "proposed",
    }
