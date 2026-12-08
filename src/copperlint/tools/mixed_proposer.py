# ruff: noqa: E501
"""Proposer for the mixed-signal intent sections: ``data_converters``, ``references``, ``ground_domains``.

From facts only (part values, MPN-like fields, footprint names, pin functions, net names, zones, pad
connectivity) it drafts entries the mixed-signal rules read. Every entry is ``status: proposed`` with
``provenance.by: auto`` and an evidence string; the tool never approves anything, and what it cannot read
from the board it leaves out (the datasheet's ground pin policy, star-point return pins, ...). Deterministic:
same board gives the same document, entries sorted by part reference / net name.

A pin is classified from its pin function when the footprint has one (KiCad 6 and later boards usually do),
else from the name of the net on the pad, else from the net's neighbours one passive away (an auto-named
net that reaches an analog-named net through a series resistor is an analog input). Whatever stays
unclassified is listed in the summary, not guessed.

Pure: reads values, no files, no network.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Final

from copperlint.core.model import BoardStatic, Footprint, Pad, Placement, Routing
from copperlint.intent.facts import extract_facts, ref_prefix, strip_path
from copperlint.rules.builtin._mixed import GROUND_FUNCTION

PROPOSER_VERSION: Final = 4
SOURCE: Final = f"mixed-proposer@{PROPOSER_VERSION}"
SECTIONS: Final = (
    "data_converters",
    "references",
    "ground_domains",
    "filters",
    "symmetric_pairs",
    "guards",
    "sensor_chains",
    "regulators",
    "hot_loops",
    "clocks",
    "analog_channels",
    "ac_couplings",
    "supply_chains",
    "ldos",
)
MIN_CONVERTER_PADS: Final = 6
"""A converter part has at least this many pads (rules out single-gate and 3-pin parts)."""
MIN_DOMAIN_PARTS: Final = 3
"""A ground net names a domain when it has a zone or pads on at least this many parts (a connector pin and one
series resistor is an input return, not a ground)."""
MAX_ZERO_OHM: Final = Decimal("1")
"""A resistor of at most this value counts as a ground bridge (a jumper); heuristic."""

_I = re.IGNORECASE

# --------------------------------------------------------------------------- part families

_CONVERTER_FAMILIES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    (
        "codec",
        re.compile(
            r"^(TLV320|WM87\d\d|WM89\d\d|CS42\d\d|AK45\d\d|SGTL5000|PCM30\d\d|PCM31\d\d|ADAU1\d{3}|ES83\d\d|"
            r"NAU88\d\d|AIC\d\d|TAS\d{4}|TAC\d{4})",
            _I,
        ),
    ),
    (
        "adc",
        re.compile(
            r"^(ADS\d{3,4}|AD7[0-9]\d{2,3}|AD4\d{3}|AD9\d{3}|MCP3\d{3}|MCP33\d\d|MAX11\d{3}|"
            r"LTC2[3-5]\d\d|LTC1\d{3}|ADC\d{3,}|TLC\d{4}|PCM18\d\d|PCM42\d\d|CS53\d\d|CS55\d\d|ADS7|LTC23|"
            r"MAX1[0-4]\d{3}|ADC128|TLA2\d{3}|INA2\d{2})",
            _I,
        ),
    ),
    (
        "dac",
        re.compile(
            r"^(AD5[3-7]\d{2}|AD56\d\d|DAC\d{4,}|MCP4[7-9]\d\d|LTC26\d\d|MAX53\d\d|PCM51\d\d|PCM17\d\d|"
            r"TLV5\d{3}|ES90\d\d|CS43\d\d|AK44\d\d|AD74\d\d|AD7[3-4]\d\d|DAC\d{3,}|TLC5\d{3}|PCM27\d\d)",
            _I,
        ),
    ),
)

_REFERENCE_PARTS: Final = re.compile(
    r"^(REF\d{2,4}|ADR\d{3,4}|LTC66\d\d|LT66\d\d|LT1\d{3}|MAX6[0-9]{3}|TL431|LM4040|LM4041|LM4120|LM4125|"
    r"LM4132|LM4140|ISL21\d+|AD780|AD586|AD584|X60008|MCP1501|MCP1541|REF\d{2}[A-Z]?)",
    _I,
)

_EXCLUDE_PARTS: Final = re.compile(
    r"^(AD8\d{3}|OPA|LM3|TL07|NE55|LMV|TPS|LT3|LTC3|LTC4|MIC5|L78|L79|AMS1117)", _I
)

# --------------------------------------------------------------------------- pin function / net name tables

_GROUND_FN: Final = re.compile(r"^([A-Z0-9]+_)*[A-Z]{0,4}(GND|VSS)\d*[A-Z0-9_]*$|^(GND|VSS)[ADP]$", _I)
_ANALOG_GROUND_FN: Final = re.compile(r"^(A|REF|S|SIG)_?(GND|VSS)|^(GND|VSS)A|^AIN_?GND", _I)
_DIGITAL_GROUND_FN: Final = re.compile(r"^(D|IO)(GND|VSS)|^(GND|VSS)D|^DIG_?GND", _I)
_REFERENCE_FN: Final = re.compile(
    r"^(V?REF[PN+\-]?\d*|REFIN[PN+\-]?\d*|VREFIN\w*|REFOUT\w*|VREF[A-Z]*|REF[A-Z]*\d?|VCM|VMID|VCOM|REFCAP\w*)$",
    _I,
)
_NOT_REFERENCE_FN: Final = re.compile(r"^REF(SEL|IN_?SEL)|^REFERENCE_?SEL|SEL$", _I)
_CLOCK_FN: Final = re.compile(
    r"^(MCLK\w*|CLK|CLKIN|CLKI|EXTCLK|XTI|XTO|XIN|XOUT|XI|XO|OSC\w*|CLKOUT|MCLKI|MCLKO)$", _I
)
_DIGITAL_FN: Final = re.compile(
    r"^(SCLK|SCK|SCL|SDA|SDI|SDO|SDIN|SDOUT|SDATA\w*|DIN\d*|DOUT\d*|MOSI|MISO|CS\w*|NCS|SYNC\w*|DRDY\w*|RDY|"
    r"RESET\w*|RST\w*|NRST|START|PWDN\w*|PDN\w*|CONVST\w*|BUSY|BCLK|WCLK|LRCK|LRCLK|FS\w*|DATA\w*|D\d+|DB\d+|"
    r"WR\w*|RD\w*|LDAC\w*|CLR\w*|GPIO\w*|IRQ\w*|INT\w*|MFP\d|MODE\w*|ADDR\w*|A\d|SPI\w*|I2S\w*|PCM\w*|DAISY|"
    r"DEM\w*|FORMAT|FILT\w*|DSYNC|ALERT|OVF|OS\d|RANGE|BYTE|SER|CKS|XCS|CLKSEL|SEL\w*|ENABLE|EN|MUTE\w*|"
    r"DVALID|DRDYB|OUTEN\w*|FSYNC|CS|SYNC|TRIG\w*|ADCLK)$",
    _I,
)
_ANALOG_FN: Final = re.compile(
    r"^(AIN\w*|AIN?[+\-PN]\d*|IN\d*[+\-PNLRM]?\d*|INP\d*|INN\d*|VIN\w*|CH\d+\w*|AI\d+\w*|ANALOG\w*|MIC\w*|LINE\w*|"
    r"LIN\w*|RIN\w*|VOUT\w*|OUT\d*[A-Z]?|AOUT\w*|DACOUT\w*|LOUT\w*|ROUT\w*|LHPOUT|RHPOUT|HP\w*|IOUT\w*|"
    r"AO\d*|SIG\w*|SENSE\w*|AINCOM|COM|VINP|VINN|DAC\d*[A-Z]?|AOUT[A-D]|VOUT[A-D]|L[RO]\w*P|L[RO]\w*M|"
    r"HPL\w*|HPR\w*|ML\d\w*|MBIAS|IN[LR]\w*|OUT[LR]\w*|(LEFT|RIGHT)_\w+)[+\-]?$",
    _I,
)

_NET_ANALOG: Final = re.compile(
    r"(^|[^A-Z])(AIN|AD\d[+\-PN]?$|IN\d+[PN+\-]?(_ADC|_FILT)?$|VIN|CH\d|MIC|LINE|VOUT|AOUT|ANALOG|HP[LR]|"
    r"[LR]OUT|LOUT|ROUT|AO\d|DACOUT|IN[LR]?[+\-]|ML\d|HPLOUT|HPROUT|L_LO[PM]|R_LO[PM]|SENSE)",
    _I,
)
_NET_REFERENCE: Final = re.compile(
    r"(^|[^A-Z])(VREF|REFP|REFN|REF[+\-]|REFIN|REFOUT|[0-9.]+V_?REF|VREF[PN])", _I
)
_NET_CLOCK: Final = re.compile(
    r"(^|[^A-Z])(MCLK|CLKIN|XTAL|OSC|\d+MH[Zz]|EXTCLK|AFE_CLK|CLK)$|MH[Zz]_?IN", _I
)
_NET_SERIAL_CLOCK: Final = re.compile(r"(PCM|I2S|SPI|SD|B|S)_?CLK$", _I)
_AUDIO_CONNECTOR: Final = re.compile(r"Jack|Audio|3\.5|BNC|SMA|RCA|Phone|Mic|Banana|Coax", _I)
_NET_DIGITAL: Final = re.compile(
    r"(^|[^A-Z])(SCLK|SCK|SCL|SDA|MOSI|MISO|CS|DIN|DOUT|SDIN|SDO|SDI|DRDY|RESET|RST|START|SYNC|CONVST|BUSY|"
    r"LDAC|CLR|I2S\w*|PCM\w*|BCLK|LRCK|DATA|ADC_(MISO|MOSI|SCK|START|CS)|PK\d|PP\d|CLK|CLR|DIAG)",
    _I,
)
_SUPPLY_FN: Final = re.compile(
    r"^[A-Z]{0,4}(VDD|VCC|VEE|VBAT|VIO|VPP|VSUP|VBUS)[A-Z0-9_+\-]*$|^V[SD]+[+\-]$", _I
)
"""A supply pin (``AVDD``, ``HPVDD``, ``DVCC``, ``VEE``): never an analog / digital signal pin."""
_REFERENCE_OUT_FN: Final = re.compile(r"^(V?REFOUT\w*|VREF_?OUT)$", _I)
"""The converter's own internal reference output: it drives the reference net, it is not a load on it."""
_THERMAL_FN: Final = re.compile(r"^(EP|PAD|EPAD|THERMAL|TAB|PowerPAD)$", _I)
_SLASH_RE: Final = re.compile(r"\{slash\}|[~{}]")

