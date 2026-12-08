# ruff: noqa: E501
"""Proposer for the analog supply sections: ``supply_chains`` and ``ldos``.

Runs inside ``tools.mixed_proposer.propose_mixed`` and reads the same board indexes. Every entry is
``status: proposed``, ``provenance.by: auto`` with an evidence string. Nothing electrical is invented:

* ``supply_chains``: one per proposed ``psu_filter`` entry: ``rails`` are its raw and clean net and
  ``sensitive_loads`` its load pins. Which loads are noisy is a design decision and is never proposed;
* ``ldos``: an IC (not a converter, a switching regulator or a reference) with exactly one input-named pin
  (VIN, IN), one output-named pin (VOUT, OUT) and a ground pin, no switch-node pin, whose value or library
  name reads as a linear regulator, and whose output net carries a capacitor to ground and the supply pin of
  another IC. ``loads`` are those supply pins. ``ground_nets``, ``source``, ``sense`` and every limit stay
  out (the owner declares them).

``PDN-CAPSET`` has no proposer: the capacitor set is the vendor's table, which the board does not show.

Pure: no files, no network. Deterministic: entries sorted by part reference.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

from copperlint.core.model import Footprint

if TYPE_CHECKING:
    from copperlint.tools.mixed_proposer import _Board

_I = re.IGNORECASE
_IN_FN: Final = re.compile(r"^(VIN|IN|VI|VCCIN|INPUT|VIN_?\d?)$", _I)
_OUT_FN: Final = re.compile(r"^(VOUT|OUT|VO|OUTPUT|VOUT_?\d?)$", _I)
_GND_FN: Final = re.compile(r"^(GND|VSS|AGND|PGND|GROUND|EP|PAD)\w*$", _I)
_SWITCH_FN: Final = re.compile(r"^(SW|LX|PH|SWITCH|VSW|BOOT|BST|SW\d)$", _I)
_LDO_NAME: Final = re.compile(
    r"(ldo|regulator|linear|1117|ams1117|ap2112|ap7\d|tps7\d|tlv7\d|lt17\d\d|lt30\d\d|adp1\d\d\d|adp7\d\d|mic5\d\d\d|"
    r"xc6\d+|mcp17\d\d|lp29\d\d|lp59\d\d|lp38\d\d|ncp1\d\d\d|me6\d+|rt9\d+|lm317|lm337|lm78|l78|l79|mcp1700|ld1117|ld3985|lm2937|lm1086)",
    _I,
)
_SUPPLY_FN: Final = re.compile(r"^(V\w*(DD|CC|S)\w*|AV\w+|DV\w+|VIN|VCC\w*|VDD\w*|VS\w*|VA\d?|VD\d?)$", _I)


def _fn(function: str | None) -> str:
    from copperlint.tools.mixed_proposer import _clean_fn

    return _clean_fn(function)


def _supply_pad(fp: Footprint, index: int) -> bool:
    p = fp.pads[index]
    return p.pintype == "power_in" or bool(_SUPPLY_FN.match(_fn(p.pinfunction)))


def propose_supply_chains(
    b: _Board,
    al: Callable[[Footprint], str],
    filters: Sequence[Mapping[str, Any]],
    entry_id: Callable[[str, str], str],
    source: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in filters:
        if f.get("kind") != "psu_filter" or not f.get("loads"):
            continue
        raw, clean = str(f["raw_net"]), str(f["clean_net"])
        out.append(
            {
                "id": entry_id("PSUCH", str(f["id"])),
                "rails": [raw, clean],
                "sensitive_loads": list(f["loads"]),
                "provenance": {
                    "by": "auto",
                    "source": source,
                    "evidence": f"psu_filter entry {f['id']} joins {raw} to {clean}; its load pins are taken as the sensitive loads; noisy loads are not proposed",
                },
                "status": "proposed",
            }
        )
    return sorted(out, key=lambda e: str(e["id"]))


def propose_ldos(
    b: _Board,
    al: Callable[[Footprint], str],
    skip_rows: set[int],
    entry_id: Callable[[str, str], str],
    source: str,
) -> list[dict[str, Any]]:
    fps = b.static.footprints
    out: list[dict[str, Any]] = []
    for row, fp in enumerate(fps):
        if row in skip_rows or b.role(fp) != "ic" or len(fp.pads) < 3 or len(fp.pads) > 16:
            continue
        names = [(i, _fn(p.pinfunction)) for i, p in enumerate(fp.pads) if p.net is not None]
        ins = [i for i, n in names if _IN_FN.match(n)]
        outs = [i for i, n in names if _OUT_FN.match(n)]
        if len({fp.pads[i].net for i in ins}) != 1 or len({fp.pads[i].net for i in outs}) != 1:
            continue
        if not any(_GND_FN.match(n) for _, n in names) or any(_SWITCH_FN.match(n) for _, n in names):
            continue
        ident = " ".join(
            [fp.field("Value") or "", fp.lib_id.split(":", 1)[-1], fp.field("Description") or ""]
        )
        if not _LDO_NAME.search(ident):
            continue
        out_net, in_net = str(fp.pads[outs[0]].net), str(fp.pads[ins[0]].net)
        if out_net == in_net:
            continue
        loads: list[str] = []
        has_cap = False
        for r, i in sorted(b.pads_by_net.get(out_net, ()), key=lambda t: (fps[t[0]].ref, t[1])):
            if r == row:
                continue
            other = fps[r]
            if b.is_cap(other):
                has_cap = True
            elif b.role(other) == "ic" and (_supply_pad(other, i)):
                loads.append(f"{al(other)}.{other.pads[i].number}")
        if not has_cap or not loads:
            continue
        out.append(
            {
                "id": entry_id("LDO", fp.ref),
                "ic": al(fp),
                "input_pin": f"{al(fp)}.{fp.pads[ins[0]].number}",
                "output_pin": f"{al(fp)}.{fp.pads[outs[0]].number}",
                "loads": loads,
                "provenance": {
                    "by": "auto",
                    "source": source,
                    "evidence": f"{fp.ref} ({(fp.field('Value') or '').strip()}) has input pin {fp.pads[ins[0]].number} on {in_net} and output pin {fp.pads[outs[0]].number} on {out_net}, which carries a capacitor and supplies {', '.join(loads)}; ground_nets, source and sense are not proposed",
                },
                "status": "proposed",
            }
        )
    return sorted(out, key=lambda e: str(e["id"]))
