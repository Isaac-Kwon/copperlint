"""Domain evidence from the facts, for a cluster whose seed no approved intent entry places in a domain. Pure.

Three sources, read in this order by the proposer: the names of the supply and ground nets the seed's pads
touch (``AVDD`` / ``AGND`` are analog, ``DVDD`` / ``VDDIO`` digital, both on one part mixed); a power output
pin on a supply net (a regulator: power); the name of the schematic sheet (``Sheetname`` of the footprint, the
deepest sheet whose name says something wins). Generic names (``+5V``, ``GND``, ``Sheet1``) say nothing, and
then the domain stays ``None``. All patterns are heuristics. The plan schema has no RF domain: a sheet named
like a radio gives ``None``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Final

from copperlint.core.model import Footprint, Pad

_I = re.IGNORECASE

_ANALOG_RAIL: Final = re.compile(
    r"(^|[^A-Z])(A(VDD|VCC|VSS|VEE|GND|VREF)|(VDD|VCC|VSS|VEE|GND)A|V_?REF|REF(IN|OUT|P|N)?|ANA(LOG)?)"
    r"(?![A-Z])|^A(VDD|VCC|VSS|VEE|GND)",
    _I,
)
_DIGITAL_RAIL: Final = re.compile(
    r"(^|[^A-Z])(D(VDD|VCC|VSS|GND)|(VDD|VCC|VSS|GND)D|(VDD|VCC)_?IO|IO_?(VDD|VCC)|VIO|DIG(ITAL)?)"
    r"(?![A-Z])|^D(VDD|VCC|VSS|GND)",
    _I,
)
_REFERENCE_RAIL: Final = re.compile(r"(^|[^A-Z])V?_?REF", _I)

SHEET_WORDS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("rf", re.compile(r"\b(RF|radio|antenna|wireless|LNA|BLE|wi-?fi|lora|GNSS|GPS)\b", _I)),
    ("power", re.compile(r"\b(power|PSU|supply|supplies|regulat\w*|LDO|DC-?DC|buck|boost|charger)\b", _I)),
    ("mixed", re.compile(r"\b(ADC|DAC|converter|codec|mixed)\b", _I)),
    (
        "analog",
        re.compile(
            r"\b(analog|analogue|AFE|front[ -]?end|amp\w*|sensor\w*|VREF|reference|filter|bias|signal "
            r"condition\w*|measure\w*)\b",
            _I,
        ),
    ),
    (
        "digital",
        re.compile(
            r"\b(digital|logic|MCU|CPU|FPGA|SoC|processor|micro\w*|GPIO|comm\w*|USB|ethernet|PCIe?|UART|SPI|I2C|"
            r"CAN|interface|host|memory|DDR|flash)\b",
            _I,
        ),
    ),
)
"""``(domain, pattern)`` of sheet names; the first that matches a sheet name wins (heuristic)."""

DOMAINS: Final = frozenset({"analog", "digital", "power", "mixed"})
"""Domains the plan schema allows (``null`` aside)."""


_SUPPLY_FN: Final = re.compile(r"^(\+?(IO|[ADP])?V(DD|CC|EE|SS|IN|S|BAT|SUP)[+-]?\w*|V[+-]\w*|PVIN\w*)$", _I)
"""Pin function names of a supply pin (spaces, underscores and markup removed first)."""


def is_supply_pin(pad: Pad) -> bool:
    """A power pin by its type, or by its function name when the schematic left the type out or
    ``unspecified`` (heuristic)."""
    if pad.pintype in ("power_in", "power_out"):
        return True
    fn = pad.pinfunction
    return fn is not None and _SUPPLY_FN.match(re.sub(r"[\s_{}~]", "", fn)) is not None


def _base(net: str) -> str:
    return net.rsplit("/", 1)[-1]


def rail_domain(nets: Iterable[str]) -> str | None:
    """Domain the names of supply and ground nets give: analog, digital, mixed (both) or ``None``."""
    seen: set[str] = set()
    for net in nets:
        name = _base(net)
        if _ANALOG_RAIL.search(name):
            seen.add("analog")
        elif _DIGITAL_RAIL.search(name):
            seen.add("digital")
    if not seen:
        return None
    return next(iter(seen)) if len(seen) == 1 else "mixed"


def is_reference_rail(net: str) -> bool:
    return _REFERENCE_RAIL.search(_base(net)) is not None


def sheet_domain(fp: Footprint) -> str | None:
    """Domain the schematic sheet name says, deepest sheet first; ``None`` when no name says one or it says
    RF (the plan schema has no RF domain)."""
    name = fp.field("Sheetname") or ""
    for seg in reversed([s for s in name.split("/") if s.strip()]):
        for dom, pat in SHEET_WORDS:
            if pat.search(seg):
                return dom if dom in DOMAINS else None
    return None