# ground-name role tokens
_GROUND_EXCLUDE: Final = re.compile(r"^(EARTH|CHASSIS|PE|FG|SHIELD|SHLD|FRAME)", _I)
_ANALOG_GND: Final = re.compile(
    r"^(A|AN|ANA|AIN|REF|S|SIG|ANALOG)_?(GND|VSS)|^(GND|VSS)_?(A|AN|ANA|ANALOG|AIN|REF)(\b|_|$)|^AVSS|"
    r"(^|_)(AGND|GNDA|AVSS|ANALOG_?GND)($|_)|^AIN_?GND",
    _I,
)
_DIGITAL_GND: Final = re.compile(
    r"^(D|DIG|DIGITAL|LOGIC|IO)_?(GND|VSS)|^(GND|VSS)_?(D|DIG|DIGITAL|LOGIC)(\b|_|$)|^DVSS|"
    r"(^|_)(DGND|GNDD|DIG_?GND|DIGITAL_?GND)($|_)",
    _I,
)
_POWER_GND: Final = re.compile(r"^(P|PWR|POWER)_?GND|^GND_?(P|PWR|POWER)($|_)|(^|_)PGND($|_)", _I)

_VSS_NET: Final = re.compile(r"^[AD]VSS\w*$", _I)
_CAP_PREFIXES: Final = frozenset({"C", "CN", "CP"})
_NON_TIE_PREFIXES: Final = frozenset(
    {"C", "CN", "CP", "D", "LED", "ZD", "TVS", "Q", "U", "IC", "J", "P", "TP", "RN"}
)


