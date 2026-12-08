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

from copperlint.core.model import Footprint, Placement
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
_GUARD_NET: Final = re.compile(r"(^|[^A-Z])(GUARD|GRD_?RING|DRV_?GUARD|GUARD_?RING)($|[^A-Z])", _I)
_OPAMP_NONINV_FN: Final = re.compile(r"^(IN_?\+|\+IN|INP|IN_?P|NONINV\w*|VIN\+|\+)$|^IN\d?\+$", _I)
_OPAMP_OUT_FN: Final = re.compile(r"^(OUT\d?|VOUT|OUTPUT|OUT[A-D])$", _I)
_SENSE_IN_FN: Final = re.compile(
    r"^(V?IN[+\-]|IS[+\-]|RS[+\-]|SENSE[+\-PN]|CS[+\-]|ISENSE[+\-]|IP|IM|SR[PN]|INP|INN|VIN[+\-]|SNS[+\-PN]|SENSE\d?[+\-]|"
    r"IN_?[+\-PM]|VS[+\-]|SHUNT[+\-PN]|CSP|CSN|ISNS[+\-PN])$",
    _I,
)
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
            if np_ == nn:
                continue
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


# --------------------------------------------------------------------------- guards


def guards(a: _Afe) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for g in sorted(n for n in a.b.net_names if _GUARD_NET.search(n)):
        if a.b.is_ground(g):
            continue
        for row, idx in a.b.pads_by_net.get(g, ()):
            fp = a.fps[row]
            pad = fp.pads[idx]
            f = _fn(pad.pinfunction)
            if not (_OPAMP_OUT_FN.match(f) or pad.pintype == "output"):
                continue
            guarded = sorted(
                {
                    str(p.net)
                    for p in fp.pads
                    if p.net is not None
                    and p.net != g
                    and _OPAMP_NONINV_FN.match(_fn(p.pinfunction))
                    and a.is_signal(p.net)
                }
            )
            if not guarded:
                continue
            out.append(
                {
                    "id": a.entry_id("GUARD", g),
                    "guarded": guarded,
                    "guard": g,
                    "drive": "driven",
                    "drivers": [a.pin(row, idx)],
                    "provenance": a.prov(
                        f"net {g} is named like a guard and is driven by {fp.ref} pin {pad.number} ({f or 'output'}); "
                        f"guarded net(s) {', '.join(guarded)} are on its non-inverting input. Clearance and gap limits not proposed"
                    ),
                    "status": "proposed",
                }
            )
            break
    return out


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


def _amp_pin(a: _Afe, net: str, skip: set[int], depth: int) -> tuple[int, int, str, list[int]] | None:
    """A sense input pad on ``net``, or one resistor away: ``(amp row, pad index, amp-side net, filter rows)``."""
    for r, idx in a.b.pads_by_net.get(net, ()):
        if r in skip:
            continue
        fp = a.fps[r]
        if a.b.role(fp) in ("passive", "inductor", "connector", "test_point"):
            continue
        if _SENSE_IN_FN.match(_fn(fp.pads[idx].pinfunction)):
            return r, idx, net, []
    if depth == 0:
        for r2, far in a.series_resistors(net):
            if r2 in skip:
                continue
            got = _amp_pin(a, far, skip | {r2}, 1)
            if got is not None:
                return got[0], got[1], got[2], [r2, *got[3]]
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
