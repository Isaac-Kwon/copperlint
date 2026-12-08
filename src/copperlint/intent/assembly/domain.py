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


_PIN_ROLE_NAMES: Final[tuple[tuple[str, frozenset[str]], ...]] = (
    ("VIN", frozenset({"VIN", "PVIN", "AVIN", "VINP", "VIN1", "VIN2", "VIN3", "PVIN1", "PVIN2"})),
    ("VOUT", frozenset({"VOUT", "PVOUT", "VOUT1", "VOUT2", "VOUT3", "VREG"})),
    ("EN", frozenset({"EN", "ENABLE", "SHDN", "SHUTDOWN", "ON", "UV", "RUN", "ONOFF", "EN1", "EN2", "EN3"})),
    (
        "SS",
        frozenset({"SS", "NR", "SSNR", "SOFTSTART", "TRACK", "TRACKSS", "BYP", "BYPASS", "REFBYP", "CNR"}),
    ),
    ("FB", frozenset({"FB", "VFB", "ADJ", "ADJUST", "VADJ", "SET", "FBK", "FB1", "FB2", "FB3"})),
    ("PG", frozenset({"PG", "PGOOD", "PWRGD", "POWERGOOD", "PGFB"})),
    ("COMP", frozenset({"COMP", "VC", "ITH", "CMP", "COMP1", "COMP2"})),
    ("BST", frozenset({"BST", "BOOT", "BOOTSTRAP", "CBOOT", "BST1", "BST2", "BOOT1", "BOOT2"})),
    ("SW", frozenset({"SW", "LX", "PHASE", "VSW", "SWITCH", "SWX", "SW1", "SW2", "SW3", "LX1", "LX2"})),
)
"""``(role, names)`` of a regulator pin by its function name, upper case, spaces, underscores and markup
removed; ``/`` separates alternatives (``SS/NR``). Digits are only allowed where listed, so that ``IN1`` of a
multiplexer says nothing (heuristic)."""

_GENERIC_PIN: Final = {"IN": ("VIN", "power_in"), "OUT": ("VOUT", "power_out")}
"""Generic names that name a regulator pin only with this pin type."""


def pin_function(pad: Pad) -> str | None:
    """Function name of a pin without the ``_<pad number>`` suffix KiCad appends to it, or ``None``."""
    fn = pad.pinfunction
    if not fn:
        return None
    suffix = f"_{pad.number}"
    return fn[: -len(suffix)] if pad.number and fn.endswith(suffix) and len(fn) > len(suffix) else fn


def pin_roles(pad: Pad) -> frozenset[str]:
    """Regulator roles of a pin from its function name and type: ``VIN``, ``VOUT``, ``EN``, ``SS`` (soft
    start, noise reduction, bypass), ``FB`` (feedback, adjust), ``PG``, ``COMP``, ``BST``, ``SW``. Empty when
    the name says none."""
    fn = pin_function(pad)
    if not fn:
        return frozenset()
    out: set[str] = set()
    for alt in re.sub(r"[\s_#~{}]", "", fn).upper().split("/"):
        generic = _GENERIC_PIN.get(alt)
        if generic is not None and pad.pintype == generic[1]:
            out.add(generic[0])
        for role, names in _PIN_ROLE_NAMES:
            if alt in names:
                out.add(role)
    return frozenset(out)


def regulator_kind(pads: Iterable[Pad]) -> str | None:
    """``switcher`` for a part with a switch node, an input and a feedback, compensation, bootstrap or enable
    pin; ``ldo`` for one with an input, an output and a control pin or a power-typed pair; else ``None``
    (heuristic)."""
    roles: set[str] = set()
    typed_in = typed_out = False
    for pad in pads:
        r = pin_roles(pad)
        roles |= r
        typed_in |= "VIN" in r and pad.pintype == "power_in"
        typed_out |= "VOUT" in r and pad.pintype == "power_out"
    if "SW" in roles and "VIN" in roles and roles & {"FB", "COMP", "BST", "EN"}:
        return "switcher"
    if "VIN" in roles and "VOUT" in roles and (roles & {"EN", "SS", "FB", "PG"} or (typed_in and typed_out)):
        return "ldo"
    return None