# --------------------------------------------------------------------------- results


@dataclass(frozen=True, slots=True)
class MixedProposal:
    """Proposed entries per section, the component alias table they use, and a summary."""

    sections: Mapping[str, list[dict[str, Any]]]
    components: Mapping[str, dict[str, str]]
    summary: Mapping[str, Any]

    def document(self, name: str = "board") -> dict[str, Any]:
        """A standalone intent document (schema ``copperlint/intent@0``)."""
        doc: dict[str, Any] = {"schema": "copperlint/intent@0", "project": {"name": name}}
        if self.components:
            doc["components"] = dict(self.components)
        for s in SECTIONS:
            if self.sections.get(s):
                doc[s] = list(self.sections[s])
        return doc


@dataclass(slots=True)
class _Pins:
    analog: list[int] = field(default_factory=list)
    reference: list[int] = field(default_factory=list)
    digital: list[int] = field(default_factory=list)
    clock: list[int] = field(default_factory=list)
    ground: list[int] = field(default_factory=list)
    analog_ground: list[int] = field(default_factory=list)
    digital_ground: list[int] = field(default_factory=list)
    unclassified: list[int] = field(default_factory=list)


# --------------------------------------------------------------------------- helpers


def _clean_fn(fn: str | None) -> str:
    if not fn:
        return ""
    text = _SLASH_RE.sub("", fn).strip().lstrip("/")
    text = re.split(r"[/(\s]", text)[0]
    return text.upper()


def _local(net: str) -> str:
    base = strip_path(net)
    return _SLASH_RE.sub("", base)


def _identity(fp: Footprint) -> list[str]:
    """Strings that may name the part, strongest first: MPN-like fields, value, footprint name."""
    out: list[str] = []
    for key in ("MPN", "Manufacturer_Part_Number", "Part Number", "PartNumber", "Mfr. Part #", "Mpn"):
        v = fp.field(key)
        if v and v.strip() not in ("", "~"):
            out.append(v.strip())
    v = fp.field("Value")
    if v and v.strip() not in ("", "~"):
        out.append(v.strip())
    out.append(fp.lib_id.split(":", 1)[-1])
    for key in ("Description", "Datasheet"):
        v = fp.field(key)
        if v and v.strip() not in ("", "~"):
            out.append(v.strip().replace("\\", "/").rsplit("/", 1)[-1])
    return out


def _weak_identity(fp: Footprint) -> list[str]:
    """The sheet file name: names the whole sheet, so it only counts when the pins agree."""
    v = fp.field("Sheetfile")
    return [v.rsplit(".", 1)[0]] if v and v.strip() not in ("", "~") else []


def _family(fp: Footprint, weak: bool = False) -> tuple[str, str] | None:
    """``(kind, matched identity)`` of a converter part, or ``None``."""
    for ident in _weak_identity(fp) if weak else _identity(fp):
        token = ident.replace(" ", "")
        if _EXCLUDE_PARTS.match(token):
            continue
        for kind, rx in _CONVERTER_FAMILIES:
            if rx.match(token):
                return kind, ident
    return None


_FN_ANALOG_IN: Final = re.compile(r"^(MIC|LINE|AIN|VIN|IN\d)", _I)
_FN_ANALOG_OUT: Final = re.compile(r"^(HP|LOUT|ROUT|VOUT|AOUT|LEFT_|RIGHT_|DACOUT)", _I)
_FN_SERIAL: Final = re.compile(r"^(SCLK|BCLK|WCLK|LRCK|LRCLK|DIN|DOUT|SDI|SDO|MOSI|MISO|SDIN|SDOUT|DRDY)", _I)


def _by_pin_names(fp: Footprint) -> tuple[str, str] | None:
    """A part whose pin functions read as analog inputs / outputs plus a serial audio or data interface."""
    fns = [_clean_fn(p.pinfunction) for p in fp.pads if p.pinfunction]
    n_in = sum(1 for f in fns if _FN_ANALOG_IN.match(f))
    n_out = sum(1 for f in fns if _FN_ANALOG_OUT.match(f))
    n_ser = sum(1 for f in fns if _FN_SERIAL.match(f))
    if n_ser < 2 or n_in + n_out < 2:
        return None
    kind = "codec" if n_in and n_out else ("adc" if n_in else "dac")
    return kind, f"pin functions ({n_in} analog in, {n_out} analog out, {n_ser} serial)"


_VENDOR_TI: Final = re.compile(
    r"^(ADS\d|DAC\d{3,}|PCM\d|TLV\d|TLC\d|TAS\d|TAC\d|AIC\d|TPA\d|ADC\d{3,}|TL\d|PGA\d|REF\d)", _I
)
_VENDOR_ADI: Final = re.compile(r"^(AD(?!S)[A-Z]{0,3}\d|LTC\d|LT\d|MAX\d|ADAU\d)", _I)


