# ruff: noqa: E501
"""Proposer for the converter-side sections: ``clocks``, ``analog_channels``, ``ac_couplings``, and the pin
lists ``output_pins``, ``analog_supply_pins`` and ``digital_supply_pins`` added to the converter entries.

Runs inside ``tools.mixed_proposer.propose_mixed`` and reads the same board indexes. Every entry is
``status: proposed``, ``provenance.by: auto`` with an evidence string. Nothing electrical is invented:

* ``output_pins``: converter pins named like a parallel data output bus (D0..D15, DB0..DB15); serial outputs (DOUT, SDO) are left to the owner, the cited guidance covers CMOS parallel outputs;
* ``analog_supply_pins`` / ``digital_supply_pins``: pins named AVDD / AVCC / VA and DVDD / IOVDD / VIO; a
  plain VDD is left out (the data sheet says which side it is). ``supply`` (single or split) and
  ``analog_supply_filter`` are decisions and are never proposed;
* ``clocks``: a converter clock pin whose net (or whose net behind one series resistor or ferrite) carries
  exactly one output-like pad of another part; ``matched``, ``topology`` and ``rise_time_ns`` stay out;
* ``analog_channels``: from a converter analog pin back through shunt capacitors, series resistors, ferrites
  and protection diodes to a connector or an op-amp-like IC output; a chain needs two stages and a connector
  or a driver at its far end; a series capacitor ends the walk (that is an AC-coupling network);
* ``ac_couplings``: a series capacitor on a converter analog pin's net with bias resistors to one net that
  is ground or power; ``min_signal_hz`` is never proposed (the corner then asks for it).

Pure: no files, no network. Deterministic: converters by reference, pins by pad number.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

from copperlint.core.model import Footprint
from copperlint.rules.builtin import _esd_parts as esd

if TYPE_CHECKING:
    from copperlint.tools.mixed_proposer import _Board, _Pins

_I = re.IGNORECASE
_OUT_FN: Final = re.compile(r"^(D\d{1,2}|DB\d{1,2}|Q\d{1,2}|DOUT\d{1,2}|DATA\d{1,2})$", _I)
_ANALOG_SUPPLY_FN: Final = re.compile(r"^(AVDD\w*|AVCC\w*|VA\d*|VAA\d*|AVS|AVSUP\w*|VDDA\w*|VCCA\w*)$", _I)
_DIGITAL_SUPPLY_FN: Final = re.compile(
    r"^(DVDD\w*|DVCC\w*|VD\d*|IOVDD\w*|IOVCC\w*|VIO\w*|VDDIO\w*|VCCIO\w*|VDDD\w*|VCCD\w*|VL)$", _I
)
_CLOCK_OUT_FN: Final = re.compile(
    r"^(OUT\d*|OUTPUT|Q\d?|CLK_?OUT\w*|CLKO\w*|OSC_?OUT|XOUT|MCLK\w*|REF_?CLK\w*|CLK\d*|CLK_?\w*OUT\w*|LVDS\w*|HCSL\w*|OUT_?[PN]|Y\d)$",
    _I,
)
_OSC_NAME: Final = re.compile(r"osc|mhz|khz|clock|clk|tcxo|vcxo|si5|cdce|lmk|ad95|ics\d|cy2", _I)
_DRIVER_FN: Final = re.compile(r"^(OUT\d*[AB]?|VOUT\d*|VO\d*|OUTPUT|AOUT\w*|OUT_?[ABCD])$", _I)
MAX_HOPS: Final = 4
"""Longest walk from a converter pin toward the connector, in series parts."""


def _two_pad(fp: Footprint) -> tuple[int, int] | None:
    idx = [i for i, p in enumerate(fp.pads) if p.net is not None]
    if len(idx) != 2 or len(fp.pads) != 2 or fp.pads[idx[0]].net == fp.pads[idx[1]].net:
        return None
    return idx[0], idx[1]


def _is_res(b: _Board, fp: Footprint) -> bool:
    return fp.ref[:1].upper() == "R" and not b.is_cap(fp)


def _is_series_element(b: _Board, fp: Footprint) -> bool:
    pre = fp.ref[:2].upper()
    return _is_res(b, fp) or pre in ("FB", "FL") or fp.ref[:1].upper() == "L"


def _signal_net(b: _Board, net: str | None) -> bool:
    return net is not None and b.kinds.get(net, "signal") == "signal" and not b.is_ground(net)


def _other_end(fp: Footprint, ends: tuple[int, int], net: str) -> str | None:
    a, c = ends
    if fp.pads[a].net == net:
        return fp.pads[c].net
    if fp.pads[c].net == net:
        return fp.pads[a].net
    return None


def enrich_converters(
    b: _Board,
    al: Callable[[Footprint], str],
    conv_rows: Sequence[int],
    conv_pins: Mapping[int, _Pins],
    entries: Sequence[dict[str, Any]],
) -> dict[str, int]:
    """Add output and supply pin lists to the converter entries (in place); counts for the summary."""
    from copperlint.tools.mixed_proposer import _clean_fn, _pad_sort, _pin

    counts = {"output_pins": 0, "analog_supply_pins": 0, "digital_supply_pins": 0}
    for row, e in zip(conv_rows, entries, strict=True):
        fp = b.static.footprints[row]
        outs: list[int] = []
        a_sup: list[int] = []
        d_sup: list[int] = []
        seen: set[str] = set()
        for i, p in enumerate(fp.pads):
            if p.net is None or not p.number or p.number in seen:
                continue
            seen.add(p.number)
            fn = _clean_fn(p.pinfunction)
            if fn and _ANALOG_SUPPLY_FN.match(fn):
                a_sup.append(i)
            elif fn and _DIGITAL_SUPPLY_FN.match(fn):
                d_sup.append(i)
            elif i in conv_pins[row].digital and fn and _OUT_FN.match(fn):
                if len(b.pads_by_net.get(p.net, ())) >= 2:  # a pin alone on its net drives nothing
                    outs.append(i)
        notes: list[str] = []
        for key, items, why in (
            (
                "output_pins",
                outs,
                "named like a parallel data output bus (D0..D15, DB0..DB15); serial outputs are left to the owner",
            ),
            ("analog_supply_pins", a_sup, "named like an analog supply (AVDD, AVCC, VA)"),
            ("digital_supply_pins", d_sup, "named like a digital supply (DVDD, IOVDD, VIO)"),
        ):
            if items:
                e[key] = [_pin(al, fp, fp.pads[i]) for i in sorted(items, key=lambda i: _pad_sort(fp, i))]
                counts[key] += len(items)
                notes.append(f"{key}: {len(items)} pins {why}")
        if notes:
            prov = dict(e["provenance"])
            prov["evidence"] = f"{prov['evidence']}; " + "; ".join(notes)
            e["provenance"] = prov
    return counts


def _source_candidates(b: _Board, net: str, skip: set[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for row, idx in b.pads_by_net.get(net, ()):
        if row in skip:
            continue
        fp = b.static.footprints[row]
        pad = fp.pads[idx]
        role = b.role(fp)
        if role in ("crystal", "connector", "mechanical", "passive", "capacitor", "inductor"):
            continue
        from copperlint.tools.mixed_proposer import _clean_fn

        fn = _clean_fn(pad.pinfunction)
        value = fp.field("Value") or ""
        osc_like = len(fp.pads) <= 8 and bool(_OSC_NAME.search(f"{value} {fp.lib_id}"))
        if (fn and _CLOCK_OUT_FN.match(fn)) or pad.pintype == "output":
            out.append((row, idx))
        elif osc_like and not fn:
            out.append((row, idx))
    return out


def propose_clocks(
    b: _Board,
    al: Callable[[Footprint], str],
    conv_rows: Sequence[int],
    conv_pins: Mapping[int, _Pins],
    entry_id: Callable[[str, str], str],
    source: str,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """``clocks`` entries, grouped by source pad, and the count of clock pins left without a unique source."""
    from copperlint.tools.mixed_proposer import _pin

    skip = set(conv_rows)
    groups: dict[tuple[int, int], list[tuple[int, int, str]]] = {}
    ambiguous = 0
    for row in sorted(conv_rows, key=lambda r: (b.static.footprints[r].ref, r)):
        fp = b.static.footprints[row]
        for idx in conv_pins[row].clock:
            net = fp.pads[idx].net
            if net is None:
                continue
            cands = _source_candidates(b, net, skip)
            via = "same net"
            if not cands:
                # one series resistor or ferrite between the source and the converter pin
                for r2, _i2 in b.pads_by_net.get(net, ()):
                    f2 = b.static.footprints[r2]
                    ends = _two_pad(f2)
                    if r2 in skip or ends is None or not _is_series_element(b, f2):
                        continue
                    other = _other_end(f2, ends, net)
                    if other is None or not _signal_net(b, other):
                        continue
                    found = _source_candidates(b, other, skip | {r2})
                    if found:
                        cands, via = found, f"through series part {f2.ref}"
                        break
            if len(cands) != 1:
                ambiguous += 1
                continue
            groups.setdefault(cands[0], []).append((row, idx, via))
    out: list[dict[str, Any]] = []
    for (srow, sidx), loads in sorted(
        groups.items(), key=lambda t: (b.static.footprints[t[0][0]].ref, t[0][1])
    ):
        sfp = b.static.footprints[srow]
        e: dict[str, Any] = {
            "id": entry_id("CLK", sfp.ref),
            "source": _pin(al, sfp, sfp.pads[sidx]),
            "loads": [
                _pin(al, b.static.footprints[r], b.static.footprints[r].pads[i])
                for r, i, _ in sorted(loads, key=lambda t: (b.static.footprints[t[0]].ref, t[1]))
            ],
            "kind": "sample",
            "provenance": {
                "by": "auto",
                "source": source,
                "evidence": f"output-like pad {sfp.ref}.{sfp.pads[sidx].number} reaches the converter clock pin(s) "
                + ", ".join(
                    sorted(
                        {
                            f"{b.static.footprints[r].ref}.{b.static.footprints[r].pads[i].number} ({v})"
                            for r, i, v in loads
                        }
                    )
                )
                + "; matched, topology and rise_time_ns are not proposed",
            },
            "status": "proposed",
        }
        out.append(e)
    return out, {"clock_pins_without_unique_source": ambiguous}


def _walk_channel(
    b: _Board, row: int, idx: int, al: Callable[[Footprint], str]
) -> tuple[list[dict[str, Any]], list[str]] | None:
    """Stages from the converter pin back to the connector (reversed to signal order), and the evidence."""
    from copperlint.tools.mixed_proposer import _pin

    conv = b.static.footprints[row]
    net = conv.pads[idx].net
    assert net is not None
    stages: list[dict[str, Any]] = [{"role": "converter", "pin": _pin(al, conv, conv.pads[idx])}]
    seen: set[int] = {row}
    ev: list[str] = []
    for _hop in range(MAX_HOPS + 1):
        shunt: list[Footprint] = []
        protect: list[Footprint] = []
        nxt: tuple[int, str, Footprint] | None = None
        end: tuple[str, Footprint] | None = None
        for r2, i2 in sorted(b.pads_by_net.get(net, ())):
            if r2 in seen:
                continue
            f2 = b.static.footprints[r2]
            role = b.role(f2)
            ends = _two_pad(f2)
            if role == "connector":
                end = ("connector", f2)
            elif esd.is_protection(f2.ref, f2.lib_id, f2.field("Value") or "", role):
                protect.append(f2)
            elif ends is not None and b.is_cap(f2):
                other = _other_end(f2, ends, net)
                if other is not None and (b.is_ground(other) or b.kinds.get(other) == "power"):
                    shunt.append(f2)
                elif other is not None:
                    return (stages[::-1], ev) if len(stages) >= 3 and end is None else None
            elif ends is not None and _is_series_element(b, f2):
                other = _other_end(f2, ends, net)
                if other is not None and _signal_net(b, other) and nxt is None:
                    nxt = (r2, other, f2)
            elif role == "ic" and end is None:
                from copperlint.tools.mixed_proposer import _clean_fn

                if _DRIVER_FN.match(_clean_fn(f2.pads[i2].pinfunction)) or f2.pads[i2].pintype == "output":
                    end = ("driver", f2)
        if protect:
            stages.append(
                {"role": "protection", "parts": [al(f) for f in sorted(protect, key=lambda f: f.ref)]}
            )
            ev.append("protection " + ",".join(sorted(f.ref for f in protect)))
        if shunt:
            stages.append({"role": "filter", "parts": [al(f) for f in sorted(shunt, key=lambda f: f.ref)]})
            ev.append("shunt capacitor " + ",".join(sorted(f.ref for f in shunt)))
        if end is not None:
            role, f2 = end
            stages.append({"role": role, "parts": [al(f2)]})
            ev.append(f"{role} {f2.ref}")
            return (stages[::-1], ev) if len(stages) >= 3 else None
        if nxt is None:
            return None
        r2, other, f2 = nxt
        seen.add(r2)
        stages.append({"role": "series_r", "parts": [al(f2)]})
        ev.append(f"series part {f2.ref}")
        net = other
    return None


def propose_channels(
    b: _Board,
    al: Callable[[Footprint], str],
    conv_rows: Sequence[int],
    conv_pins: Mapping[int, _Pins],
    entry_id: Callable[[str, str], str],
    source: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in sorted(conv_rows, key=lambda r: (b.static.footprints[r].ref, r)):
        fp = b.static.footprints[row]
        for idx in sorted(conv_pins[row].analog, key=lambda i: (fp.pads[i].number.zfill(6), i)):
            if fp.pads[idx].net is None or b.is_ground(fp.pads[idx].net):
                continue
            got = _walk_channel(b, row, idx, al)
            if got is None:
                continue
            stages, ev = got
            out.append(
                {
                    "id": entry_id("CH", f"{fp.ref}_{fp.pads[idx].number}"),
                    "stages": stages,
                    "provenance": {
                        "by": "auto",
                        "source": source,
                        "evidence": f"walked from {fp.ref}.{fp.pads[idx].number} through " + ", ".join(ev),
                    },
                    "status": "proposed",
                }
            )
    return out


def propose_ac_couplings(
    b: _Board,
    al: Callable[[Footprint], str],
    conv_rows: Sequence[int],
    conv_pins: Mapping[int, _Pins],
    entry_id: Callable[[str, str], str],
    source: str,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    from copperlint.tools.mixed_proposer import _pin

    out: list[dict[str, Any]] = []
    unbiased = 0
    for row in sorted(conv_rows, key=lambda r: (b.static.footprints[r].ref, r)):
        fp = b.static.footprints[row]
        for idx in sorted(conv_pins[row].analog, key=lambda i: (fp.pads[i].number.zfill(6), i)):
            net = fp.pads[idx].net
            if net is None or b.is_ground(net):
                continue
            caps: list[Footprint] = []
            bias: dict[str, list[Footprint]] = {}
            for r2, _i2 in sorted(set(b.pads_by_net.get(net, ()))):
                f2 = b.static.footprints[r2]
                ends = _two_pad(f2)
                if r2 == row or ends is None:
                    continue
                other = _other_end(f2, ends, net)
                if other is None:
                    continue
                if b.is_cap(f2) and _signal_net(b, other):
                    caps.append(f2)
                elif _is_res(b, f2) and (b.is_ground(other) or b.kinds.get(other) == "power"):
                    bias.setdefault(other, []).append(f2)
            if len(caps) != 1:
                continue
            if len(bias) != 1:
                unbiased += 1
                continue
            ((bnet, parts),) = bias.items()
            cap = caps[0]
            out.append(
                {
                    "id": entry_id("AC", cap.ref),
                    "cap": al(cap),
                    "bias_parts": [al(f) for f in sorted(parts, key=lambda f: f.ref)],
                    "bias_net": bnet,
                    "end_pin": _pin(al, fp, fp.pads[idx]),
                    "provenance": {
                        "by": "auto",
                        "source": source,
                        "evidence": f"series capacitor {cap.ref} into {fp.ref}.{fp.pads[idx].number}; bias "
                        + ",".join(sorted(f.ref for f in parts))
                        + f" to {bnet}; min_signal_hz is not proposed",
                    },
                    "status": "proposed",
                }
            )
    return out, {"ac_caps_without_single_bias_net": unbiased}
