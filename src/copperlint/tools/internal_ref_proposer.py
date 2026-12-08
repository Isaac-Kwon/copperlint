# ruff: noqa: E501
"""Proposer for ``references`` entries of converters that make their own reference (``internal: true``).

Runs inside ``tools.mixed_proposer.propose_mixed`` after the external-reference entries and reads the same
board indexes. Every entry is ``status: proposed``, ``provenance.by: auto`` with an evidence string, and
nothing electrical beyond the pin names is invented:

* a converter pin whose function is a reference output or bypass pin (REFOUT, VREFOUT, REFIO, REFCAP,
  REFBYP and the like, names read from the pad or from the schematic symbol) makes an entry on its net:
  ``output_pin`` is that pin, ``load_pins`` are the converter reference pins on the same net (the pin itself
  when it is the only one), ``caps`` are the capacitors from the net to ground;
* a converter reference pin (function VREF, REF, REFP, ...) whose net is not fed by a proposed external
  reference makes an entry only when the net carries nothing but converter pads and capacitors to ground
  (no resistor, inductor, connector or other IC): that is the shape of an internal reference's bypass pin.
  A reference fed through a divider, filter or buffer is left out, it is not shown to be internal.

A net already used by an external ``references`` entry is skipped. ``min_*_mm`` distances, ``ground_pin`` and
``return_pin`` are never proposed. Pure: no files, no network; converters by reference, pins by pad number.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

from copperlint.core.model import Footprint

if TYPE_CHECKING:
    from copperlint.tools.mixed_proposer import _Board, _Pins

_I = re.IGNORECASE
INTERNAL_REF_FN: Final = re.compile(
    r"^(V?REF_?OUT\w*|REF_?IO\w*|VREF_?IO\w*|V?REF_?CAP\w*|V?REF_?BYP\w*|V?REF_?BYPASS\w*|V?REF_?DEC\w*|"
    r"BYPASS_?REF\w*|REFOUT)$",
    _I,
)
"""Pin functions of a converter's own reference output or bypass pin."""
MIDRAIL_FN: Final = re.compile(r"^(VMID\w*|VCOM\w*|VCM\w*|CM|CMOUT|COMMON_?MODE\w*|MIDRAIL|VMIDREF)$", _I)
"""Common-mode / mid-rail bias pins (codec VMID, VCOM): a bypassed bias level, not a reference output."""
_PASSIVE_PREFIX: Final = ("R", "L", "FB", "FL")


def _net_is_bypass_only(b: _Board, net: str, conv_rows: Sequence[int]) -> bool:
    """Only converter pads and capacitors on the net (at least one capacitor to ground)."""
    caps = 0
    for row, idx in b.pads_by_net.get(net, ()):
        fp = b.static.footprints[row]
        if row in conv_rows:
            continue
        if b.is_cap(fp):
            other = [p.net for j, p in enumerate(fp.pads) if j != idx and p.net is not None]
            if any(b.is_ground(n) for n in other):
                caps += 1
            continue
        return False
    return caps > 0


def _is_midrail(fn: str | None, net: str | None) -> bool:
    """A pin or net named like a common-mode / mid-rail bias."""
    local = net.rsplit("/", 1)[-1] if net else ""
    return bool((fn and MIDRAIL_FN.match(fn)) or (local and MIDRAIL_FN.match(local)))


def propose_internal_references(
    b: _Board,
    al: Callable[[Footprint], str],
    conv_rows: Sequence[int],
    conv_pins: Mapping[int, _Pins],
    used_nets: set[str],
    entry_id: Callable[[str, str], str],
    source: str,
    clean_fn: Callable[[str | None], str],
    pin_of: Callable[[Callable[[Footprint], str], Footprint, Any], str],
    caps_on: Callable[[_Board, Sequence[str]], list[int]],
) -> list[dict[str, Any]]:
    """``references`` entries (``internal: true``, ``proposed``) for the converters in ``conv_rows``."""
    static = b.static
    # net -> converter reference pins on it (any converter), the loads of an internal reference
    ref_pins: dict[str, list[tuple[int, int]]] = {}
    for row in conv_rows:
        for idx in conv_pins[row].reference:
            net = static.footprints[row].pads[idx].net
            if net is not None:
                ref_pins.setdefault(net, []).append((row, idx))
    out: list[dict[str, Any]] = []
    done: set[str] = set(used_nets)
    for row in sorted(conv_rows, key=lambda r: (static.footprints[r].ref, r)):
        fp = static.footprints[row]
        found: list[tuple[int, str, str]] = []  # pad index, net, evidence
        seen_numbers: set[str] = set()
        for idx, pad in enumerate(fp.pads):
            if pad.net is None or not pad.number or pad.number in seen_numbers:
                continue
            fn = clean_fn(pad.pinfunction)
            if fn and INTERNAL_REF_FN.match(fn) and not b.is_ground(pad.net) and not _is_midrail(fn, pad.net):
                seen_numbers.add(pad.number)
                found.append((idx, pad.net, f"pin {fp.ref}.{pad.number} is named {fn}"))
        for idx in conv_pins[row].reference:
            pad = fp.pads[idx]
            if pad.net is None or pad.number in seen_numbers or pad.net in used_nets:
                continue
            if b.is_ground(pad.net) or not _net_is_bypass_only(b, pad.net, conv_rows):
                continue
            fn = clean_fn(pad.pinfunction)
            if _is_midrail(fn, pad.net):
                continue
            seen_numbers.add(pad.number)
            found.append(
                (
                    idx,
                    pad.net,
                    f"pin {fp.ref}.{pad.number} ({fn or 'reference'}) is on a net with only converter pins and capacitors",
                )
            )
        found.sort(
            key=lambda t: (
                int(fp.pads[t[0]].number) if fp.pads[t[0]].number.isdigit() else 10**9,
                fp.pads[t[0]].number,
            )
        )
        for idx, net, why in found:
            if net in done:
                continue
            done.add(net)
            pad = fp.pads[idx]
            loads = sorted(
                {
                    pin_of(al, static.footprints[r], static.footprints[r].pads[i])
                    for r, i in ref_pins.get(net, [])
                }
                | {pin_of(al, fp, pad)}
            )
            e: dict[str, Any] = {
                "id": entry_id("REFINT", f"{fp.ref}_{pad.number}"),
                "part": al(fp),
                "internal": True,
                "output_pin": pin_of(al, fp, pad),
                "load_pins": loads,
            }
            caps = caps_on(b, [net])
            if caps:
                e["caps"] = [al(static.footprints[r]) for r in caps]
            e["provenance"] = {
                "by": "auto",
                "source": source,
                "evidence": f"internal reference of {fp.ref}: {why}; net {net}"
                + (
                    f"; capacitors {', '.join(static.footprints[r].ref for r in caps)}"
                    if caps
                    else "; no capacitor on the net"
                )
                + "; confirm in the data sheet that the converter uses its internal reference",
            }
            e["status"] = "proposed"
            out.append(e)
    return out