def _vendor_policy(fp: Footprint) -> tuple[str, str, str] | None:
    """``(vendor, ground_pin_policy, note)`` from the part name, or ``None`` for other vendors.

    Vendor guidance, not a measurement: the analog devices application note on grounding data converters
    joins every converter ground pin to the analog ground plane (``all_to_analog``); texas instruments data
    sheets keep the analog and digital grounds apart and join them at the converter (``split``). Only ever
    proposed; the owner has not chosen a default."""
    for ident in _identity(fp):
        token = ident.replace(" ", "")
        if _VENDOR_TI.match(token):
            return "TI", "split", "analog and digital grounds joined at the converter"
        if _VENDOR_ADI.match(token):
            return "ADI", "all_to_analog", "all converter ground pins to the analog ground plane"
    return None


def _excluded(fp: Footprint) -> bool:
    """The part is named like something that is not a converter (opamp, regulator, ...)."""
    return any(_EXCLUDE_PARTS.match(i.replace(" ", "")) for i in _identity(fp))


def _is_reference_part(fp: Footprint) -> str | None:
    for ident in _identity(fp):
        token = ident.replace(" ", "")
        if _REFERENCE_PARTS.match(token):
            return ident
    return None


def _token(alias: Callable[[Footprint], str], fp: Footprint) -> str:
    return alias(fp)


def _pin(alias: Callable[[Footprint], str], fp: Footprint, pad: Pad) -> str:
    return f"{alias(fp)}.{pad.number}"


def _parse_ohms(text: str) -> Decimal | None:
    from copperlint.rules.builtin.kelvin import parse_ohms

    return parse_ohms(text)


# --------------------------------------------------------------------------- the proposer


