# ruff: noqa: E501
"""Proposer for the analog front end sections: ``filters``, ``symmetric_pairs``, ``guards``, ``sensor_chains``.

Runs after the converter proposer (``tools.mixed_proposer``) and reads the same board indexes. Every entry is
``status: proposed``, ``provenance.by: auto`` with an evidence string. Nothing electrical is invented: an entry
names parts, pins and nets the board shows; distances, length limits, clearances, gap and drive values are left
out so the rules use their own defaults or report the missing input.

* ``filters`` kind ``adc_input_rc``: the series resistor and the capacitors on a converter analog input pin
  (one entry per input pin). Kind ``psu_filter``: a ferrite bead, inductor or small resistor between two supply
  nets whose clean side feeds an analog supply pin of a converter and carries a capacitor. Kind ``sense_rc``:
  the filter parts at the sense pins of a shunt amplifier.
* ``symmetric_pairs``: the two nets of a differential converter input (P / N pins of one channel, both on signal
  nets), and the matched parts of the two legs (same kind, same value string).
* ``guards``: only when a net is named like a guard; the guarded net is read from the op-amp the guard net is
  driven by (its non-inverting input), else nothing is proposed.
* ``sensor_chains``: a current shunt (a resistor whose value field reads at most 0.1 ohm) whose two sides reach
  the sense inputs of one amplifier part.

Pure: no files, no network. Deterministic: entries sorted by part reference and pin number.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final

from copperlint.core.model import Footprint, Pad, Placement
from copperlint.intent.facts import ref_prefix

if TYPE_CHECKING:
    from copperlint.tools.mixed_proposer import _Board, _Pins

_I = re.IGNORECASE
SOURCE_SUFFIX: Final = "afe"
MAX_SHUNT_OHM: Final = Decimal("0.1")
"""A resistor whose value field reads at most this many ohm is read as a current shunt (classification only)."""
MAX_SUPPLY_FILTER_OHM: Final = Decimal("100")
"""A resistor up to this value between two supply nets counts as a supply filter element (classification only)."""

_SIGNAL_OUT_FN: Final = re.compile(r"(OUT|BIAS|VMID|VCM|REF|DAC)", _I)
_INPUT_FN: Final = re.compile(
    r"^(AIN|VIN|IN\d|INP|INN|IN[LR]|MIC|LINE|RIN|LIN|CH\d|AI\d|AINCOM|SIG|SENSE|ADC|[LR]_?IN|IN_?[LR]|DIFF|AIN?[+\-PN])",
    _I,
)
_ANALOG_SUPPLY_FN: Final = re.compile(
    r"^(A(VDD|VCC|DVDD)\w*|VDDA\w*|VCCA\w*|V_?AN\w*|AVD\w*|AVS\w*|VA\d?|HPVDD|REFVDD|VDD_?A\w*|AVDD\w*)$", _I
)
_ANALOG_SUPPLY_NET: Final = re.compile(
    r"(^|[^A-Z])(AVDD|AVCC|VDDA|VCCA|AVEE|\+?\d+V\d*A|VA\+?|ANALOG|AN_?\d*V|\+?\d+(\.\d+)?V_?A(N)?)($|[^A-Z])",
    _I,
)
_GUARD_NET: Final = re.compile(r"(^|[^A-Z])(GUARD|GRD_?RING|DRV_?GUARD|GUARD_?RING|GRD\d)($|[^A-Z])", _I)
_SENSE_IN_FN: Final = re.compile(
    r"^(V?IN[+\-]|IS[+\-]|RS[+\-]|SENSE[+\-PN]|CS[+\-]|ISENSE[+\-]|IP|IM|SR[PN]|INP|INN|VIN[+\-]|SNS[+\-PN]|SENSE\d?[+\-]|"
    r"IN_?[+\-PM]|VS[+\-]|SHUNT[+\-PN]|CSP|CSN|ISNS[+\-PN])$",
    _I,
)
_SENSE_AMP_PART: Final = re.compile(
    r"(^|[^A-Z0-9])(INA[123]\d\d|AD8(2|4)\d\d|LT610\d|LTC610\d|LMP8\d{3}|MAX4[01]\d\d|MAX9\d{3}|ZXCT\d+|NCS\d{3}|TSC\d{3})",
    _I,
)
"""Current-sense amplifier families; used only where the symbol gives no pin names."""
_NET_TIE: Final = re.compile(r"net.?tie", _I)
_MUX_SRC: Final = re.compile(r"^(S|NO|NC)\d*([AB])?$", _I)
_MUX_COM: Final = re.compile(r"^(D|COM)\d?([AB])?$", _I)
_FERRITE_VALUE: Final = re.compile(
    r"(ferrit|bead|^BLM|^MPZ|^BK\d|^MMZ|^FBMH|^FERRET|\d+R\b.*@|\d+\s?ohm.*@|100\s?MHz)", _I
)
_FB_PREFIXES: Final = frozenset({"FB", "L", "FL", "BD"})


def _fn(pad_function: str | None) -> str:
    from copperlint.tools.mixed_proposer import _clean_fn

    return _clean_fn(pad_function)


class _Afe:
    """The AFE proposer's view: the board indexes plus part helpers."""

    def __init__(
        self,
        b: _Board,
        al: Callable[[Footprint], str],
        conv_rows: Sequence[int],
        conv_pins: Mapping[int, _Pins],
        entry_id: Callable[[str, str], str],
        source: str,
        placement: Placement | None,
    ) -> None:
        self.placement = placement
        self.b = b
        self.al = al
        self.conv_rows = list(conv_rows)
        self.conv_pins = conv_pins
        self.entry_id = entry_id
        self.source = source
        self.fps = b.static.footprints

    # ---- small part helpers
    def two_term(self, row: int) -> tuple[str, str] | None:
        fp = self.fps[row]
        pads = [p for p in fp.pads if p.number and p.net is not None]
        if len(fp.pads) != 2 or len(pads) != 2 or pads[0].net == pads[1].net:
            return None
        return str(pads[0].net), str(pads[1].net)

    def other_net(self, row: int, net: str) -> str | None:
        t = self.two_term(row)
        if t is None or net not in t:
            return None
        return t[1] if t[0] == net else t[0]

    def value(self, row: int) -> str:
        return (self.fps[row].field("Value") or "").strip()

    def is_resistor(self, row: int) -> bool:
        fp = self.fps[row]
        return ref_prefix(fp.ref) == "R" and self.two_term(row) is not None

    def is_cap(self, row: int) -> bool:
        fp = self.fps[row]
        cap = self.b.is_cap(fp) or (
            ref_prefix(fp.ref).startswith("C")
            and re.search(r"(^|[:_])(C|CP|CAP\w*)_|Capacitor", fp.lib_id) is not None
        )
        return cap and self.two_term(row) is not None

    def ohms(self, row: int) -> Decimal | None:
        from copperlint.tools.mixed_proposer import _parse_ohms

        return _parse_ohms(self.value(row))

    def is_supply(self, net: str | None) -> bool:
        return net is not None and self.b.kinds.get(net) == "power"

    def is_signal(self, net: str | None) -> bool:
        """A net a signal can travel on: not ground, not a supply, not unconnected."""
        return net is not None and not self.b.is_ground(net) and self.b.kinds.get(net) == "signal"

    def parts_on(self, net: str, skip: set[int] | None = None) -> list[int]:
        return sorted({r for r, _ in self.b.pads_by_net.get(net, ()) if not skip or r not in skip})

    def series_resistors(self, net: str) -> list[tuple[int, str]]:
        """Resistors with one pad on ``net`` and the other on a signal net: (row, far net)."""
        out: list[tuple[int, str]] = []
        for r in self.parts_on(net):
            if not self.is_resistor(r):
                continue
            o = self.other_net(r, net)
            if o is not None and self.is_signal(o):
                out.append((r, o))
        return sorted(out, key=lambda t: (self.fps[t[0]].ref, t[0]))

    def shunt_caps(self, net: str) -> list[tuple[int, str]]:
        """Capacitors with one pad on ``net`` and the other on any other net: (row, far net)."""
        out: list[tuple[int, str]] = []
        for r in self.parts_on(net):
            if not self.is_cap(r):
                continue
            o = self.other_net(r, net)
            if o is not None:
                out.append((r, o))
        return sorted(out, key=lambda t: (self.fps[t[0]].ref, t[0]))

    def desc(self, row: int) -> str:
        fp = self.fps[row]
        v = self.value(row)
        return f"{fp.ref} {v}".strip()

    def prov(self, evidence: str) -> dict[str, str]:
        return {"by": "auto", "source": self.source, "evidence": evidence}

    def pin(self, row: int, idx: int) -> str:
        return f"{self.al(self.fps[row])}.{self.fps[row].pads[idx].number}"


