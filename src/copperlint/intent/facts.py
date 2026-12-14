"""Deterministic board facts: net kinds, part roles, decap groups, crystals, connectors, differential pairs.

Pure function of the static board, the zones of the routing (a routing fact: it only sets ``has_zone`` and
through it ``plane_net``), the approved intent entries and the component knowledge. Nothing here reads a
file, the network or the placement. Anything that cannot be classified goes to ``unknowns``; nothing is
guessed. The output follows ``copperlint/facts@0`` plus ``height_nm`` (integer nanometres) on each
component. Lists are sorted (components by id, nets by name, candidates by component id).

Static facts depend on ``BoardStatic`` only. Routing facts (``has_zone``) depend on zones; without routing the
plane flag falls back to the pin count (``PLANE_MIN_PINS``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, Final, Protocol

from copperlint.core.model import BoardStatic, Footprint, Pad, PadKind, Routing, static_hash
from copperlint.core.units import Nm, mm_to_nm, nm_to_mm
from copperlint.intent.components import split_lib_id
from copperlint.intent.evidence import field_ci, mpn_of
from copperlint.intent.fact_overrides import FactOverrides

EXTRACTOR_VERSION: Final = "0.5.0"
PACKAGE_TABLE_VERSION: Final = "copperlint/package_classes@1"

DECAP_REACH_MM: Final = 6.0
"""Largest pad-centre distance at which a capacitor can serve a supply pin of its net. Corpus: the
farthest of 120 decoupling caps sitting at their pin on public boards is 5.76 mm; pooling caps against
farther pins gave a median violation of 7.3 mm and mostly false positives. It depends on the placement,
so the facts document (static board only) cannot apply it: the decoupling rule reads this constant when
it pools caps against pins."""

PLANE_MIN_PINS: Final = 8
"""Heuristic: a ground / power net with at least this many pins counts as a plane without a zone."""
DECAP_MAX_F: Final = Decimal("1E-6")
"""Heuristic: capacitors up to and including 1 uF are decoupling, larger ones bulk."""
BULK_MIN_PACKAGES: Final = frozenset({"chip_1206plus", "electrolytic"})

_I = re.IGNORECASE
# ``+`` joins ground names of paired channels (``GND_1+2``).
_GROUND_RE: Final = re.compile(
    r"^(A|D|P|S|C|E|SIG|PWR)?GND[\w+]*$|^VSS[\w+]*$|^0V$|^(EARTH|CHASSIS|PE)$|GND$", _I
)
_POWER_RE: Final = re.compile(
    r"^\+|^-?\d+V\d*"
    r"|^[ADP]?V(CC|DD|EE|BAT|BUS|IN(?!T)|SYS|IO|REF|USB)\w*"  # AVDD1, DVDD, VBUS_x; not VINT
    r"|VBUS$|_V(DD|CC)\w*$"  # EXT_VBUS, /xVBUS, LAN_VDDCR
    # 3V3_A, 2V5_REF (a reference rail is power: the schema has no reference kind)
    r"|V\d+$|^\w*_\d+V\d*(_REF)?$",
    _I,
)
# A control / data stem makes a name a signal even with a voltage suffix
# (SCL_1V8, LED_DATA_5V, VIO_EN, /12V_ON).
# Bare bus names (I2C, SPI, UART) and LED are not stems: ``I2C_3V3`` / ``LED_5V`` are usually supplies.
_SIGNAL_TOKENS: Final = frozenset(
    "SCL SDA SCK SCLK MOSI MISO CS SS TX RX DATA CLK CLOCK EN ENABLE DET DETECT CTRL CTL ON OFF INTR IRQ "
    "SHDN RST RESET PG PGOOD SEL STAT STATUS FLT FAULT ALERT SYNC DIR OE".split()
)
_SIGNAL_GLUED_RE: Final = re.compile(r"[A-Z0-9](CTRL|DETECT|DET)$|^EN\d", _I)  # VBUSCTRL, VBUSDET, EN1V8
_AUTO_NET_RE: Final = re.compile(r"^Net-\(", _I)
_VOLT_A_RE: Final = re.compile(r"(?<![\d.])(\d+)V(\d+)", _I)
_VOLT_B_RE: Final = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)V(?![A-Za-z0-9])", _I)

_PIN_FALLBACK_RE: Final = re.compile(r"^(A|D)?V(DD|CC)\w*|^VBAT|^VIN\w*|^VREF\w*|^VDDIO\w*|^V\+$", _I)
_CLOCK_PIN_RE: Final = re.compile(r"OSC|XT|XTAL|XIN|XOUT|XI$|XO$|CLKIN|CLKOUT", _I)
_EDGE_RE: Final = re.compile(r"Horizontal|RightAngle|_Edge|USB_C|USB_Micro|RJ45|BarrelJack|SMA_.*Edge", _I)
_VALUE_RE: Final = re.compile(r"^(\d+(?:[.,]\d+)?)\s*([pnuµμm]?)(\d*)\s*(F?)", _I)
_SHORT_VALUE_RE: Final = re.compile(r"^([pnuµμ])(\d+)(?:F|$)", _I)
_UNIT_EXP: Final = {"": 0, "p": -12, "n": -9, "u": -6, "µ": -6, "μ": -6, "m": -3}

_POLARISED_RE: Final = re.compile(r"CP_|Tantalum|Elec|Polymer", _I)
_CRYSTAL_NAME_RE: Final = re.compile(r"Crystal|XTAL|Resonator", _I)
_CONNECTOR_NAME_RE: Final = re.compile(r"USB|RJ45|BarrelJack|PinHeader|PinSocket|JST|Molex|TerminalBlock", _I)
_SHUNT_NAME_RE: Final = re.compile(r"Shunt|Kelvin|^WSK", _I)
_MECH_NAME_RE: Final = re.compile(r"^(MountingHole|Fiducial)", _I)
_KNOWN_PREFIXES: Final = frozenset(
    "F SW S K RLY BT B BZ LS MK H MH FID JP SJ RV VR TH RT NT MOD POT XF AE M FUSE A PS SP SG TR FL OK OC "
    "SH BAT ANT RF PZ".split()
)


class ComponentLike(Protocol):
    """Component knowledge for one footprint (``copperlint.io.component_loader.ComponentInfo`` fits)."""

    @property
    def package_class(self) -> str: ...
    @property
    def height_nm(self) -> int | None: ...


# --------------------------------------------------------------------------- small parsers


def strip_path(name: str) -> str:
    """Net name without its sheet path: ``/sheet/GND`` -> ``GND``."""
    return name.rsplit("/", 1)[-1]


def ref_prefix(ref: str) -> str:
    m = re.match(r"[A-Za-z]+", ref)
    return m.group(0).upper() if m else ""


def parse_capacitance(value: str | None) -> Decimal | None:
    """Farads from a value field (``100n``, ``0.1uF``, ``4u7``, ``1µF``, ``2,2u``), or None.

    A bare number without a unit prefix or ``F`` is not a capacitance. Exact ``Decimal`` arithmetic.
    """
    if not value or not value.split():
        return None
    token = value.split()[0]
    short = _SHORT_VALUE_RE.match(token)
    if short is not None:  # "u1" = 0.1 uF, "n47" = 0.47 nF
        return Decimal(f"0.{short.group(2)}").scaleb(_UNIT_EXP[short.group(1).lower()])
    m = _VALUE_RE.match(token)
    if m is None:
        return None
    whole, unit, frac, f = m.group(1), m.group(2).lower(), m.group(3), m.group(4)
    if not unit and not f:
        return None
    whole = whole.replace(",", ".")
    if frac:
        if "." in whole or not unit:
            return None
        whole = f"{whole}.{frac}"
    try:
        return Decimal(whole).scaleb(_UNIT_EXP[unit])
    except InvalidOperation:
        return None


def parse_voltage(name: str) -> float | None:
    """Voltage from a net name (``+3V3`` -> 3.3, ``-12V`` -> -12, ``5V`` -> 5); None if none or ambiguous."""
    base = strip_path(name)
    vals: list[Decimal] = []
    rest = base
    for m in _VOLT_A_RE.finditer(base):
        vals.append(Decimal(f"{m.group(1)}.{m.group(2)}"))
        rest = rest[: m.start()] + " " * (m.end() - m.start()) + rest[m.end() :]
    for m in _VOLT_B_RE.finditer(rest):
        vals.append(Decimal(m.group(1)))
    if len(vals) != 1:
        return None
    neg = base.startswith("-")
    return float(-vals[0] if neg else vals[0])


# --------------------------------------------------------------------------- nets


def _netted(fp: Footprint) -> list[Pad]:
    return [p for p in fp.pads if p.net is not None]


def _approved_net_kinds(intent_doc: Mapping[str, Any] | None) -> dict[str, tuple[str, str]]:
    """Net name -> (kind, entry id) from approved ``net_classes`` entries with kind power or ground."""
    out: dict[str, tuple[str, str]] = {}
    if not intent_doc:
        return out
    entries: Sequence[Any] = intent_doc.get("net_classes") or []
    for entry in entries:
        if not isinstance(entry, Mapping) or entry.get("status") != "approved":  # pyright: ignore[reportUnknownMemberType]
            continue
        kind = entry.get("kind")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if kind not in ("power", "ground"):
            continue
        for n in entry.get("nets") or []:  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            out.setdefault(str(n), (str(kind), str(entry.get("id", ""))))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return out


def _is_signal_name(base: str) -> bool:
    if _SIGNAL_GLUED_RE.search(base):
        return True
    return any(tok.upper() in _SIGNAL_TOKENS for tok in re.split(r"[_\-\s+]+", base) if tok)


def _has_cap_to_ground(net: str, pads: Sequence[tuple[Footprint, Pad]]) -> bool:
    for fp, _ in pads:
        lib, _name = split_lib_id(fp.lib_id)
        if not (lib.lower().startswith("capacitor") or ref_prefix(fp.ref) == "C"):
            continue
        others = {p.net for p in _netted(fp)} - {net}
        if len(_netted(fp)) == 2 and any(o is not None and _GROUND_RE.search(strip_path(o)) for o in others):
            return True
    return False


def classify_net(name: str, pads: Sequence[tuple[Footprint, Pad]]) -> tuple[str, str]:
    """``(kind, evidence)`` of a net from its name and its ``(footprint, pad)`` list. First rule wins."""
    if pads and (
        (len(pads) == 1 and name.lower().startswith("unconnected-"))
        or all(p.pintype == "no_connect" for _, p in pads)
    ):
        return "no_connect", "name" if len(pads) == 1 and name.lower().startswith(
            "unconnected-"
        ) else "pintype"
    base = strip_path(name)
    if _GROUND_RE.search(base):
        return "ground", "name"
    if _is_signal_name(base):
        return "signal", "name"
    outs = sorted((f.ref, p.number) for f, p in pads if p.pintype == "power_out")
    if outs:
        if not _AUTO_NET_RE.match(base):
            return "power", f"power_out pin {outs[0][0]}.{outs[0][1]}"
        # An auto-named net (switch node, feedback divider, shield) needs more than a power_out pin: a
        # capacitor to a ground-named net (regulator output / VCAP / VREG rails have one) and no output or
        # bidirectional pad on the net.
        if _has_cap_to_ground(name, pads) and not any(
            p.pintype in ("output", "bidirectional") for _, p in pads
        ):
            return "power", f"power_out pin {outs[0][0]}.{outs[0][1]}; cap to ground"
    if _POWER_RE.search(base):
        return "power", "name"
    ins = [p for _, p in pads if p.pintype == "power_in"]
    if len(ins) >= 2 and not any(p.pintype in ("output", "bidirectional") for _, p in pads):
        return "power", "power_in pins"
    return "signal", "default"


# --------------------------------------------------------------------------- roles


def classify_role(fp: Footprint) -> str | None:
    """Part role from footprint library id, ref prefix and pads; None when nothing matches (unknown)."""
    return role_with_evidence(fp)[0]


def role_with_evidence(fp: Footprint) -> tuple[str | None, str]:
    """``classify_role`` and the reason: what about the footprint decided it."""
    lib, name = split_lib_id(fp.lib_id)
    prefix = ref_prefix(fp.ref)
    netted = _netted(fp)
    types = {p.pintype for p in fp.pads}
    ref = f"reference prefix {prefix}" if prefix else "no reference prefix"
    where = f"library {lib}" if lib else "footprint name"
    lib_l = lib.lower()
    if (
        "board_only" in fp.attributes
        or lib_l in ("mountinghole", "fiducial")
        or _MECH_NAME_RE.search(name)
        or all(p.kind is PadKind.NPTH or not p.number for p in fp.pads)
    ):
        return "mechanical", f"mechanical footprint ({where}, {ref})"
    if lib_l == "testpoint" or prefix == "TP" or re.search(r"TestPoint", name, _I):
        return "test_point", f"test point ({where}, {ref})"
    specific_lib = (
        re.match(r"(Capacitor|Resistor|Inductor|Diode|LED|Connector|Package_)", lib, _I) is not None
    )
    if (
        lib_l == "crystal"
        or _CRYSTAL_NAME_RE.search(name)
        or (prefix in ("Y", "X", "XTAL") and not specific_lib)
    ) and 2 <= len(fp.pads) <= 4:
        if "power_in" in types:
            return "ic", "crystal footprint with a power input pin"
        return "crystal", f"crystal footprint ({where}, {ref})"
    passive_lib = re.match(r"(Capacitor|Resistor)_", lib, _I) is not None
    if prefix in ("POT", "F", "XF", "FUSE") or re.match(r"Pot(entiometer)?_", name, _I):
        # potentiometers and fuses: two or three terminals, no placement role of their own
        return "passive", f"potentiometer or fuse ({where}, {ref})"
    if prefix == "R" and _SHUNT_NAME_RE.search(name):
        return "passive", f"shunt footprint {name}"  # four-pad Kelvin shunt
    if (
        lib_l.startswith("connector")
        or _CONNECTOR_NAME_RE.search(name)
        or prefix in ("J", "P")
        or (prefix == "CN" and not passive_lib)
    ):
        return "connector", f"connector ({where}, {ref})"
    if passive_lib or prefix in ("C", "R", "RN", "CN"):
        if len(netted) <= 2 or (prefix in ("RN", "CN") and 4 <= len(fp.pads) <= 8):
            return "passive", f"{where}, {ref}, {len(netted)} connected pads"
    if lib_l.startswith("inductor_") or prefix in ("L", "FB"):
        return "inductor", f"{where}, {ref}"
    if re.match(r"(Diode|LED)_", lib, _I) or prefix in ("D", "LED", "ZD", "TVS"):
        return "diode", f"{where}, {ref}"
    if prefix == "T" and not re.search(r"(^|[^A-Za-z])(SOT|TO)-?\d", name, _I):
        # the schema has no transformer role
        return "inductor", f"transformer or balun ({where}, {ref})"
    if prefix in ("Q", "T") and (
        lib_l.startswith("package_to_sot") or re.search(r"(^|[^A-Za-z])(SOT|TO)-?\d", name, _I)
    ):
        return "transistor", f"transistor package ({where}, {ref})"
    if prefix in ("U", "IC"):
        return "ic", ref
    if "power_in" in types and len(netted) >= 3:
        return "ic", f"power input pin and {len(netted)} connected pads"
    if prefix in _KNOWN_PREFIXES:
        return "other", ref
    return None, f"not classified ({where}, {ref})"


def _is_capacitor(fp: Footprint, role: str) -> bool:
    lib, _ = split_lib_id(fp.lib_id)
    return (
        role == "passive"
        and (lib.lower().startswith("capacitor") or ref_prefix(fp.ref) == "C")
        and len(_netted(fp)) == 2
    )


def _is_resistor(fp: Footprint, role: str) -> bool:
    lib, _ = split_lib_id(fp.lib_id)
    return (
        role == "passive"
        and (lib.lower().startswith("resistor") or ref_prefix(fp.ref) == "R")
        and len(_netted(fp)) == 2
    )


def _height(fp: Footprint, info: ComponentLike | None) -> tuple[Nm | None, str]:
    raw = fp.field("Height")
    if raw:
        try:
            nm = mm_to_nm(raw.strip().lower().removesuffix("mm").strip())
        except (ValueError, InvalidOperation, TypeError):
            nm = 0
        if nm > 0:
            return nm, "field"
    model = info.height_nm if info is not None else fp.height
    if model is None:
        model = fp.height
    return (model, "model") if model else (None, "none")


# --------------------------------------------------------------------------- extraction


def extract_facts(
    static: BoardStatic,
    routing: Routing | None,
    intent_doc: Mapping[str, Any] | None,
    components: Mapping[str, ComponentLike],
) -> dict[str, Any]:
    """Facts document (``copperlint/facts@0`` plus ``height_nm``) for a board. Deterministic.

    ``components`` maps footprint key to component knowledge (package class, STEP height); missing keys fall
    back to the footprint's own ``package_class`` and ``height``. Approved intent ``net_classes`` entries of
    kind ``power`` / ``ground`` override the net-kind heuristics, and approved ``fact_overrides`` have the
    last word on the value they name.
    """
    unknowns: list[dict[str, Any]] = []

    def cref(fp: Footprint) -> dict[str, str]:
        return {"id": fp.key, "ref": fp.ref}

    zones = frozenset(z.net for z in routing.zones if z.net) if routing is not None else frozenset[str]()
    overrides = _approved_net_kinds(intent_doc)
    said = FactOverrides(static, intent_doc)

    # nets
    by_net: dict[str, list[tuple[Footprint, Pad]]] = {n.name: [] for n in static.nets}
    for fp in static.footprints:
        for p in fp.pads:
            if p.net is not None:
                by_net[p.net].append((fp, p))
    kinds: dict[str, str] = {}
    nets_out: list[dict[str, Any]] = []
    for name in sorted(by_net):
        pads = by_net[name]
        kind, evidence = classify_net(name, pads)
        # A ground-named net stays ground whatever net class lists it (a "Power" class often does).
        if name in overrides and not (kind == "ground" and evidence == "name"):
            kind, evidence = overrides[name][0], f"intent {overrides[name][1]}"
        if (fix := said.net(name, "net_kind")) is not None:
            kind, evidence = fix.value, fix.evidence
        kinds[name] = kind
        has_zone = name in zones
        plane = kind in ("ground", "power") and (has_zone or len(pads) >= PLANE_MIN_PINS)
        plane_fix = said.net(name, "plane_net")
        if plane_fix is not None:
            plane = plane_fix.value
        nrow: dict[str, Any] = {
            "name": name,
            "kind": kind,
            "plane_net": plane,
            "pin_count": len(pads),
            "has_zone": has_zone,
        }
        if kind == "power":
            v = parse_voltage(name)
            if v is not None:
                nrow["voltage_v"] = v
        if plane_fix is not None:
            evidence += f"; {plane_fix.evidence}"
        elif plane:
            evidence += "; zone" if has_zone else f"; pins>={PLANE_MIN_PINS}"
        nrow["evidence"] = evidence
        nets_out.append(nrow)

    # components
    roles: dict[str, str] = {}
    comps_out: list[dict[str, Any]] = []
    for fp in static.footprints:  # sorted by key
        info = components.get(fp.key)
        role, role_why = role_with_evidence(fp)
        role_fix = said.part(fp.key, "role")
        if role_fix is not None:
            role, role_why = role_fix.value, role_fix.evidence
        elif role == "crystal" and any(kinds[p.net] == "power" for p in _netted(fp) if p.net is not None):
            # a crystal has two signal terminals; a supply pad makes it an active oscillator. The facts
            # schema has no oscillator role, so it is an ic and the reason goes to the unknowns.
            role, role_why = "ic", "crystal footprint with a pad on a power net"
            unknowns.append(
                {
                    "kind": "other",
                    "component": cref(fp),
                    "detail": "oscillator: crystal footprint with a pad on a power net, role ic",
                }
            )
        if role is None:
            role = "unknown"
            unknowns.append({"kind": "other", "component": cref(fp), "detail": "role not classified"})
        roles[fp.key] = role
        pkg = info.package_class if info is not None else fp.package_class
        if (fix := said.part(fp.key, "package_class")) is not None:
            pkg = fix.value
        h_nm, h_src = _height(fp, info)
        if (fix := said.part(fp.key, "height_mm")) is not None:
            h_nm, h_src = mm_to_nm(str(fix.value)), "override"
        if role != "mechanical":
            if pkg == "unknown":
                unknowns.append(
                    {
                        "kind": "package_class",
                        "component": cref(fp),
                        "detail": f"{fp.lib_id} not in package table",
                    }
                )
            if h_nm is None:
                unknowns.append(
                    {"kind": "height", "component": cref(fp), "detail": "no Height field, no model height"}
                )
        crow: dict[str, Any] = {
            "id": fp.key,
            "ref": fp.ref,
            "fp_uuid": fp.fp_uuid,
            "lib_id": fp.lib_id,
        }
        value = fp.field("Value")
        if value:
            crow["value"] = value
        mpn = mpn_of(fp)
        if mpn:
            crow["mpn"] = mpn
        sheet = (field_ci(fp, "Datasheet") or "").strip()
        if sheet and sheet != "~":
            crow["datasheet"] = sheet
        crow.update(
            package_class=pkg,
            height_mm=None if h_nm is None else nm_to_mm(h_nm),
            height_nm=h_nm,
            height_source=h_src,
            role=role,
            role_evidence=role_why,
        )
        comps_out.append(crow)

    fp_by_key = {fp.key: fp for fp in static.footprints}
    pkg_of = {r["id"]: r["package_class"] for r in comps_out}
    fallback_noted: set[str] = set()
    no_pin_info = {
        f.key
        for f in static.footprints
        if roles[f.key] == "ic" and all(p.pintype is None and p.pinfunction is None for p in f.pads)
    }

    def pin_ref(fp: Footprint, p: Pad) -> dict[str, Any]:
        return {
            "id": fp.key,
            "ref": fp.ref,
            "pad": p.number,
            "pinfunction": p.pinfunction,
            "pintype": p.pintype,
        }

    # decap candidates
    decaps: list[dict[str, Any]] = []
    caps: dict[str, tuple[Footprint, str, str]] = {}  # key -> (fp, net a, net b) for any 2-net capacitor
    for fp in static.footprints:
        if not _is_capacitor(fp, roles[fp.key]):
            continue
        a, b = (p.net for p in _netted(fp))
        if a is not None and b is not None:
            caps[fp.key] = (fp, a, b)
    for key in sorted(caps):
        fp, a, b = caps[key]
        pair = {kinds[a], kinds[b]}
        if pair != {"ground", "power"} or a == b:
            continue
        gnd, sup = (a, b) if kinds[a] == "ground" else (b, a)
        pins: list[dict[str, Any]] = []
        for holder, p in by_net[sup]:
            if roles[holder.key] != "ic":
                continue
            legacy = holder.key in no_pin_info
            if p.pintype == "power_in":
                pins.append(pin_ref(holder, p))
                continue
            if p.pintype is not None:
                continue
            if legacy:
                detail = "no pin metadata: every pad on a supply net counts as a power pin"
            elif p.pinfunction and _PIN_FALLBACK_RE.search(p.pinfunction):
                detail = "power pins from pin function names"
            else:
                continue
            pins.append(pin_ref(holder, p))
            if holder.key not in fallback_noted:
                fallback_noted.add(holder.key)
                unknowns.append({"kind": "pin_type", "component": cref(holder), "detail": detail})
        pins.sort(key=lambda r: (r["id"], r["pad"]))
        value = fp.field("Value") or ""
        farads = parse_capacitance(value)
        lib, name = split_lib_id(fp.lib_id)
        klass_fix = said.part(fp.key, "decap_class")
        if klass_fix is not None:
            klass = klass_fix.value
        elif farads is None:
            klass = "other"
            unknowns.append({"kind": "other", "component": cref(fp), "detail": "value unparsed"})
        elif not pins:
            klass = "other"
        elif (
            _POLARISED_RE.search(lib)
            or _POLARISED_RE.search(name)
            or farads > DECAP_MAX_F
            or pkg_of[fp.key] in BULK_MIN_PACKAGES
        ):
            klass = "bulk"
        else:
            klass = "decap"
        drow: dict[str, Any] = {"component": cref(fp), "class": klass, "nets": [sup, gnd]}
        if farads is not None:
            drow["value_f"] = float(farads)
        drow["pins"] = pins
        drow["evidence"] = f"{value} between {sup} and {gnd}; {pkg_of[fp.key]}"
        if klass_fix is not None:
            drow["evidence"] = f"{klass_fix.evidence}; {drow['evidence']}"
        decaps.append(drow)

    # crystals
    crystals: list[dict[str, Any]] = []
    pin_count = {r["name"]: r["pin_count"] for r in nets_out}
    for fp in static.footprints:
        if roles[fp.key] != "crystal":
            continue
        xnets: list[str] = sorted(
            {
                p.net
                for p in _netted(fp)
                if p.net is not None and kinds[p.net] != "ground" and pin_count[p.net] >= 2
            }
        )
        if not 1 <= len(xnets) <= 2:
            unknowns.append(
                {"kind": "other", "component": cref(fp), "detail": f"crystal with {len(xnets)} usable nets"}
            )
            continue
        xset = set(xnets)
        clock: dict[tuple[str, str], dict[str, Any]] = {}
        via: list[str] = []
        for n in xnets:
            for holder, p in by_net[n]:
                if roles[holder.key] == "ic":
                    clock[(holder.key, p.number)] = pin_ref(holder, p)
                elif _is_resistor(holder, roles[holder.key]):
                    other = next((q.net for q in _netted(holder) if q is not p), None)
                    if other is None or other in xset or kinds[other] == "ground":
                        continue
                    for ic, q in by_net[other]:
                        if roles[ic.key] == "ic" and q.pinfunction and _CLOCK_PIN_RE.search(q.pinfunction):
                            clock[(ic.key, q.number)] = pin_ref(ic, q)
                            via.append(f"{ic.ref}.{q.number} via {holder.ref}")
        load = sorted(
            (
                fp_by_key[k]
                for k, (_, a, b) in caps.items()
                if (a in xset and kinds[b] == "ground") or (b in xset and kinds[a] == "ground")
            ),
            key=lambda f: f.key,
        )
        pins_out = [clock[k] for k in sorted(clock)]
        evidence = f"nets {', '.join(xnets)}"
        if via:
            evidence += "; " + "; ".join(sorted(set(via)))
        crystals.append(
            {
                "component": cref(fp),
                "load_caps": [cref(c) for c in load],
                "clock_pins": pins_out,
                "evidence": evidence,
            }
        )

    # connectors
    connectors: list[dict[str, Any]] = []
    for fp in static.footprints:
        if roles[fp.key] != "connector":
            continue
        _, name = split_lib_id(fp.lib_id)
        edge = _EDGE_RE.search(name)
        connectors.append(
            {
                "component": cref(fp),
                "pin_count": len(_netted(fp)),
                "edge_candidate": edge is not None,
                "evidence": f"footprint name matches {edge.group(0)}" if edge else "role connector",
            }
        )

    # differential pair candidates
    names = sorted(n for n, k in kinds.items() if k == "signal")
    lower = {n.lower(): n for n in names}
    used: set[str] = set()
    pairs: list[dict[str, str]] = []
    for sp, sn in (("+", "-"), ("_p", "_n"), ("dp", "dm"), ("p", "n")):
        for n in names:
            low = n.lower()
            if n in used or not low.endswith(sp) or len(low) == len(sp):
                continue
            mate = lower.get(low[: -len(sp)] + sn)
            if mate is not None and mate not in used:
                used.update((n, mate))
                pairs.append({"p": n, "n": mate, "evidence": f"name suffix {sp}/{sn}".upper()})
    pairs.sort(key=lambda r: r["p"])

    def uk_key(u: Mapping[str, Any]) -> tuple[str, str, str]:
        return (u["kind"], u.get("component", {}).get("id", ""), u["detail"])

    return {
        "schema": "copperlint/facts@0",
        "static_hash": static_hash(static),
        "extractor": {"version": EXTRACTOR_VERSION, "package_table": PACKAGE_TABLE_VERSION},
        "nets": nets_out,
        "components": comps_out,
        "decap_candidates": decaps,
        "crystals": crystals,
        "connectors": connectors,
        "diff_pair_candidates": pairs,
        "unknowns": sorted(unknowns, key=uk_key),
    }


def summarize(facts: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """Counts per net kind, part role and decap class (for reports and tests)."""

    def count(items: Iterable[str]) -> dict[str, int]:
        out: dict[str, int] = {}
        for i in items:
            out[i] = out.get(i, 0) + 1
        return dict(sorted(out.items()))

    return {
        "net_kind": count(n["kind"] for n in facts["nets"]),
        "plane_nets": count("plane" for n in facts["nets"] if n["plane_net"]),
        "role": count(c["role"] for c in facts["components"]),
        "decap_class": count(d["class"] for d in facts["decap_candidates"]),
        "other": {
            "crystals": len(facts["crystals"]),
            "connectors": len(facts["connectors"]),
            "diff_pairs": len(facts["diff_pair_candidates"]),
            "unknowns": len(facts["unknowns"]),
        },
    }