class _Board:
    """Indexes shared by the three proposers."""

    def __init__(
        self,
        static: BoardStatic,
        routing: Routing | None,
        facts: Mapping[str, Any],
        pin_names: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self.from_schematic: set[str] = set()
        """Keys of the footprints that got pin names from the schematic symbol."""
        self.original = static
        """The board as read (pin functions only where the file has them)."""
        if pin_names:
            static = self._with_pin_names(static, pin_names)
        self.static = static
        self.facts = facts
        self.kinds: dict[str, str] = {str(n["name"]): str(n["kind"]) for n in facts.get("nets", ())}
        self.roles: dict[str, str] = {
            str(c["id"]): str(c.get("role", "")) for c in facts.get("components", ())
        }
        self.zones: dict[str, int] = {}
        if routing is not None:
            for z in routing.zones:
                if z.net:
                    self.zones[z.net] = self.zones.get(z.net, 0) + 1
        self.pads_by_net: dict[str, list[tuple[int, int]]] = {}
        for row, fp in enumerate(static.footprints):
            for i, p in enumerate(fp.pads):
                if p.net is not None:
                    self.pads_by_net.setdefault(p.net, []).append((row, i))
        self.net_names = [n.name for n in static.nets]

    def _with_pin_names(self, static: BoardStatic, pin_names: Mapping[str, Mapping[str, Any]]) -> BoardStatic:
        """Fill pin function / type from the schematic symbol on pads that carry none."""
        fps: list[Footprint] = []
        for fp in static.footprints:
            names = pin_names.get(fp.key)
            if not names or all(p.pinfunction for p in fp.pads if p.number):
                fps.append(fp)
                continue
            pads: list[Pad] = []
            changed = False
            for p in fp.pads:
                d = names.get(p.number) if p.pinfunction is None else None
                if d is None:
                    pads.append(p)
                    continue
                changed = True
                pads.append(replace(p, pinfunction=d.name or None, pintype=p.pintype or d.pin_type))
            if changed:
                self.from_schematic.add(fp.key)
            fps.append(replace(fp, pads=tuple(pads)) if changed else fp)
        return replace(static, footprints=tuple(fps))

    def role(self, fp: Footprint) -> str:
        return self.roles.get(fp.key, "")

    def is_ground(self, net: str | None) -> bool:
        if net is None:
            return False
        if self.kinds.get(net) == "ground":
            return True
        # AVSS / DVSS: the facts read them as supply; as a net with its own zone or many pads it is a ground
        return bool(_VSS_NET.match(_local(net))) and (
            net in self.zones or len(self.pads_by_net.get(net, ())) >= 4
        )

    def is_cap(self, fp: Footprint) -> bool:
        return ref_prefix(fp.ref) in _CAP_PREFIXES or self.role(fp) == "capacitor"

    def ground_nets(self) -> list[str]:
        """Ground nets that can name a domain: not earth / chassis, with pads on at least two parts or a zone."""
        out: list[str] = []
        for n in sorted(self.net_names):
            if not self.is_ground(n) or _GROUND_EXCLUDE.match(_local(n)):
                continue
            parts = {r for r, _ in self.pads_by_net.get(n, ())}
            if len(parts) >= MIN_DOMAIN_PARTS or n in self.zones:
                out.append(n)
        return out


def _ground_role(net: str) -> str:
    name = _local(net)
    if _ANALOG_GND.search(name):
        return "analog"
    if _DIGITAL_GND.search(name):
        return "digital"
    if _POWER_GND.search(name):
        return "power"
    return "other"


def _classify_pad(b: _Board, row: int, idx: int, hop: bool = True) -> tuple[str, str] | None:
    """``(role, evidence)``: role in analog, reference, digital, clock, ground; None when unknown."""
    fp = b.static.footprints[row]
    pad = fp.pads[idx]
    net = pad.net
    if net is None or not pad.number:
        return None
    fn = _clean_fn(pad.pinfunction)
    if fn and _SUPPLY_FN.match(fn):
        return None
    if fn and _GROUND_FN.match(fn) and b.kinds.get(net) == "power" and not b.is_ground(net):
        return None  # a negative supply pin (AVSS on -12 V), not a ground return
    if fn:
        if _GROUND_FN.match(fn) and b.is_ground(net):
            return "ground", f"pin function {fn}"
        if _GROUND_FN.match(fn) and not _NOT_REFERENCE_FN.match(fn):
            return "ground", f"pin function {fn}"
        if _NOT_REFERENCE_FN.match(fn):
            return None
        if _CLOCK_FN.match(fn):
            return "clock", f"pin function {fn}"
        if _DIGITAL_FN.match(fn):
            return "digital", f"pin function {fn}"
        if _REFERENCE_OUT_FN.match(fn):
            return None
        if _REFERENCE_FN.match(fn):
            return "reference", f"pin function {fn}"
        if _ANALOG_FN.match(fn):
            return "analog", f"pin function {fn}"
    if b.is_ground(net) and fn and not _GROUND_FN.match(fn) and not _THERMAL_FN.match(fn):
        # a named pin that is not a ground, tied to ground (an unused input, a mode strap)
        return ("analog", f"pin function {fn}, tied to ground") if _ANALOG_FN.match(fn) else None
    if b.is_ground(net):
        return "ground", f"pad on ground net {net}"
    name = _local(net)
    if b.kinds.get(net) == "no_connect":
        return None
    if b.kinds.get(net) == "power":
        # a reference rail is classified as power by the facts; only its name makes it a reference pin
        return ("reference", f"net name {net}") if _NET_REFERENCE.search(name) else None
    auto = net.startswith("Net-(") or strip_path(net).startswith("Net-(")
    if auto:
        hint = _part_hint(b, net, row)
        if hint is not None:
            return hint
    if not auto:
        if _NET_REFERENCE.search(name):
            return "reference", f"net name {net}"
        if _NET_CLOCK.search(name) and not _NET_SERIAL_CLOCK.search(name):
            return "clock", f"net name {net}"
        if _NET_DIGITAL.search(name):
            return "digital", f"net name {net}"
        if _NET_ANALOG.search(name):
            return "analog", f"net name {net}"
    if hop:
        got = _hop_role(b, net, {row}, 2)
        if got is not None:
            return got, f"through series passives to an {got}-named net or connector"
    return None


def _hop_role(b: _Board, net: str, skip: set[int], depth: int) -> str | None:
    """Role of an auto-named net seen from its far side: the net's other pads are series passives whose
    far nets are named (or reach an audio / BNC style connector); all votes must agree."""
    votes: set[str] = set()
    for r2, i2 in b.pads_by_net.get(net, ()):
        if r2 in skip:
            continue
        f2 = b.static.footprints[r2]
        if b.role(f2) not in ("passive", "inductor"):
            return None
        for j, p in enumerate(f2.pads):
            if j == i2 or p.net is None or p.net == net:
                continue
            n = p.net
            if b.is_ground(n):
                if _ground_role(n) == "analog":
                    votes.add("analog")
                continue
            if b.kinds.get(n) == "power":
                continue
            named = _net_only_role(b, n)
            if named:
                votes.add(named)
                continue
            if any(
                b.role(b.static.footprints[r3]) == "connector"
                and _AUDIO_CONNECTOR.search(
                    b.static.footprints[r3].lib_id + " " + (b.static.footprints[r3].field("Value") or "")
                )
                for r3, _ in b.pads_by_net.get(n, ())
            ):
                votes.add("analog")
            elif depth > 1:
                deeper = _hop_role(b, n, skip | {r2}, depth - 1)
                if deeper:
                    votes.add(deeper)
    return next(iter(votes)) if len(votes) == 1 else None


def _part_hint(b: _Board, net: str, row: int) -> tuple[str, str] | None:
    """An auto-named net that ends at a jumper / header whose reference names its use (``JREFPOS1``)."""
    for r2, _i in b.pads_by_net.get(net, ()):
        if r2 == row:
            continue
        ref = b.static.footprints[r2].ref
        if re.match(r"^(J|JP|P|SJ|X)[A-Za-z_]", ref) and len(ref) > 3:
            if re.search(r"REF", ref, _I):
                return "reference", f"net on {ref} (reference jumper / header)"
            if re.search(r"CLK|OSC|XTAL", ref, _I):
                return "clock", f"net on {ref} (clock jumper / header)"
    return None


def _net_only_role(b: _Board, net: str) -> str | None:
    name = _local(net)
    if net.startswith("Net-(") or strip_path(net).startswith("Net-("):
        return None
    if _NET_REFERENCE.search(name):
        return "reference"
    if _NET_CLOCK.search(name) and not _NET_SERIAL_CLOCK.search(name):
        return "clock"
    if _NET_DIGITAL.search(name):
        return "digital"
    if _NET_ANALOG.search(name):
        return "analog"
    return None


def _converter_pins(b: _Board, row: int) -> _Pins:
    """Classify the connected pads of a part; every list holds pad indices (one per pad number)."""
    fp = b.static.footprints[row]
    pins = _Pins()
    seen_numbers: set[str] = set()
    for idx, pad in enumerate(fp.pads):
        if pad.net is None or not pad.number or pad.number in seen_numbers:
            continue
        seen_numbers.add(pad.number)
        got = _classify_pad(b, row, idx)
        if got is None:
            quiet = (
                b.kinds.get(pad.net) in ("power", "no_connect")
                or pad.pintype in ("power_in", "power_out")
                or b.is_ground(pad.net)
                or _REFERENCE_OUT_FN.match(_clean_fn(pad.pinfunction))
            )
            if not quiet:
                pins.unclassified.append(idx)
            continue
        role, _ev = got
        if role == "ground":
            pins.ground.append(idx)
            fn = _clean_fn(pad.pinfunction)
            if _ANALOG_GROUND_FN.match(fn) or (not fn and _ground_role(pad.net) == "analog"):
                pins.analog_ground.append(idx)
            elif _DIGITAL_GROUND_FN.match(fn) or (not fn and _ground_role(pad.net) == "digital"):
                pins.digital_ground.append(idx)
        else:
            getattr(pins, role).append(idx)
    return pins


def propose_mixed(
    static: BoardStatic,
    routing: Routing | None = None,
    facts: Mapping[str, Any] | None = None,
    alias: Callable[[Footprint], str] | None = None,
    pin_names: Mapping[str, Mapping[str, Any]] | None = None,
    placement: Placement | None = None,
) -> MixedProposal:
    """Draft ``data_converters``, ``references`` and ``ground_domains`` entries (all ``proposed``).

    ``facts`` default to the facts extractor on the same board; ``alias`` maps a footprint to the token the
    entries use (the label miner passes its own alias table); the default makes one from the reference.
    ``pin_names`` (``tools.sch_pins.schematic_pin_names``) supplies pin names for footprints whose pads have
    none (KiCad 4 / 5 boards); a pad's own pin function always wins."""
    if facts is None:
        facts = extract_facts(static, routing, None, {})
    b = _Board(static, routing, facts, pin_names)
    static = b.static
    table: dict[str, dict[str, str]] = {}
    used: set[str] = set()
    cache: dict[str, str] = {}

    def default_alias(fp: Footprint) -> str:
        if fp.key in cache:
            return cache[fp.key]
        base = re.sub(r"[^A-Za-z0-9_+-]", "_", fp.ref) or "X"
        if not (base[0].isalpha() or base[0] == "_"):
            base = "X" + base
        cand, i = base, 2
        while cand in used:
            cand = f"{base}_{i}"
            i += 1
        used.add(cand)
        cache[fp.key] = cand
        entry = {"sym_path": fp.symbol_path} if fp.symbol_path else {"fp_uuid": fp.fp_uuid}
        entry["ref"] = fp.ref
        table[cand] = entry
        return cand

    al = alias or default_alias
    sections: dict[str, list[dict[str, Any]]] = {s: [] for s in SECTIONS}
    unclassified: dict[str, list[str]] = {}
    ids: set[str] = set()

    def entry_id(prefix: str, ref: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_-]", "_", f"{prefix}_{ref}")
        cand, i = base, 2
        while cand in ids:
            cand = f"{base}_{i}"
            i += 1
        ids.add(cand)
        return cand

    # ---- converters
    conv_rows: list[int] = []
    conv_pins: dict[int, _Pins] = {}
    ground_info = _domains(b)
    for row, fp in sorted(enumerate(static.footprints), key=lambda t: (t[1].ref, t[1].key)):
        if len(fp.pads) < MIN_CONVERTER_PADS or b.role(fp) not in ("ic", "other", ""):
            continue
        fam = _family(fp)
        pins = _converter_pins(b, row)
        if fam is None:
            fam = None if _excluded(fp) else (_family(fp, weak=True) or _by_pin_names(fp))
            if fam is None or len(pins.analog) < 2 or len(pins.digital) < 2:
                continue
        kind, ident = fam
        if not (pins.analog or pins.reference or pins.digital or pins.ground):
            continue
        conv_rows.append(row)
        conv_pins[row] = pins
        e: dict[str, Any] = {
            "id": entry_id("CONV", fp.ref),
            "part": al(fp),
            "kind": kind,
        }
        for key, items in (
            ("analog_pins", pins.analog),
            ("reference_pins", pins.reference),
            ("digital_pins", pins.digital),
            ("clock_pins", pins.clock),
        ):
            if items:
                e[key] = [_pin(al, fp, fp.pads[i]) for i in sorted(items, key=lambda i: _pad_sort(fp, i))]
        # the rules derive the ground pins from the board's own pin functions when the entry lists none; list them
        # whenever that derivation would differ (legacy boards, names such as SIG_GND)
        orig = b.original.footprints[row]
        derived = {
            p.number
            for p in orig.pads
            if p.net is not None and p.pinfunction and GROUND_FUNCTION.match(p.pinfunction)
        }
        if pins.ground and derived != {fp.pads[i].number for i in pins.ground}:
            e["ground_pins"] = [
                _pin(al, fp, fp.pads[i]) for i in sorted(pins.ground, key=lambda i: _pad_sort(fp, i))
            ]
        a_nets, d_nets = ground_info.role_nets("analog"), ground_info.role_nets("digital")
        if a_nets and d_nets:
            e["analog_ground_nets"] = a_nets
            e["digital_ground_nets"] = d_nets
        ev = [f"{kind} by part name {ident}"]
        if fp.key in b.from_schematic:
            ev.append("pin names read from the schematic symbol")
        ev.append(
            "pins: "
            + ", ".join(
                f"{n} {name}"
                for n, name in (
                    (len(pins.analog), "analog"),
                    (len(pins.reference), "reference"),
                    (len(pins.digital), "digital"),
                    (len(pins.clock), "clock"),
                    (len(pins.ground), "ground"),
                )
                if n
            )
        )
        if pins.unclassified:
            unclassified[fp.ref] = sorted(fp.pads[i].number for i in pins.unclassified)
            ev.append(f"{len(pins.unclassified)} connected pins unclassified")
        vendor = _vendor_policy(fp)
        if vendor is None:
            ev.append("ground_pin_policy not proposed: the data sheet decides")
        else:
            name, policy, note = vendor
            e["ground_pin_policy"] = policy
            ev.append(
                f"ground_pin_policy {policy} proposed from vendor guidance ({name}: {note}), confirm in the data "
                "sheet; the owner has not chosen a default"
            )
        e["provenance"] = {"by": "auto", "source": SOURCE, "evidence": "; ".join(ev)}
        e["status"] = "proposed"
        sections["data_converters"].append(e)

    # ---- references
    external_nets: set[str] = set()
    ref_pin_nets: dict[str, list[tuple[int, int]]] = {}
    for row in conv_rows:
        for idx in conv_pins[row].reference:
            net = static.footprints[row].pads[idx].net
            if net is not None:
                ref_pin_nets.setdefault(net, []).append((row, idx))
    for row, fp in sorted(enumerate(static.footprints), key=lambda t: (t[1].ref, t[1].key)):
        ident = _is_reference_part(fp)
        if ident is None or len(fp.pads) < 3 or row in conv_rows:
            continue
        out_idx = _reference_output(fp, ref_pin_nets)
        if out_idx is None:
            continue
        out_net = fp.pads[out_idx].net
        assert out_net is not None
        loads = ref_pin_nets.get(out_net, [])
        if not loads:
            continue
        e = {
            "id": entry_id("REF", fp.ref),
            "part": al(fp),
            "output_pin": _pin(al, fp, fp.pads[out_idx]),
        }
        gpad = next(
            (p for p in fp.pads if p.number and p.net is not None and b.is_ground(p.net)),
            None,
        )
        if gpad is not None:
            e["ground_pin"] = _pin(al, fp, gpad)
        e["load_pins"] = sorted(
            {_pin(al, static.footprints[r], static.footprints[r].pads[i]) for r, i in loads},
        )
        lrow, lidx = loads[0]
        if conv_pins.get(lrow) and conv_pins[lrow].ground:
            ret = _return_pin(b, lrow, conv_pins[lrow])
            if ret is not None:
                e["return_pin"] = _pin(al, static.footprints[lrow], static.footprints[lrow].pads[ret])
        caps = _decoupling_caps(b, [out_net])
        if caps:
            e["caps"] = [al(static.footprints[r]) for r in caps]
        e["provenance"] = {
            "by": "auto",
            "source": SOURCE,
            "evidence": f"reference part {ident}; output net {out_net} feeds converter reference pin(s) "
            + ", ".join(e["load_pins"]),
        }
        e["status"] = "proposed"
        sections["references"].append(e)
        external_nets.add(out_net)

    # ---- internal references (converters that make their own reference)
    from copperlint.tools.internal_ref_proposer import propose_internal_references

    sections["references"].extend(
        propose_internal_references(
            b, al, conv_rows, conv_pins, external_nets, entry_id, SOURCE, _clean_fn, _pin, _decoupling_caps
        )
    )

    # ---- ground domains
    gd = _ground_domain_entry(b, al, conv_rows, conv_pins, ground_info, entry_id)
    if gd is not None:
        sections["ground_domains"].append(gd)

    # ---- analog front end sections
    from copperlint.tools.afe_proposer import propose_afe

    kinds = {row: _kind_of(sections["data_converters"], static.footprints[row], al) for row in conv_rows}
    sections.update(propose_afe(b, al, conv_rows, conv_pins, kinds, entry_id, SOURCE, placement))

    from copperlint.tools.switcher_proposer import propose_regulators

    sections["regulators"], loops, reg_summary = propose_regulators(
        b, al, set(conv_rows), entry_id, SOURCE, placement
    )
    sections["hot_loops"] = loops

    from copperlint.tools.converter_io_proposer import (
        enrich_converters,
        propose_ac_couplings,
        propose_channels,
        propose_clocks,
    )

    pin_counts = enrich_converters(b, al, conv_rows, conv_pins, sections["data_converters"])
    sections["clocks"], clock_summary = propose_clocks(b, al, conv_rows, conv_pins, entry_id, SOURCE)
    sections["analog_channels"] = propose_channels(b, al, conv_rows, conv_pins, entry_id, SOURCE)
    sections["ac_couplings"], ac_summary = propose_ac_couplings(b, al, conv_rows, conv_pins, entry_id, SOURCE)

    from copperlint.tools.psu_analog_proposer import propose_ldos, propose_supply_chains

    taken = {str(e.get("ic")) for e in sections["regulators"]} | {
        str(e.get("part")) for e in sections["references"]
    }
    skip_ldo = set(conv_rows) | {r for r, fp in enumerate(static.footprints) if al(fp) in taken}
    sections["supply_chains"] = propose_supply_chains(b, al, sections["filters"], entry_id, SOURCE)
    sections["ldos"] = propose_ldos(b, al, skip_ldo, entry_id, SOURCE)

    summary = {
        "version": PROPOSER_VERSION,
        **{s: len(sections[s]) for s in SECTIONS},
        "regulator_inductors_ambiguous": reg_summary["regulator_inductors_ambiguous"],
        **{f"converter_{k}": v for k, v in pin_counts.items()},
        **clock_summary,
        **ac_summary,
        "pin_names_from_schematic": len(b.from_schematic),
        "unclassified_pins": {k: v for k, v in sorted(unclassified.items())},
    }
    return MixedProposal(sections, dict(sorted(table.items())), summary)


def _kind_of(entries: Sequence[Mapping[str, Any]], fp: Footprint, al: Callable[[Footprint], str]) -> str:
    token = al(fp)
    return next((str(e["kind"]) for e in entries if e["part"] == token), "")


def _pad_sort(fp: Footprint, idx: int) -> tuple[int, str]:
    n = fp.pads[idx].number
    return (int(n), n) if n.isdigit() else (10**9, n)


def _reference_output(fp: Footprint, ref_pin_nets: Mapping[str, Any]) -> int | None:
    best: list[int] = []
    for i, p in enumerate(fp.pads):
        if p.net is None or not p.number:
            continue
        fn = _clean_fn(p.pinfunction)
        if fn and re.match(r"^(VOUT|OUT|OUTPUT|VREF|REF|REFOUT|VO|OUT[A-Z]?|VREFOUT|VREF_OUT)$", fn, _I):
            return i
        if p.net in ref_pin_nets:
            best.append(i)
    return best[0] if len(best) == 1 else None


def _return_pin(b: _Board, row: int, pins: _Pins) -> int | None:
    """The analog ground pin of the converter, or its only ground pin."""
    if pins.analog_ground:
        return min(pins.analog_ground, key=lambda i: _pad_sort(b.static.footprints[row], i))
    nets = {b.static.footprints[row].pads[i].net for i in pins.ground}
    if len(nets) == 1 and pins.ground:
        return min(pins.ground, key=lambda i: _pad_sort(b.static.footprints[row], i))
    return None


def _decoupling_caps(b: _Board, nets: Sequence[str]) -> list[int]:
    out: list[int] = []
    for net in nets:
        for row, idx in b.pads_by_net.get(net, ()):
            fp = b.static.footprints[row]
            if not b.is_cap(fp) or row in out:
                continue
            other = [p.net for j, p in enumerate(fp.pads) if j != idx and p.net is not None]
            if any(b.is_ground(n) for n in other):
                out.append(row)
    return sorted(out, key=lambda r: (b.static.footprints[r].ref, r))


# --------------------------------------------------------------------------- ground domains


@dataclass(frozen=True, slots=True)
class _GroundInfo:
    nets: tuple[str, ...]
    roles: Mapping[str, str]

    def role_nets(self, role: str) -> list[str]:
        return sorted(n for n in self.nets if self.roles[n] == role)


def _domains(b: _Board) -> _GroundInfo:
    nets = b.ground_nets()
    return _GroundInfo(tuple(nets), {n: _ground_role(n) for n in nets})


def _ground_domain_entry(
    b: _Board,
    al: Callable[[Footprint], str],
    conv_rows: Sequence[int],
    conv_pins: Mapping[int, _Pins],
    info: _GroundInfo,
    entry_id: Callable[[str, str], str],
) -> dict[str, Any] | None:
    if len(info.nets) < 2:
        return None
    # one domain per role; plain "other" nets are one domain each (GND, GND_HOST, ...)
    groups: dict[str, list[str]] = {}
    for n in info.nets:
        r = info.roles[n]
        key = r if r in ("analog", "digital", "power") else f"other:{n}"
        groups.setdefault(key, []).append(n)
    if len(groups) < 2:
        return None
    domains: list[dict[str, Any]] = []
    dom_of: dict[str, str] = {}
    for key in sorted(groups, key=lambda k: (k.startswith("other"), k)):
        nets = sorted(groups[key])
        if key.startswith("other:"):
            name = re.sub(r"[^A-Za-z0-9_]", "_", _local(nets[0])) or "ground"
            role = "other"
        else:
            name, role = key, key
        d: dict[str, Any] = {"name": name, "nets": nets}
        if role != "other":
            d["role"] = role
        domains.append(d)
        for n in nets:
            dom_of[n] = name
    # tie parts: a non-capacitor part with pads on two domains
    ties: dict[int, tuple[str, set[str]]] = {}
    for row, fp in enumerate(b.static.footprints):
        prefix = ref_prefix(fp.ref)
        lib = fp.lib_id.lower().replace("-", "").replace("_", "")
        nettie = "nettie" in lib or prefix == "NT"
        jumper = "solderjumper" in lib or prefix in ("SJ", "JP")
        if (prefix in _NON_TIE_PREFIXES or b.is_cap(fp)) and not (nettie or jumper):
            continue
        if b.role(fp) in ("ic", "connector", "diode", "transistor", "test_point", "mechanical") and not (
            nettie or jumper
        ):
            continue
        netted = [p for p in fp.pads if p.net is not None]
        if len(netted) > 4:
            continue
        doms = {dom_of[p.net] for p in netted if p.net in dom_of}
        if len(doms) < 2:
            continue
        value = fp.field("Value") or ""
        low = value.lower()
        if nettie:
            kind = "net_tie"
        elif jumper:
            kind = "any"
        elif (
            prefix in ("FB", "L")
            or "ferrite" in low
            or "bead" in low
            or re.match(r"^(BLM|MPZ|BK)", value, _I)
        ):
            kind = "ferrite"
        else:
            ohm = _parse_ohms(value)
            if (ohm is not None and ohm <= MAX_ZERO_OHM) or low.strip() in ("0", "jumper"):
                kind = "zero_ohm"
            else:
                continue
        ties[row] = (kind, doms)
    # star point: a converter whose ground pins sit in two domains
    star_row: int | None = None
    for row in conv_rows:
        fp = b.static.footprints[row]
        touched = {
            dom_of[fp.pads[i].net or ""] for i in conv_pins[row].ground if (fp.pads[i].net or "") in dom_of
        }
        if len(touched) >= 2:
            star_row = row
            break
    e: dict[str, Any] = {"id": entry_id("GD", "board"), "domains": domains}
    ev = [f"{len(info.nets)} ground nets in {len(domains)} domains by net name"]
    if ties:
        kinds = {k for k, _ in ties.values()}
        e["bridge"] = {
            "parts": [
                al(b.static.footprints[r]) for r in sorted(ties, key=lambda r: b.static.footprints[r].ref)
            ],
            "kind": next(iter(kinds)) if len(kinds) == 1 else "any",
        }
        ev.append(f"{len(ties)} tie part(s) between domains")
    else:
        ev.append("no tie part found between the domains")
    if star_row is not None:
        fp = b.static.footprints[star_row]
        e["star_point"] = al(fp)
        a_set = set(info.role_nets("analog"))
        sense = [_pin(al, fp, fp.pads[i]) for i in conv_pins[star_row].ground if fp.pads[i].net in a_set]
        if sense:
            e["sense_pins"] = sorted(sense)
        ev.append(f"star point: {fp.ref} has ground pins in two domains")
    e["provenance"] = {"by": "auto", "source": SOURCE, "evidence": "; ".join(ev)}
    e["status"] = "proposed"
    return e