# --------------------------------------------------------------------------- filters


def _input_pins(a: _Afe, row: int) -> list[int]:
    """Analog input pads of a converter: analog role, not an output / bias / reference pin by name."""
    fp = a.fps[row]
    kind_dac = False
    out: list[int] = []
    for idx in sorted(a.conv_pins[row].analog, key=lambda i: _num(fp, i)):
        f = _fn(fp.pads[idx].pinfunction)
        if f and _SIGNAL_OUT_FN.search(f) and not re.match(r"^(AIN|VIN|IN)", f, _I):
            continue
        if f and not _INPUT_FN.match(f):
            continue
        net = fp.pads[idx].net
        if not a.is_signal(net):
            continue
        out.append(idx)
    return out if not kind_dac else []


def _num(fp: Footprint, idx: int) -> tuple[int, str]:
    n = fp.pads[idx].number
    return (int(n), n) if n.isdigit() else (10**9, n)


def _is_dac(a: _Afe, row: int, kinds: Mapping[int, str]) -> bool:
    return kinds.get(row) == "dac"


def input_filters(a: _Afe, kinds: Mapping[int, str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in a.conv_rows:
        if _is_dac(a, row, kinds):
            continue
        fp = a.fps[row]
        for idx in _input_pins(a, row):
            net = str(fp.pads[idx].net)
            rs = [(r, o) for r, o in a.series_resistors(net) if (a.ohms(r) or Decimal(1)) > 0]
            cs = a.shunt_caps(net)
            # a low-pass: a series resistor with a capacitor on the pin. An AC coupling (series capacitor, bias
            # resistor to ground) is not proposed: it is no fly-wheel filter, the rule's source says nothing on it
            if not (rs and cs):
                continue
            parts_ev = (
                "series "
                + ", ".join(f"{a.desc(r)} to {o}" for r, o in rs)
                + "; capacitor "
                + ", ".join(f"{a.desc(r)} to {o}" for r, o in cs)
                + " on the input net"
            )
            comps = [a.al(a.fps[r]) for r, _ in rs] + [a.al(a.fps[r]) for r, _ in cs]
            ev = (
                f"{fp.ref} pin {fp.pads[idx].number} ({_fn(fp.pads[idx].pinfunction) or 'net ' + net}): "
                + parts_ev
                + ". Distance limit not proposed (rule default applies)"
            )
            out.append(
                {
                    "id": a.entry_id("FILT", f"{fp.ref}_{fp.pads[idx].number}"),
                    "kind": "adc_input_rc",
                    "components": comps,
                    "target": a.pin(row, idx),
                    "provenance": a.prov(ev),
                    "status": "proposed",
                }
            )
    return out


def _analog_supply_pads(a: _Afe, row: int) -> list[int]:
    """Supply pads of a converter that read as analog supplies: by pin function, else by the net's name."""
    fp = a.fps[row]
    out: list[int] = []
    for idx, p in enumerate(fp.pads):
        if p.net is None or not p.number or not a.is_supply(p.net):
            continue
        f = _fn(p.pinfunction)
        if (f and _ANALOG_SUPPLY_FN.match(f)) or (not f and _ANALOG_SUPPLY_NET.search(p.net)):
            out.append(idx)
    return sorted(out, key=lambda i: _num(fp, i))


def _filter_element_kind(a: _Afe, row: int) -> str | None:
    fp = a.fps[row]
    if a.two_term(row) is None:
        return None
    prefix = ref_prefix(fp.ref)
    v = a.value(row)
    lib = fp.lib_id
    if (
        prefix in _FB_PREFIXES
        or _FERRITE_VALUE.search(v)
        or "ferrite" in lib.lower()
        or "bead" in lib.lower()
    ):
        return "ferrite/inductor"
    if prefix == "R":
        o = a.ohms(row)
        if o is not None and 0 < o <= MAX_SUPPLY_FILTER_OHM:
            return "resistor"
    return None


def supply_filters(a: _Afe) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for crow in a.conv_rows:
        cfp = a.fps[crow]
        by_net: dict[str, list[int]] = {}
        for idx in _analog_supply_pads(a, crow):
            by_net.setdefault(str(cfp.pads[idx].net), []).append(idx)
        for clean in sorted(by_net):
            loads = by_net[clean]
            for erow in a.parts_on(clean):
                kind = _filter_element_kind(a, erow)
                raw = a.other_net(erow, clean)
                if kind is None or raw is None or a.b.is_ground(raw) or (erow, clean) in seen:
                    continue
                # the raw side must not itself be an analog supply pin net of this converter
                if any(str(cfp.pads[i].net) == raw for i in _analog_supply_pads(a, crow)):
                    continue
                caps = [r for r, o in a.shunt_caps(clean) if a.b.is_ground(o)]
                if not caps:
                    continue
                seen.add((erow, clean))
                efp = a.fps[erow]
                ev = (
                    f"{kind} {a.desc(erow)} between {raw} and {clean}; {clean} feeds the analog supply pin(s) "
                    + ", ".join(
                        f"{cfp.ref}.{cfp.pads[i].number} ({_fn(cfp.pads[i].pinfunction) or 'by net name'})"
                        for i in loads
                    )
                    + f" and has {len(caps)} capacitor(s) to ground ("
                    + ", ".join(a.fps[r].ref for r in caps[:6])
                    + ")"
                )
                out.append(
                    {
                        "id": a.entry_id("PSUF", efp.ref),
                        "kind": "psu_filter",
                        "element": a.al(efp),
                        "raw_net": raw,
                        "clean_net": clean,
                        "loads": [a.pin(crow, i) for i in loads],
                        "provenance": a.prov(ev),
                        "status": "proposed",
                    }
                )
    return sorted(out, key=lambda e: str(e["id"]))


# --------------------------------------------------------------------------- symmetric pairs

_PN_SUFFIX: Final = re.compile(r"^(.*?)([PN+\-])$", _I)


def _complement(f: str) -> tuple[str, str] | None:
    """``(base, polarity)`` of a pin function like ``AIN1+`` / ``AIN2P`` / ``VINN``; polarity ``P`` or ``N``."""
    m = _PN_SUFFIX.match(f)
    if not m or not m[1]:
        return None
    base, sign = m[1], m[2].upper()
    if sign in "P+":
        pol = "P"
    else:
        pol = "N"
    # a trailing P / N counts only after a digit or the words IN / AIN / VIN (not ``HP`` / ``SUPPLY``)
    if sign in "PN" and not re.search(r"(\d|IN|IN_)$", base, _I):
        return None
    return base.rstrip("_"), pol


def _joined_by_shunt(a: _Afe, n1: str, n2: str) -> bool:
    for r in a.parts_on(n1):
        o = a.ohms(r)
        if a.is_resistor(r) and a.other_net(r, n1) == n2 and o is not None and 0 < o <= MAX_SHUNT_OHM:
            return True
    return False


def _leg_nets(a: _Afe, net: str) -> tuple[str, list[int]]:
    """Net item of a leg: the pin net, chained to the far side when exactly one series resistor sits on it."""
    rs = a.series_resistors(net)
    if len(rs) == 1:
        return f"{net}+{rs[0][1]}", [rs[0][0]]
    return net, []


ARRAY_RADIUS_MM: Final = 0.5
"""Pairs whose offsets (second part minus first part) lie within this distance of a cluster's first pair form one
array entry; larger than the rule's own offset limit so a slightly misplaced channel stays in its array (heuristic)."""


def _arrays(a: _Afe, records: Sequence[tuple[int, int, str, str, str]]) -> list[dict[str, Any]]:
    """Matched parts of several channels that sit with the same pose relation: one ``parts``-only entry per cluster.

    ``records``: ``(row A, row B, kind, value, converter ref)``. Read from the poses of the board; the first pair of
    a cluster sets the relation and the others are compared with it by SYM-PLACE."""
    pl = a.placement
    if pl is None:
        return []
    out: list[dict[str, Any]] = []
    groups: dict[tuple[str, str, str, int, int], list[tuple[int, int]]] = {}
    for x, y, kind, value, conv in sorted(records, key=lambda t: (a.fps[t[0]].ref, t[0])):
        if int(pl.side[x]) != int(pl.side[y]) or int(pl.rot[x]) != int(pl.rot[y]):
            continue
        groups.setdefault((conv, kind, value, int(pl.rot[x]), int(pl.side[x])), []).append((x, y))
    radius = ARRAY_RADIUS_MM * 1e6
    for key in sorted(groups):
        clusters: list[list[tuple[int, int]]] = []
        for x, y in groups[key]:
            off = (int(pl.x[y]) - int(pl.x[x]), int(pl.y[y]) - int(pl.y[x]))
            for c in clusters:
                x0, y0 = c[0]
                o0 = (int(pl.x[y0]) - int(pl.x[x0]), int(pl.y[y0]) - int(pl.y[x0]))
                if ((off[0] - o0[0]) ** 2 + (off[1] - o0[1]) ** 2) ** 0.5 <= radius:
                    c.append((x, y))
                    break
            else:
                clusters.append([(x, y)])
        for c in clusters:
            if len(c) < 2:
                continue
            conv, kind, value, rot, _side = key
            out.append(
                {
                    "id": a.entry_id("SYMP", f"{conv}_{a.fps[c[0][0]].ref}"),
                    "parts": [[a.al(a.fps[x]), a.al(a.fps[y])] for x, y in c],
                    "relation": "translate",
                    "provenance": a.prov(
                        f"{len(c)} channels of {conv} have a {kind} {value} on each leg with the same rotation and a pose "
                        f"offset within {ARRAY_RADIUS_MM:g} mm of the first pair ({a.fps[c[0][0]].ref}/{a.fps[c[0][1]].ref}); "
                        "the first pair sets the relation, the offset limit is not proposed (rule default applies)"
                    ),
                    "status": "proposed",
                }
            )
    return out


def symmetric_pairs(a: _Afe, kinds: Mapping[int, str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    records: list[tuple[int, int, str, str, str]] = []
    for row in a.conv_rows:
        fp = a.fps[row]
        legs: dict[str, dict[str, int]] = {}
        for idx in a.conv_pins[row].analog:
            f = _fn(fp.pads[idx].pinfunction)
            c = _complement(f) if f else None
            if c is None or not a.is_signal(fp.pads[idx].net):
                continue
            legs.setdefault(c[0], {})[c[1]] = idx
        for base in sorted(legs):
            sides = legs[base]
            if set(sides) != {"P", "N"}:
                continue
            ip, in_ = sides["P"], sides["N"]
            np_, nn = str(fp.pads[ip].net), str(fp.pads[in_].net)
            if np_ == nn or _joined_by_shunt(a, np_, nn):
                continue  # the two sides of a current shunt are judged as a sensor chain
            item_p, rp = _leg_nets(a, np_)
            item_n, rn = _leg_nets(a, nn)
            # chain both legs or neither, so both measure the same span
            if bool(rp) != bool(rn):
                item_p, item_n, rp, rn = np_, nn, [], []
            pairs: list[tuple[int, int, str]] = []
            if rp and rn and a.value(rp[0]) == a.value(rn[0]) and a.value(rp[0]):
                pairs.append((rp[0], rn[0], "series resistor"))
            cp = [(r, o) for r, o in a.shunt_caps(np_) if a.b.is_ground(o)]
            cn = [(r, o) for r, o in a.shunt_caps(nn) if a.b.is_ground(o)]
            if len(cp) == 1 and len(cn) == 1 and a.value(cp[0][0]) == a.value(cn[0][0]) and a.value(cp[0][0]):
                pairs.append((cp[0][0], cn[0][0], "capacitor to ground"))
            e: dict[str, Any] = {
                "id": a.entry_id("SYM", f"{fp.ref}_{base}"),
                "nets": [item_p, item_n],
            }
            ev = [
                f"{fp.ref} pins {fp.pads[ip].number} / {fp.pads[in_].number} ({_fn(fp.pads[ip].pinfunction)} / {_fn(fp.pads[in_].pinfunction)}) are the two legs of one differential input",
                "length / layer limits not proposed (rule defaults apply)",
            ]
            if pairs:
                e["parts"] = [[a.al(a.fps[x]), a.al(a.fps[y])] for x, y, _ in pairs]
                rel = _best_relation(a, [(x, y) for x, y, _ in pairs])
                if rel is not None:
                    e["relation"] = rel
                ev.append(
                    "matched parts (same value): "
                    + ", ".join(f"{a.fps[x].ref}/{a.fps[y].ref} {why} {a.value(x)}" for x, y, why in pairs)
                    + (
                        f"; relation {rel} read from the current poses"
                        if rel
                        else "; relation left to the default"
                    )
                )
            e["provenance"] = a.prov("; ".join(ev))
            e["status"] = "proposed"
            out.append(e)
            records += [(x, y, why, a.value(x), fp.ref) for x, y, why in pairs]
    return out + _arrays(a, records)


def _best_relation(a: _Afe, pairs: Sequence[tuple[int, int]]) -> str | None:
    """The relation under which most pairs agree on side and rotation (ties: translate); ``None`` without poses."""
    pl = a.placement
    if pl is None:
        return None
    full = 360_000
    best, best_n = "translate", -1
    for rel in ("translate", "mirror_x", "mirror_y"):
        n = 0
        for x, y in pairs:
            ra, rb = int(pl.rot[x]), int(pl.rot[y])
            want = {"translate": ra, "mirror_x": full // 2 - ra, "mirror_y": -ra}[rel] % full
            err = abs(rb - want) % full
            if min(err, full - err) == 0 and int(pl.side[x]) == int(pl.side[y]):
                n += 1
        if n > best_n:
            best, best_n = rel, n
    return best


# --------------------------------------------------------------------------- guards and high-impedance nets

_OP_PIN: Final = re.compile(
    r"^(?P<base>\+IN|IN\+|-IN|IN-|\+|-|INP|INN|IN_?P|IN_?N|NONINV\w*|INV\w*|OUT|VOUT|OUTPUT|IN\d[+\-]|[+\-]IN\d)"
    r"(?:_?(?P<unit>[A-D1-4]))?$",
    _I,
)
_OP_NONINV: Final = frozenset(
    {"+IN", "IN+", "+", "INP", "IN_P", "IN1+", "IN2+", "IN3+", "IN4+", "+IN1", "+IN2"}
)
_OP_INV: Final = frozenset({"-IN", "IN-", "-", "INN", "IN_N", "IN1-", "IN2-", "IN3-", "IN4-", "-IN1", "-IN2"})
_NC_PIN: Final = re.compile(r"^(NC|N/C|DNC)\d*$", _I)
_GUARD_PIN: Final = re.compile(r"^(GRD|GUARD|GUARD_?OUT|GRD_?OUT|DRV_?GUARD)\d?$", _I)
ELECTROMETER_PART: Final = re.compile(
    r"(^|[^A-Z0-9])(LMP7721|ADA4530|OPA12[89]|AD549|LMC6001|LMC6041|AD515|OPA124|LMP7731)", _I
)
"""Amplifier families built for femto- to picoampere input currents; classification only (a part name, no value)."""
LOW_Z_OHM: Final = Decimal("1000000")
"""A resistor below this on an amplifier input net (a source or bias path) rules out the high-value-resistor evidence."""
HIGH_Z_OHM: Final = Decimal("10000000")
"""A resistor of at least this many ohm on an amplifier input net marks the node high-impedance (classification only)."""


def _pin_fn(pad: Pad) -> str:
    """The pin function in upper case without the ``_<pad number>`` suffix newer KiCad adds to repeated names."""
    fn = _fn(pad.pinfunction)
    if pad.number and fn.endswith("_" + pad.number.upper()):
        fn = fn[: -len(pad.number) - 1]
    return fn


def _op_role(pad: Pad) -> tuple[str, str] | None:
    """``(role, unit)`` of an op-amp pin by its name: role ``noninv`` / ``inv`` / ``out``; unit ``A``.. or ``""``.
    A trailing ``_<pad number>`` (KiCad 9 and later add it to repeated pin names) is dropped first."""
    fn = _fn(pad.pinfunction)
    if pad.number and fn.endswith("_" + pad.number.upper()):
        fn = fn[: -len(pad.number) - 1]
    m = _OP_PIN.match(fn)
    if m is None:
        return None
    base = m.group("base").upper()
    unit = (m.group("unit") or "").upper()
    if base in ("OUT", "VOUT", "OUTPUT"):
        return "out", unit
    if base in _OP_NONINV or base.startswith("NONINV"):
        return "noninv", unit
    if base in _OP_INV or base.startswith("INV"):
        return "inv", unit
    return None


def _is_amp_part(a: _Afe, row: int) -> bool:
    return a.b.role(a.fps[row]) in ("ic", "other", "") and ref_prefix(a.fps[row].ref) not in (
        "R",
        "C",
        "L",
        "D",
    )


def _amp_inputs(a: _Afe, net: str) -> list[tuple[int, int]]:
    """Op-amp style input pins (by pin name) of IC parts on ``net``."""
    out: list[tuple[int, int]] = []
    for r, i in a.b.pads_by_net.get(net, ()):
        if not _is_amp_part(a, r):
            continue
        role = _op_role(a.fps[r].pads[i])
        if role is not None and role[0] in ("noninv", "inv"):
            out.append((r, i))
    return sorted(out, key=lambda t: (a.fps[t[0]].ref, t[0], t[1]))


def high_z_reasons(a: _Afe, net: str) -> list[str]:
    """Why ``net`` reads as a high-impedance node, from what the board shows (empty: no evidence)."""
    if not a.is_signal(net):
        return []
    pins = _amp_inputs(a, net)
    if not pins or any(_is_output(a, r, i) for r, i in a.b.pads_by_net.get(net, ()) if _is_amp_part(a, r)):
        return []  # no amplifier input here, or an output drives the net (low impedance)
    out: list[str] = []
    resistors = [(r, a.ohms(r)) for r in a.parts_on(net) if a.is_resistor(r)]
    # a resistor below 1 megohm on the net is a source or bias path: the node is not left floating at high impedance
    if not any(o is not None and o < LOW_Z_OHM for _r, o in resistors):
        for r, o in resistors:
            if o is not None and o >= HIGH_Z_OHM:
                out.append(f"{a.desc(r)} on the net")
    for r, i in pins:
        fp = a.fps[r]
        if ELECTROMETER_PART.search(a.value(r)) or ELECTROMETER_PART.search(fp.lib_id):
            out.append(
                f"input pin {fp.ref}.{fp.pads[i].number} of {a.value(r) or fp.ref}, an electrometer-grade amplifier"
            )
            break
    others = [(r, i) for r, i in a.b.pads_by_net.get(net, ()) if (r, i) not in pins]
    if others and not out:
        no_dc = all(
            a.b.role(a.fps[r]) in ("passive", "connector", "test_point")
            and ref_prefix(a.fps[r].ref) not in ("R", "D", "L", "FB", "F")
            for r, _ in others
        )
        if no_dc:
            out.append(
                "no resistive path: only "
                + ", ".join(sorted({a.fps[r].ref for r, _ in others}))
                + " besides the amplifier input"
            )
    return out


def virtual_ground(a: _Afe, net: str) -> tuple[str, str] | None:
    """``(non-inverting input net, feedback part description)`` when ``net`` is the inverting input of an amplifier
    unit with a resistor or capacitor from its output to ``net``: the loop holds ``net`` at the potential of the
    non-inverting input, so copper on that net is at the same potential (``None`` when the board shows no loop)."""
    for r, i in _amp_inputs(a, net):
        role = _op_role(a.fps[r].pads[i])
        if role is None or role[0] != "inv":
            continue
        unit = role[1]
        plus: list[str] = []
        outs: set[str] = set()
        for j, p in enumerate(a.fps[r].pads):
            pr = _op_role(p)
            if p.net is None:
                continue
            if pr is None:
                if _is_output(a, r, j):
                    outs.add(str(p.net))
                continue
            if unit and pr[1] and pr[1] != unit:
                continue
            if pr[0] == "noninv":
                plus.append(str(p.net))
            elif pr[0] == "out":
                outs.add(str(p.net))
        if len(plus) != 1 or not outs:
            continue
        for f in a.parts_on(net):
            far = a.other_net(f, net)
            if far in outs and (a.is_resistor(f) or a.is_cap(f)):
                return plus[0], a.desc(f)
    return None


def _guard_pin_nets(a: _Afe) -> dict[str, list[tuple[int, int]]]:
    """Nets that carry a part's own guard pin (pin named GRD / GUARD) and are not ground or supply."""
    out: dict[str, list[tuple[int, int]]] = {}
    for r, fp in enumerate(a.fps):
        if not _is_amp_part(a, r):
            continue
        for i, p in enumerate(fp.pads):
            if p.net is not None and _GUARD_PIN.match(_fn(p.pinfunction)) and a.is_signal(p.net):
                out.setdefault(str(p.net), []).append((r, i))
    return out


def _nc_guard_nets(a: _Afe) -> dict[str, list[tuple[int, int]]]:
    """Nets that tie the no-connect pins of an electrometer amplifier to its own output (the guard trick: the
    pins beside the inputs sit at the input potential). ``(row, pad)`` leads with the output pin when the part
    has pin names; a part without names is read by shape: one signal net on three or more of its pads."""
    out: dict[str, list[tuple[int, int]]] = {}
    for r, fp in enumerate(a.fps):
        if not _is_amp_part(a, r) or not (
            ELECTROMETER_PART.search(a.value(r)) or ELECTROMETER_PART.search(fp.lib_id)
        ):
            continue
        named = any(p.pinfunction for p in fp.pads)
        by_net: dict[str, list[int]] = {}
        for i, p in enumerate(fp.pads):
            if p.net is not None and a.is_signal(p.net):
                by_net.setdefault(str(p.net), []).append(i)
        for net, idx in sorted(by_net.items()):
            nc = [
                i
                for i in idx
                if _NC_PIN.match(_fn(fp.pads[i].pinfunction)) or fp.pads[i].pintype == "no_connect"
            ]
            outs = [i for i in idx if _is_output(a, r, i)]
            if (named and nc and outs) or (not named and len(idx) >= 3):
                out.setdefault(net, []).append((r, (outs or idx)[0]))
    return out


def _is_output(a: _Afe, r: int, i: int) -> bool:
    pad = a.fps[r].pads[i]
    role = _op_role(pad)
    return (role is not None and role[0] == "out") or pad.pintype == "output"


def _guard_driver(
    a: _Afe, g: str, own: list[tuple[int, int]]
) -> tuple[int, int, str | None, int | None] | None:
    """``(row, pad, driver-side net, series resistor row)``: the pin that drives guard net ``g``, directly or through
    one series resistor; a guard pin of a part counts as its own driver."""
    for r, i in sorted(own, key=lambda t: (a.fps[t[0]].ref, t[1])):
        return r, i, None, None
    for r, i in sorted(a.b.pads_by_net.get(g, ()), key=lambda t: (a.fps[t[0]].ref, t[0], t[1])):
        if _is_amp_part(a, r) and _is_output(a, r, i):
            return r, i, None, None
    for r in a.parts_on(g):
        if not a.is_resistor(r):
            continue
        far = a.other_net(r, g)
        if far is None or not a.is_signal(far):
            continue
        for r2, i2 in sorted(a.b.pads_by_net.get(far, ()), key=lambda t: (a.fps[t[0]].ref, t[0], t[1])):
            if _is_amp_part(a, r2) and _is_output(a, r2, i2):
                return r2, i2, far, r
    return None


def _followed_nets(a: _Afe, r: int, i: int) -> list[str]:
    """Signal nets on the non-inverting input of the amplifier unit whose output is pad ``i`` of part ``r``."""
    fp = a.fps[r]
    role = _op_role(fp.pads[i])
    unit = role[1] if role else ""
    nets: set[str] = set()
    for p in fp.pads:
        pr = _op_role(p)
        if p.net is None or pr is None or pr[0] != "noninv" or (unit and pr[1] != unit):
            continue
        if a.is_signal(p.net):
            nets.add(str(p.net))
    return sorted(nets)


def guards(a: _Afe) -> list[dict[str, Any]]:
    """``guards`` entries: a guard net (named like one, or carrying a part's guard pin) with the nets it guards and
    its driver, then one entry per remaining high-impedance net (no guard net: the clearance rule can still judge it)."""
    out: list[dict[str, Any]] = []
    pin_nets = _guard_pin_nets(a)
    nc_nets = _nc_guard_nets(a)
    for n, rc in nc_nets.items():
        pin_nets.setdefault(n, []).extend(x for x in rc if x not in pin_nets.get(n, []))
    names = {
        n for n in a.b.net_names if _GUARD_NET.search(n) and not a.b.is_ground(n) and a.b.pads_by_net.get(n)
    }
    tp_names: dict[str, str] = {}
    for n, pads in a.b.pads_by_net.items():
        for r, _i in pads:
            if a.b.role(a.fps[r]) == "test_point" and _GUARD_NET.search(a.value(r)) and not a.b.is_ground(n):
                tp_names.setdefault(n, a.fps[r].ref)
    names |= set(tp_names)
    guarded_all: set[str] = set()
    cands = [g for g in sorted(names | set(pin_nets)) if a.is_signal(g)]
    drivers = {g: _guard_driver(a, g, pin_nets.get(g, [])) for g in cands}
    # a guard-named net on the driver side of a series resistor is the driver's output, not a second guard
    driver_side = {d[2] for d in drivers.values() if d is not None and d[2] is not None}
    for g in cands:
        if g in driver_side:
            continue
        own = pin_nets.get(g, [])
        drv = drivers[g]
        guarded: dict[str, str] = {}
        ev: list[str] = []
        if drv is not None:
            r, i, far, rr = drv
            for n in _followed_nets(a, r, i):
                if n != g:
                    guarded.setdefault(
                        n,
                        f"on the non-inverting input of {a.fps[r].ref}, whose pin {a.fps[r].pads[i].number} drives the guard",
                    )
        # inputs of the parts that carry the guard pins (the guard pin sits beside the input it protects)
        for r2, _i2 in a.b.pads_by_net.get(g, ()):
            if not _is_amp_part(a, r2) or not _op_pad_count(a, r2):
                continue
            for p in a.fps[r2].pads:
                if p.net is None or str(p.net) == g or not a.is_signal(p.net):
                    continue
                role = _op_role(p)
                if role is None or role[0] == "out":
                    continue
                why = high_z_reasons(a, str(p.net))
                if why:
                    guarded.setdefault(
                        str(p.net), f"input of {a.fps[r2].ref} with a pin on the guard net ({why[0]})"
                    )
        if not guarded and own:
            # a part's guard pin: its input nets, when the part is an electrometer amplifier
            for r2, _i2 in own:
                unnamed = not any(p.pinfunction for p in a.fps[r2].pads)
                for p in a.fps[r2].pads:
                    role = _op_role(p)
                    if (
                        p.net is not None
                        and (unnamed or (role is not None and role[0] != "out"))
                        and a.is_signal(p.net)
                        and str(p.net) != g
                    ):
                        why = high_z_reasons(a, str(p.net))
                        if why:
                            guarded.setdefault(str(p.net), f"input of {a.fps[r2].ref} ({why[0]})")
        if not guarded:
            continue
        e: dict[str, Any] = {"id": a.entry_id("GUARD", g), "guarded": sorted(guarded), "guard": g}
        ignore: dict[str, str] = {}
        why_named = (
            f"net {g} ties no-connect pins of {a.fps[nc_nets[g][0][0]].ref} to the part's own output, the "
            "guard trick of an electrometer amplifier"
            if g in nc_nets and g not in names
            else f"net {g} carries test point {tp_names[g]} valued like a guard"
            if g in tp_names and not _GUARD_NET.search(g)
            else (
                f"net {g} is named like a guard"
                if g in names
                else f"net {g} carries guard pin {_pin_desc(a, own[0])}"
            )
        )
        ev.append(why_named)
        if drv is not None:
            r, i, far, rr = drv
            e["drive"] = "driven"
            e["drivers"] = [a.pin(r, i)]
            how = (
                f"output pin {a.fps[r].ref}.{a.fps[r].pads[i].number}, which also feeds the part's no-connect pins"
                if g in nc_nets and (r, i) in own and _is_output(a, r, i)
                else "a guard pin of its own part"
                if (r, i) in own
                else f"output pin {a.fps[r].ref}.{a.fps[r].pads[i].number}"
            )
            ev.append(
                f"driven by {how}"
                + (f" through series resistor {a.desc(rr)} (driver-side net {far})" if rr is not None else "")
            )
            if far is not None:
                ignore[far] = (
                    f"driver-side net of series resistor {a.desc(rr)}" if rr is not None else "driver side"
                )
        else:
            ev.append("no driver pin found on the net or one series resistor away, so drive is left out")
        for n in sorted(guarded):
            vg = virtual_ground(a, n)
            if vg is not None and vg[0] != g and vg[0] not in guarded:
                ignore.setdefault(vg[0], f"{n} is held at {vg[0]} by the loop through {vg[1]}")
        if ignore:
            e["ignore_nets"] = sorted(ignore)
            ev.append(
                "same potential, not judged: " + "; ".join(f"{k} ({v})" for k, v in sorted(ignore.items()))
            )
        ev.append(
            "guarded: "
            + "; ".join(
                f"{n} ({guarded[n]}" + "".join(f"; {w}" for w in high_z_reasons(a, n)[:1]) + ")"
                for n in sorted(guarded)
            )
        )
        ev.append("clearance and gap limits, source impedance and leakage budget not proposed")
        e["provenance"] = a.prov("; ".join(ev))
        e["status"] = "proposed"
        out.append(e)
        guarded_all |= set(guarded)
    # high-impedance nets nobody guards
    seen: set[str] = set()
    for net in sorted(a.b.pads_by_net):
        if net in guarded_all or net in seen:
            continue
        why = high_z_reasons(a, net)
        if not why:
            continue
        seen.add(net)
        pins = _amp_inputs(a, net)
        vg = virtual_ground(a, net)
        entry: dict[str, Any] = {"id": a.entry_id("HIZ", net), "guarded": [net]}
        if vg is not None:
            entry["ignore_nets"] = [vg[0]]
        out.append(
            {
                **entry,
                "provenance": a.prov(
                    f"net {net} reads as high-impedance: {why[0]}; amplifier input pin(s) "
                    + ", ".join(f"{a.fps[r].ref}.{a.fps[r].pads[i].number}" for r, i in pins)
                    + (
                        f"; {net} is held at {vg[0]} by the loop through {vg[1]}, so {vg[0]} is not judged"
                        if vg is not None
                        else ""
                    )
                    + ". No guard net is on the board by name, so none is proposed; clearance, source impedance and leakage budget not proposed"
                ),
                "status": "proposed",
            }
        )
    return out


def _op_pad_count(a: _Afe, r: int) -> int:
    return sum(1 for p in a.fps[r].pads if _op_role(p) is not None)


def _pin_desc(a: _Afe, rc: tuple[int, int]) -> str:
    r, i = rc
    return f"{a.fps[r].ref}.{a.fps[r].pads[i].number} ({_fn(a.fps[r].pads[i].pinfunction)})"


# --------------------------------------------------------------------------- sensor chains


def sensor_chains(a: _Afe) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(sensor_chains, sense_rc filters)`` for current shunts that reach one amplifier."""
    chains: list[dict[str, Any]] = []
    filts: list[dict[str, Any]] = []
    for srow, sfp in enumerate(a.fps):
        if ref_prefix(sfp.ref) != "R" and "shunt" not in sfp.lib_id.lower():
            continue
        o = a.ohms(srow)
        if o is None or not (0 < o <= MAX_SHUNT_OHM):
            continue
        # a Kelvin shunt has more than two pads: the sense nets are the ones that reach an amplifier input
        nets: dict[str, int] = {}
        for p in sfp.pads:
            if p.net is not None and p.number and not a.b.is_ground(p.net):
                nets.setdefault(str(p.net), int(p.number) if p.number.isdigit() else 10**9)
        sides = sorted(((num, net) for net, num in nets.items()), key=lambda t: (t[0], t[1]))
        found: list[
            tuple[str, int, int, str, list[int]]
        ] = []  # (shunt net, amp row, amp pad, amp net, filter rows)
        for _, net in sides:
            hit = _amp_pin(a, net, {srow}, 0)
            if hit is not None:
                found.append((net, *hit))
        if len(found) > 2:
            # a Kelvin shunt on an analog switch: the force nets reach the switch too; the sense nets are the
            # ones that go nowhere else (the shunt pad, the switch pin and at most one filter part)
            found = [f for f in found if len(a.b.pads_by_net.get(f[0], ())) <= 3]
        if len(found) != 2 or found[0][1] != found[1][1]:
            continue
        arow = found[0][1]
        afp = a.fps[arow]
        items: list[str] = []
        frows: list[int] = []
        for net, _ar, _ap, amp_net, fr in found:
            items.append(f"{net}+{amp_net}" if amp_net != net else net)
            frows += fr
        e: dict[str, Any] = {
            "id": a.entry_id("SENSE", sfp.ref),
            "kind": "shunt",
            "p": items[0],
            "n": items[1],
            "shunt": a.al(sfp),
            "amp": a.al(afp),
        }
        fcaps: list[int] = []
        for _net, _ar, _ap, amp_net, _fr in found:
            fcaps += [r for r, _o in a.shunt_caps(amp_net) if r not in fcaps]
        parts = sorted(set(frows) | set(fcaps), key=lambda r: (a.fps[r].ref, r))
        if parts:
            e["filter"] = [a.al(a.fps[r]) for r in parts]
        e["provenance"] = a.prov(
            f"shunt {a.desc(srow)} (value reads {o} ohm), sense nets {found[0][0]} and {found[1][0]}; both sides reach sense "
            f"inputs {', '.join(afp.ref + '.' + afp.pads[f[2]].number for f in found)} of {afp.ref}"
            + (f" through {', '.join(a.desc(r) for r in frows)}" if frows else "")
            + "".join(
                f", through analog switch {a.fps[r].ref}"
                for net, _ar, _ap, amp_net, _fr in found
                for r, far in _mux_hops(a, net)
                if far == amp_net
            )
            + ". Polarity follows the shunt's pad numbers; gap and length limits not proposed"
        )
        e["status"] = "proposed"
        chains.append(e)
        for _net, _ar, ap, amp_net, fr in found:
            comps = sorted(set(fr) | {r for r, _o in a.shunt_caps(amp_net)}, key=lambda r: (a.fps[r].ref, r))
            if not comps:
                continue
            filts.append(
                {
                    "id": a.entry_id("SFILT", f"{sfp.ref}_{afp.pads[ap].number}"),
                    "kind": "sense_rc",
                    "components": [a.al(a.fps[r]) for r in comps],
                    "target": a.pin(arow, ap),
                    "provenance": a.prov(
                        f"filter parts at sense pin {afp.ref}.{afp.pads[ap].number} of {afp.ref} for shunt {sfp.ref}: "
                        + ", ".join(a.desc(r) for r in comps)
                        + ". Distance limit not proposed"
                    ),
                    "status": "proposed",
                }
            )
    return chains, filts


def _mux_hops(a: _Afe, net: str) -> list[tuple[int, str]]:
    """``(row, far net)`` for each analog multiplexer or switch whose source-side pin (S, NO, NC) is on ``net``: the
    net of its common pin (D, COM) of the same section (``A`` / ``B`` suffix), so a sense or electrode net can be
    followed to the amplifier behind the switch. A part counts when it has at least two source-side pins and a
    common pin by name; parts without pin names are not followed."""
    out: list[tuple[int, str]] = []
    for r, i in a.b.pads_by_net.get(net, ()):
        fp = a.fps[r]
        m = _MUX_SRC.match(_pin_fn(fp.pads[i]))
        if m is None or sum(1 for p in fp.pads if _MUX_SRC.match(_pin_fn(p))) < 2:
            continue
        section = (m.group(2) or "").upper()
        coms = [
            p
            for p in fp.pads
            if p.net is not None
            and (c := _MUX_COM.match(_pin_fn(p))) is not None
            and (c.group(2) or "").upper() == section
        ]
        if len(coms) == 1 and str(coms[0].net) != net and a.is_signal(coms[0].net):
            out.append((r, str(coms[0].net)))
    return sorted(set(out), key=lambda t: (a.fps[t[0]].ref, t[0], t[1]))


def _is_net_tie(a: _Afe, row: int) -> bool:
    fp = a.fps[row]
    return len(fp.pads) == 2 and (
        _NET_TIE.search(fp.lib_id) is not None or _NET_TIE.search(a.value(row)) is not None
    )


def _series_ties(a: _Afe, net: str) -> list[tuple[int, str]]:
    """Net-tie parts with one pad on ``net``: (row, far net)."""
    out: list[tuple[int, str]] = []
    for r in a.parts_on(net):
        if not _is_net_tie(a, r):
            continue
        o = a.other_net(r, net)
        if o is not None and a.is_signal(o):
            out.append((r, o))
    return sorted(out, key=lambda t: (a.fps[t[0]].ref, t[0]))


def _sense_pin(a: _Afe, r: int, idx: int) -> bool:
    """Is pad ``idx`` of part ``r`` a sense input: by pin name, or (no pin names on the part) any signal pad of a
    known current-sense amplifier family."""
    fp = a.fps[r]
    fn = _pin_fn(fp.pads[idx])
    if fn:
        if fn in ("+", "-"):  # an in-amp names its inputs by sign only
            return bool(
                _SENSE_AMP_PART.search(a.value(r)) or _SENSE_AMP_PART.search(fp.lib_id)
            ) and a.is_signal(fp.pads[idx].net)
        return _SENSE_IN_FN.match(fn) is not None
    if not any(p.pinfunction for p in fp.pads) and (
        _SENSE_AMP_PART.search(a.value(r)) or _SENSE_AMP_PART.search(fp.lib_id)
    ):
        return a.is_signal(fp.pads[idx].net)
    return False


def _amp_pin(a: _Afe, net: str, skip: set[int], depth: int) -> tuple[int, int, str, list[int]] | None:
    """A sense input pad on ``net``, or one resistor (or net tie) away: ``(amp row, pad index, amp-side net, filter rows)``."""
    for r, idx in a.b.pads_by_net.get(net, ()):
        if r in skip:
            continue
        fp = a.fps[r]
        if a.b.role(fp) in ("passive", "inductor", "connector", "test_point"):
            continue
        if _sense_pin(a, r, idx):
            return r, idx, net, []
    if depth == 0:
        for r2, far in a.series_resistors(net):
            if r2 in skip:
                continue
            got = _amp_pin(a, far, skip | {r2}, 1)
            if got is not None:
                return got[0], got[1], got[2], [r2, *got[3]]
        for r2, far in _series_ties(a, net):
            if r2 in skip:
                continue
            got = _amp_pin(a, far, skip | {r2}, 1)
            if got is not None:
                return got[0], got[1], got[2], got[3]
        for r2, far in _mux_hops(a, net):  # the sense line may reach the amplifier through an analog switch
            if r2 in skip:
                continue
            got = _amp_pin(a, far, skip | {r2}, 1)
            if got is not None:
                return got[0], got[1], got[2], got[3]
    return None


# --------------------------------------------------------------------------- entry point


def propose_afe(
    b: _Board,
    al: Callable[[Footprint], str],
    conv_rows: Sequence[int],
    conv_pins: Mapping[int, _Pins],
    kinds: Mapping[int, str],
    entry_id: Callable[[str, str], str],
    source: str,
    placement: Placement | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """The four sections; empty lists are kept so the caller can count them."""
    a = _Afe(b, al, conv_rows, conv_pins, entry_id, source, placement)
    chains, sense_filters = sensor_chains(a)
    filters = input_filters(a, kinds) + supply_filters(a) + sense_filters
    return {
        "filters": filters,
        "symmetric_pairs": symmetric_pairs(a, kinds),
        "guards": guards(a),
        "sensor_chains": chains,
    }
