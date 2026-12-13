"""Compile approved design intent and a fab profile into KiCad custom design rules (``.kicad_dru`` text).

Pure: text in, text out. Reading and writing files is the job of ``tools/dru_cli.py``.

The compiler produces one *managed block*: a run of lines between two marker comments. ``merge_block``
puts the block into an existing rules file without touching a byte outside the markers; ``remove_block``
is its inverse. Only entries with ``status: approved`` are compiled.

KiCad facts this module relies on (kicad-cli 10.0.4):

* a syntax error or unknown constraint drops the *whole* rules file silently, so the block is built only
  from constraints verified to load, and ``canary_rule`` lets a check prove the file was read;
* for one constraint type the last matching rule wins, so fab rules come first, intent rules after them
  (never looser than the fab value), and the block sits at the top of the user's file so the user's own
  rules, which come later, take precedence;
* ``diff_pair_gap`` and ``diff_pair_uncoupled`` fire only through ``A.inDiffPair('<base>')``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final, cast

from copperlint.core.model import BoardStatic
from copperlint.core.units import mm_to_nm
from copperlint.intent.facts import extract_facts
from copperlint.rules import ipc2221
from copperlint.rules.tokens import resolve_token

BLOCK_VERSION: Final = "1"
BEGIN_PREFIX: Final = "# copperlint:begin"
END_LINE: Final = "# copperlint:end"
CANARY_NAME: Final = "copperlint_canary"

GAP_MIN_RATIO: Final = Decimal("0.9")
GAP_MAX_RATIO: Final = Decimal("1.5")
"""Allowed pair gap relative to the intent gap: 0.9 x to 1.5 x (the upper bound is DIFF-COUPLE's gap_tol)."""
WIDTH_STEP_NM: Final = 10_000
"""Current-derived widths are rounded up to a multiple of this (0.01 mm)."""
DEFAULT_COPPER_NM: Final = 35_000
DEFAULT_DELTA_T_C: Final = 10.0
K_EXTERNAL: Final = Decimal("0.048")
K_INTERNAL: Final = Decimal("0.024")

_SILK: Final = "(A.Layer == 'F.Silkscreen' || A.Layer == 'B.Silkscreen')"
_BAD_NET_CHARS: Final = re.compile(r"""['"\\*?\r\n\t]""")
_NAME_SAFE: Final = re.compile(r"[^A-Za-z0-9_]+")


class DruError(ValueError):
    """The input or the existing rules file cannot be handled; the message says why."""


@dataclass(frozen=True, slots=True)
class DruRule:
    name: str
    origin: str
    """Where it came from: ``fab:<key>`` or ``<section>/<entry id>``."""
    text: str
    """The rule as one line, no newline."""


@dataclass(frozen=True, slots=True)
class Skipped:
    origin: str
    reason: str


@dataclass(frozen=True, slots=True)
class DruResult:
    block: str
    """Marker lines and rules, ``\\n`` line ends, ends with a newline."""
    rules: tuple[DruRule, ...]
    skipped: tuple[Skipped, ...]
    notes: tuple[str, ...]
    ignored: tuple[str, ...] = ()
    """Entries that are not approved (``<section>/<id>``), not compiled."""

    @property
    def rule_names(self) -> tuple[str, ...]:
        return tuple(r.name for r in self.rules)


@dataclass(frozen=True, slots=True)
class DruOptions:
    copper_oz: float = 1.0
    """Which copper-weight keys of the fab profile apply (``min_track_width_1oz`` ...)."""
    delta_t_c: float = DEFAULT_DELTA_T_C
    copper_nm: int | None = None
    """Copper thickness for current-derived widths; None = the board's outer copper layer, else 35 um."""
    coating: str = "none"
    """External layer surface for voltage spacing: ``none``, ``conformal`` or ``polymer``."""


# --------------------------------------------------------------------------- formatting


def fmt_mm(nm: int) -> str:
    """``nm`` as KiCad length text: millimetres with at most 6 decimals, trailing zeros trimmed."""
    sign = "-" if nm < 0 else ""
    whole, frac = divmod(abs(nm), 1_000_000)
    text = f"{whole}.{frac:06d}".rstrip("0").rstrip(".")
    return f"{sign}{text}mm"


def _oz_text(oz: float) -> str:
    return f"{oz:g}".replace(".", "_")


def _slug(text: str) -> str:
    return _NAME_SAFE.sub("_", text).strip("_") or "x"


def _net_condition(nets: Sequence[str]) -> str:
    if len(nets) == 1:
        return f"A.NetName == '{nets[0]}'"
    return "(" + " || ".join(f"A.NetName == '{n}'" for n in nets) + ")"


def _group(nets: Sequence[str], side: str) -> str:
    cond = " || ".join(f"{side}.NetName == '{n}'" for n in nets)
    return f"({cond})"


def _volt_slug(v: float) -> str:
    return _slug(f"{v:g}".replace("-", "n").replace(".", "p"))


def _rule_text(
    name: str,
    constraint: str,
    *,
    condition: str | None = None,
    layer: str | None = None,
    severity: str | None = None,
) -> str:
    parts = [f"(rule {name}"]
    if severity:
        parts.append(f"(severity {severity})")
    if layer:
        parts.append(f"(layer {layer})")
    parts.append(f"(constraint {constraint})")
    if condition:
        parts.append(f'(condition "{condition}")')
    return " ".join(parts) + ")"


def _maps(x: object) -> list[Mapping[str, Any]]:
    if not isinstance(x, list):
        return []
    return [m for m in x if isinstance(m, Mapping)]  # pyright: ignore[reportUnknownVariableType]


def _num(x: object) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return float(x)


# --------------------------------------------------------------------------- the compiler


@dataclass(slots=True)
class _Builder:
    intent: Mapping[str, Any]
    fab: Mapping[str, Any]
    board: BoardStatic | None
    options: DruOptions
    rules: list[DruRule] = field(default_factory=lambda: [])
    skipped: list[Skipped] = field(default_factory=lambda: [])
    notes: list[str] = field(default_factory=lambda: [])
    ignored: list[str] = field(default_factory=lambda: [])
    names: set[str] = field(default_factory=lambda: set())
    fab_min_nm: dict[str, int] = field(default_factory=lambda: {})
    """Constraint type -> the global fab minimum (intent rules never go below it)."""
    class_floor: dict[str, int] = field(default_factory=lambda: {})
    """Net -> the largest ``track_width_mm`` a net class asks for; current widths never go below it."""

    # ---- helpers
    def add(self, name: str, origin: str, text: str) -> None:
        unique, i = name, 1
        while unique in self.names:
            i += 1
            unique = f"{name}_{i}"
        if unique != name:
            text = text.replace(f"(rule {name} ", f"(rule {unique} ", 1)
        self.names.add(unique)
        self.rules.append(DruRule(unique, origin, text))

    def skip(self, origin: str, reason: str) -> None:
        self.skipped.append(Skipped(origin, reason))

    def approved(self, section: str) -> list[Mapping[str, Any]]:
        out: list[Mapping[str, Any]] = []
        for e in sorted(_maps(self.intent.get(section)), key=lambda e: str(e.get("id", ""))):
            if e.get("status") == "approved":
                out.append(e)
            else:
                self.ignored.append(f"{section}/{e.get('id')}")
        return out

    def net_names(self) -> frozenset[str] | None:
        return None if self.board is None else frozenset(n.name for n in self.board.nets)

    def usable_net(self, origin: str, net: str) -> bool:
        if _BAD_NET_CHARS.search(net):
            self.skip(origin, f"net name {net!r} has a character a rule condition cannot carry")
            return False
        known = self.net_names()
        if known is not None and net not in known:
            self.skip(origin, f"net {net!r} is not on the board")
            return False
        return True

    def fab_value(self, templates: Sequence[str]) -> tuple[str, int] | None:
        values = self.fab.get("values")
        if not isinstance(values, Mapping):
            return None
        oz = _oz_text(self.options.copper_oz)
        for t in templates:
            key = t.format(oz=oz)
            row = values.get(key)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(row, Mapping):
                hard = _num(row.get("hard_min"))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
                if hard is not None and hard > 0:
                    return key, mm_to_nm(Decimal(str(hard)))
        return None

    # ---- fab
    def fab_rules(self) -> None:
        if not self.fab.get("values"):
            self.notes.append("no fab profile values: only intent rules are compiled")
            return
        raw: Any = self.fab.get("layers")
        layers: list[Any] = cast("list[Any]", raw) if isinstance(raw, list) else []
        if self.board is not None and layers:
            n = len(self.board.stackup.copper_layers)
            if n and n not in layers:
                have = ", ".join(str(x) for x in layers)
                self.notes.append(
                    f"fab profile {self.fab.get('name')} is for {have} copper layers, the board has {n}"
                )
        for name, constraint, templates, condition in _FAB_SPECS:
            hit = self.fab_value(templates)
            if hit is None:
                continue
            key, nm = hit
            rname = f"copperlint_fab_{name}"
            self.add(
                rname,
                f"fab:{key}",
                _rule_text(rname, f"{constraint} (min {fmt_mm(nm)})", condition=condition),
            )
            if condition is None:
                self.fab_min_nm.setdefault(constraint, nm)

    # ---- intent: current-carrying widths
    def pin_net(self, token: str) -> str | None:
        if self.board is None:
            return None
        for cut in [i for i, ch in enumerate(token) if ch == "."][::-1]:
            comp, pin = token[:cut], token[cut + 1 :]
            row = resolve_token(self.board, self.intent, comp)
            if row is None:
                continue
            fp = self.board.footprints[row]
            found = [p for p in fp.pads if p.number == pin] or [p for p in fp.pads if p.pinfunction == pin]
            nets = {p.net for p in found if p.net}
            if len(nets) == 1:
                return next(iter(nets))
        return None

    def currents(self) -> dict[str, tuple[float, list[str]]]:
        """net -> (largest current in A, entries that asked for it)."""
        cur: dict[str, tuple[float, list[str]]] = {}

        def note(net: str, amps: float, origin: str) -> None:
            if not self.usable_net(origin, net):
                return
            have = cur.get(net)
            if have is None or amps > have[0]:
                cur[net] = (amps, [origin] if have is None else [*have[1], origin])
            else:
                have[1].append(origin)

        for e in self.approved("net_classes"):
            origin = f"net_classes/{e.get('id')}"
            amps = _num(e.get("max_current_a"))
            if amps is None:
                loads = [_num(ld.get("current_a")) for ld in _maps(e.get("loads"))]
                amps = sum(x for x in loads if x is not None) or None
            if amps is None or amps <= 0:
                continue
            for net in sorted({str(n) for n in e.get("nets") or ()}):
                note(net, amps, origin)
        for e in self.approved("current_paths"):
            origin = f"current_paths/{e.get('id')}"
            amps = _num(e.get("current_a"))
            if amps is None or amps <= 0:
                continue
            a, b = self.pin_net(str(e.get("from"))), self.pin_net(str(e.get("to")))
            if a is None or a != b:
                self.skip(origin, "the end pins do not resolve to one net on the board")
                continue
            note(a, amps, origin)
        return cur

    def copper_nm(self) -> int:
        if self.options.copper_nm is not None:
            return self.options.copper_nm
        if self.board is not None:
            for layer in self.board.stackup.layers:
                if layer.kind == "copper" and layer.thickness:
                    return layer.thickness
        return DEFAULT_COPPER_NM

    def width_rules(self) -> None:
        from copperlint.rules.builtin._ipc_width import dec, ipc2221_width_nm

        cur = self.currents()
        if not cur:
            return
        explicit = self.class_floor
        thk = self.copper_nm()
        dt = dec(self.options.delta_t_c)
        fab_w = self.fab_min_nm.get("track_width", 0)
        inner_layers = self.board is None or len(self.board.stackup.copper_layers) > 2
        groups: dict[tuple[str, int], dict[str, list[str]]] = {}
        for net in sorted(cur):
            amps, origins = cur[net]
            for side, k in (("outer", K_EXTERNAL), ("inner", K_INTERNAL)):
                if side == "inner" and not inner_layers:
                    continue
                w = ipc2221_width_nm(dec(amps), dt, thk, k)
                w = max(-(-w // WIDTH_STEP_NM) * WIDTH_STEP_NM, fab_w, explicit.get(net, 0))
                groups.setdefault((side, w), {})[net] = origins
        for (side, w), members in sorted(groups.items()):
            nets = sorted(members)
            origins = sorted({o for v in members.values() for o in v})
            rname = f"copperlint_current_{side}_{w // 1000}um"
            self.add(
                rname,
                ", ".join(origins),
                _rule_text(
                    rname,
                    f"track_width (min {fmt_mm(w)})",
                    condition=_net_condition(nets),
                    layer=side,
                    severity="warning",
                ),
            )
        self.notes.append(
            f"current widths: IPC-2221 at {self.options.delta_t_c:g} C rise, "
            f"{thk / 1000:g} um copper, rounded up to 0.01 mm, severity warning"
        )

    # ---- intent: widths and clearances stated per net class
    def class_rules(self) -> None:
        """``track_width_mm`` and ``clearance_mm`` of net classes: one rule per class and value, the
        looser values first (KiCad applies the last matching rule, so a net in two classes gets the
        stricter). A value below the fab minimum is raised to it."""
        for key, constraint in (("track_width_mm", "track_width"), ("clearance_mm", "clearance")):
            rows: list[tuple[int, str, list[str], str]] = []
            for e in self.approved("net_classes"):
                raw = _num(e.get(key))
                if raw is None:
                    continue
                eid = str(e.get("id"))
                origin = f"net_classes/{eid}"
                if raw <= 0:
                    self.skip(origin, f"{key} must be positive")
                    continue
                nets = sorted(
                    {n for n in (str(x) for x in e.get("nets") or ()) if self.usable_net(origin, n)}
                )
                if not nets:
                    continue
                nm = mm_to_nm(Decimal(str(raw)))
                floor = self.fab_min_nm.get(constraint, 0)
                if nm < floor:
                    self.notes.append(
                        f"{origin}: {key} {fmt_mm(nm)} is below the fab minimum {fmt_mm(floor)}: raised to it"
                    )
                    nm = floor
                rows.append((nm, eid, nets, origin))
                if constraint == "track_width":
                    for n in nets:
                        self.class_floor[n] = max(self.class_floor.get(n, 0), nm)
            for nm, eid, nets, origin in sorted(rows, key=lambda r: (r[0], r[1])):
                rname = f"copperlint_class_{_slug(eid)}_{constraint}"
                self.add(
                    rname,
                    origin,
                    _rule_text(rname, f"{constraint} (min {fmt_mm(nm)})", condition=_net_condition(nets)),
                )

    # ---- voltage spacing (IPC-2221B), the compiled form of HV-SPACE
    def _hv_coating(self) -> str:
        """External surface for the voltage tables: the option when set, else the approved
        ``rules.HV-SPACE.params.coating`` of the intent (so DRC and lint use the same table), else none."""
        if self.options.coating in ipc2221.COATINGS and self.options.coating != "none":
            return self.options.coating
        rules: object = self.intent.get("rules")
        entry: object = (
            cast(Mapping[str, object], rules).get("HV-SPACE") if isinstance(rules, Mapping) else None
        )
        if isinstance(entry, Mapping):
            entry_map = cast(Mapping[str, object], entry)
            params: object = entry_map.get("params")
            if entry_map.get("status") == "approved" and isinstance(params, Mapping):
                value = cast(Mapping[str, object], params).get("coating")
                if isinstance(value, str) and value in ipc2221.COATINGS:
                    return value
        return "none"

    def hv_rules(self) -> None:
        """One clearance rule per pair of voltage groups (nets at one working voltage) whose IPC-2221B spacing
        is above the fab minimum, so KiCad's own DRC enforces it. Voltages: approved net class ``voltage_v``,
        else a power net's name, else 0 for a ground net (the last two need the board).
        Compiled only when an approved net class gives a ``voltage_v``. Functional spacing
        only, not safety creepage or clearance. Emitted before the class rules: a net class ``clearance_mm``
        is later and so wins for its nets."""
        if not any(_num(e.get("voltage_v")) is not None for e in self.approved("net_classes")):
            return  # opt in with at least one approved net class voltage
        facts: Mapping[str, Any] = {}
        if self.board is not None:
            facts = extract_facts(self.board, None, self.intent, {})
        volts = ipc2221.net_voltages(self.intent, facts)
        known = self.net_names()
        groups: dict[float, list[str]] = {}
        for net in sorted(volts):
            if known is not None and net not in known:
                continue
            if not self.usable_net("hv_space", net):
                continue
            groups.setdefault(round(volts[net], 6), []).append(net)
        if len(groups) < 2:
            return
        fab = self.fab_min_nm.get("clearance", 0)
        n_layers = len(self.board.stackup.copper_layers) if self.board is not None else 0
        has_inner = self.board is None or n_layers > 2
        coating = self._hv_coating()
        outer = ipc2221.table_for(True, coating)
        inner = ipc2221.table_for(False, coating)
        emitted = 0
        order = sorted(groups)
        for i, va in enumerate(order):
            for vb in order[i + 1 :]:
                dv = abs(va - vb)
                need_out = ipc2221.spacing_nm(outer, dv)
                need_in = ipc2221.spacing_nm(inner, dv)
                cond = f"{_group(groups[va], 'A')} && {_group(groups[vb], 'B')}"
                base = f"copperlint_hv_{_volt_slug(va)}_{_volt_slug(vb)}"
                origin = f"hv_space/{inner.name}+{outer.name}"
                specs: list[tuple[str, str | None, int]] = []
                if not has_inner or need_in == need_out:
                    specs.append((base, None, need_out))
                else:
                    specs.append((f"{base}_outer", "outer", need_out))
                    specs.append((f"{base}_inner", "inner", need_in))
                for rname, layer, nm in specs:
                    if nm <= fab:
                        continue
                    emitted += 1
                    self.add(
                        rname,
                        origin,
                        _rule_text(rname, f"clearance (min {fmt_mm(nm)})", condition=cond, layer=layer),
                    )
        if emitted:
            self.notes.append(
                f"hv_space: {emitted} IPC-2221B voltage spacing rule(s); functional spacing, "
                "not safety creepage or clearance"
            )

    # ---- intent: keep-outs
    def keepout_rules(self) -> None:
        """``keepouts`` become ``disallow`` rules over a board rule area or a part's courtyard. A rule whose
        area is not on the board is not emitted: KiCad does not reject it but never judges it,
        so the compiler needs the board to confirm the name."""
        for e in self.approved("keepouts"):
            eid = str(e.get("id"))
            origin = f"keepouts/{eid}"
            forbid = [f for f in _FORBID_ORDER if f in {str(x) for x in e.get("forbid") or ()}]
            if not forbid:
                self.skip(origin, "nothing to forbid")
                continue
            cond = self.keepout_area(origin, e, forbid)
            if cond is None:
                continue
            layers = sorted({str(x) for x in e.get("layers") or ()})
            known = None if self.board is None else set(self.board.stackup.copper_layers)
            if known is not None and any(x.endswith(".Cu") and x not in known for x in layers):
                self.skip(origin, "a named copper layer is not on the board")
                continue
            # KiCad judges ``disallow`` per item: a rule that matches an item shadows later ``disallow`` rules
            # for it, so the condition names the forbidden item types: a rule over a whole area must not
            # match the footprints it does not forbid (the canary and the user's own rules would go quiet).
            types = " || ".join(f"A.Type == '{_ITEM_TYPE[f]}'" for f in forbid)
            cond = f"({types}) && {cond}" if len(forbid) > 1 else f"{types} && {cond}"
            for layer in layers or [None]:
                suffix = "" if layer is None else "_" + _slug(layer)
                rname = f"copperlint_keepout_{_slug(eid)}{suffix}"
                self.add(
                    rname,
                    origin,
                    _rule_text(
                        rname,
                        "disallow " + " ".join(forbid),
                        condition=cond,
                        layer=None if layer is None else f'"{layer}"',
                    ),
                )

    def keepout_area(self, origin: str, e: Mapping[str, Any], forbid: list[str]) -> str | None:
        area, part = e.get("rule_area"), e.get("courtyard_of")
        if isinstance(area, str):
            if _BAD_NET_CHARS.search(area):
                self.skip(origin, f"rule area name {area!r} has a character a rule condition cannot carry")
                return None
            if self.board is None:
                self.skip(origin, "no board given to confirm the rule area exists")
                return None
            if area not in {a.name for a in self.board.rule_areas}:
                self.skip(origin, f"the board has no rule area named {area!r}")
                return None
            return f"A.intersectsArea('{area}')"
        if isinstance(part, str):
            if {"pad", "footprint"} & set(forbid):
                self.skip(origin, "the courtyard holds the part's own pads and body: only track, via, zone")
                return None
            if self.board is None:
                self.skip(origin, "no board given to resolve the part")
                return None
            row = resolve_token(self.board, self.intent, part)
            if row is None:
                self.skip(origin, f"part {part!r} is not on the board")
                return None
            ref = self.board.footprints[row].ref
            if _BAD_NET_CHARS.search(ref):
                self.skip(origin, f"reference {ref!r} has a character a rule condition cannot carry")
                return None
            return f"A.intersectsCourtyard('{ref}')"
        self.skip(origin, "neither rule_area nor courtyard_of")
        return None

    # ---- intent: pairs and matched groups
    def pair_rules(self) -> None:
        for e in self.approved("diff_pairs"):
            eid = str(e.get("id"))
            origin = f"diff_pairs/{eid}"
            p, n = str(e.get("p")), str(e.get("n"))
            if not (self.usable_net(origin, p) and self.usable_net(origin, n)):
                continue
            slug = _slug(eid)
            skew = _num(e.get("max_skew_mm"))
            if skew is not None:
                rname = f"copperlint_pair_{slug}_skew"
                self.add(
                    rname,
                    origin,
                    _rule_text(
                        rname,
                        f"skew (max {fmt_mm(mm_to_nm(Decimal(str(skew))))})",
                        condition=_net_condition([p, n]),
                    ),
                )
            gap, unc = _num(e.get("gap_mm")), _num(e.get("max_uncoupled_mm"))
            if gap is None and unc is None:
                continue
            base = pair_base(p, n)
            if base is None:
                self.skip(origin, f"{p} / {n} is not a pair name KiCad recognises: no gap or uncoupled rule")
                continue
            cond = f"A.inDiffPair('{base}')"
            if gap is not None:
                g = Decimal(str(gap))
                lo, hi = mm_to_nm(g * GAP_MIN_RATIO), mm_to_nm(g * GAP_MAX_RATIO)
                rname = f"copperlint_pair_{slug}_gap"
                self.add(
                    rname,
                    origin,
                    _rule_text(rname, f"diff_pair_gap (min {fmt_mm(lo)}) (max {fmt_mm(hi)})", condition=cond),
                )
            if unc is not None:
                rname = f"copperlint_pair_{slug}_uncoupled"
                self.add(
                    rname,
                    origin,
                    _rule_text(
                        rname,
                        f"diff_pair_uncoupled (max {fmt_mm(mm_to_nm(Decimal(str(unc))))})",
                        condition=cond,
                    ),
                )

    def group_rules(self) -> None:
        known = self.net_names()
        for e in self.approved("matched_groups"):
            eid = str(e.get("id"))
            origin = f"matched_groups/{eid}"
            slug = _slug(eid)
            plain: list[str] = []
            chains = False
            for item in (str(x) for x in e.get("nets") or ()):
                if known is not None and item not in known and "+" in item:
                    parts = [x for x in item.split("+") if x]
                    if len(parts) > 1 and all(x in known for x in parts):
                        chains = True
                        continue
                if self.usable_net(origin, item):
                    plain.append(item)
            if chains:
                self.skip(origin, "series chains A+B cannot be summed by KiCad: chain members left out")
            skew, length = _num(e.get("max_skew_mm")), _num(e.get("max_length_mm"))
            if skew is not None:
                if chains or len(plain) < 2:
                    self.skip(origin, "skew needs two or more plain nets: no skew rule")
                else:
                    rname = f"copperlint_group_{slug}_skew"
                    self.add(
                        rname,
                        origin,
                        _rule_text(
                            rname,
                            f"skew (max {fmt_mm(mm_to_nm(Decimal(str(skew))))})",
                            condition=_net_condition(sorted(plain)),
                        ),
                    )
            if length is not None and plain:
                rname = f"copperlint_group_{slug}_length"
                self.add(
                    rname,
                    origin,
                    _rule_text(
                        rname,
                        f"length (max {fmt_mm(mm_to_nm(Decimal(str(length))))})",
                        condition=_net_condition(sorted(plain)),
                    ),
                )

    # ---- everything else the intent holds
    def unmapped(self) -> None:
        for section in ("anchors", "groups", "partitions", "proximity_rules", "hot_loops", "kelvin"):
            n = len(self.approved(section))
            if n:
                self.skip(section, f"{n} approved entries: no KiCad DRC equivalent")
        for section in (
            "thermal_pairs",
            "locks",
            "filters",
            "symmetric_pairs",
            "guards",
            "sensor_chains",
            "regulators",
            "power_stages",
            "clocks",
            "analog_channels",
            "ac_couplings",
            "supply_chains",
            "ldos",
            "decap_requirements",
            "layout_patterns",
        ):
            n = len(self.approved(section))
            if n:
                self.skip(section, f"{n} approved entries: no KiCad DRC equivalent")
        board = self.intent.get("board")
        if isinstance(board, Mapping) and board.get("status") == "approved" and board.get("height_zones"):  # pyright: ignore[reportUnknownMemberType]
            self.skip("board.height_zones", "KiCad has no height constraint (verified: rejected by 10.0.4)")


_FORBID_ORDER: Final = ("track", "via", "zone", "pad", "footprint")
_ITEM_TYPE: Final = {"track": "Track", "via": "Via", "zone": "Zone", "pad": "Pad", "footprint": "Footprint"}


_FAB_SPECS: Final[tuple[tuple[str, str, tuple[str, ...], str | None], ...]] = (
    ("track_width", "track_width", ("min_track_width_{oz}oz", "min_track_width"), None),
    ("clearance", "clearance", ("min_clearance_{oz}oz", "min_clearance"), None),
    (
        "pad_clearance",
        "clearance",
        ("min_smd_pad_clearance",),
        "A.Type == 'Pad' && B.Type == 'Pad'",
    ),
    ("via_diameter", "via_diameter", ("min_via_diameter",), "A.Type == 'Via'"),
    ("hole_size", "hole_size", ("min_drill_diameter",), None),
    ("via_drill", "hole_size", ("min_via_drill",), "A.Type == 'Via'"),
    (
        "npth_hole",
        "hole_size",
        ("min_npth_hole",),
        "A.Type == 'Pad' && A.Pad_Type == 'NPTH, mechanical'",
    ),
    ("annular", "annular_width", ("min_annular_ring_{oz}oz", "min_annular_ring"), None),
    (
        "via_annular",
        "annular_width",
        ("min_annular_ring_via_{oz}oz",),
        "A.Type == 'Via'",
    ),
    (
        "pad_annular",
        "annular_width",
        ("min_annular_ring_component_{oz}oz",),
        "A.Type == 'Pad'",
    ),
    ("hole_to_hole", "hole_to_hole", ("min_pad_hole_to_hole", "min_hole_to_hole_component"), None),
    (
        "via_hole_to_hole",
        "hole_to_hole",
        ("min_via_hole_to_hole", "min_hole_to_hole_via"),
        "A.Type == 'Via' && B.Type == 'Via'",
    ),
    (
        "via_hole_to_track",
        "hole_clearance",
        ("min_via_hole_to_track",),
        "A.Type == 'Via' && B.Type == 'Track'",
    ),
    (
        "pth_to_track",
        "hole_clearance",
        ("min_pth_to_track",),
        "A.Type == 'Pad' && A.Pad_Type == 'Through-hole' && B.Type == 'Track'",
    ),
    (
        "npth_to_track",
        "hole_clearance",
        ("min_npth_to_track",),
        "A.Type == 'Pad' && A.Pad_Type == 'NPTH, mechanical' && B.Type == 'Track'",
    ),
    ("edge_clearance", "edge_clearance", ("edge_clearance",), None),
    ("silk_text_height", "text_height", ("min_silk_text_height",), _SILK),
    ("silk_text_thickness", "text_thickness", ("min_silk_line_width",), _SILK),
)
"""``(rule name part, constraint, fab keys tried in order, condition)``. Order matters: KiCad uses the last
matching rule per constraint type, so a general rule precedes the specific ones that refine it."""


_COMPLEMENT: Final = {"+": "-", "P": "N", "-": "+", "N": "P"}


def _split_dp(name: str) -> tuple[str, str, str] | None:
    """``(base, suffix char, tail)`` the way KiCad reads a pair net name: trailing digits and underscores
    are skipped, then one of ``+ - P N`` (upper case) must follow; the base is what precedes that char."""
    i = len(name) - 1
    while i >= 0 and (name[i].isdigit() or name[i] == "_"):
        i -= 1
    if i < 1 or name[i] not in _COMPLEMENT:
        return None
    return name[:i], name[i], name[i + 1 :]


def pair_base(p: str, n: str) -> str | None:
    """The pair name KiCad derives from two net names (for ``A.inDiffPair('<base>')``), or None.

    Verified with kicad-cli 10.0.4: ``/CAN+`` + ``/CAN-`` give ``/CAN``; ``/CAN_P`` + ``/CAN_N`` give
    ``/CAN_``; ``/CAN1+`` + ``/CAN1-`` give ``/CAN1``; lower case ``p`` / ``n`` and ``H`` / ``L`` are
    not pairs.
    """
    sp, sn = _split_dp(p), _split_dp(n)
    if sp is None or sn is None:
        return None
    if sp[1] in "-N":
        sp, sn = sn, sp
    if sp[1] not in "+P" or sp[0] != sn[0] or sp[2] != sn[2] or _COMPLEMENT[sp[1]] != sn[1]:
        return None
    return sp[0]


def compile_dru(
    intent: Mapping[str, Any],
    fab: Mapping[str, Any] | None,
    board: BoardStatic | None = None,
    options: DruOptions | None = None,
) -> DruResult:
    """Compile approved ``intent`` and ``fab`` into the managed block."""
    b = _Builder(intent, fab or {}, board, options or DruOptions())
    b.fab_rules()
    b.hv_rules()
    b.class_rules()
    b.width_rules()
    b.pair_rules()
    b.group_rules()
    b.keepout_rules()
    b.unmapped()
    b.rules = _ordered(b.rules)
    body = _body(b)
    return DruResult(
        block=wrap_block(body),
        rules=tuple(b.rules),
        skipped=tuple(b.skipped),
        notes=tuple(b.notes),
        ignored=tuple(sorted(set(b.ignored))),
    )


_MAX_RE: Final = re.compile(r"constraint (skew|length|diff_pair_uncoupled) \(max ([0-9.]+)mm\)")


def _ordered(rules: list[DruRule]) -> list[DruRule]:
    """Fab rules first; among intent rules the looser upper limits come before the stricter ones, because
    KiCad applies only the last rule that matches an item, so the strictest of overlapping limits wins."""

    def key(r: DruRule) -> tuple[int, float]:
        if r.origin.startswith("fab:"):
            return (0, 0.0)
        m = _MAX_RE.search(r.text)
        if m is None:
            return (1, 0.0)
        return (2, -float(m.group(2)))

    return sorted(rules, key=key)  # sorted() is stable: equal keys keep their order


def _body(b: _Builder) -> str:
    lines = [
        "# generated by copperlint from approved design intent and the fab profile "
        f"{_comment(str(b.fab.get('name', 'none')))}; change the intent, not this block",
    ]
    for r in b.rules:
        lines.append(f"# {r.name}: {_comment(r.origin)}")
        lines.append(r.text)
    return "\n".join(lines) + "\n"


def _comment(text: str) -> str:
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in text)


# --------------------------------------------------------------------------- the managed block in a file


def body_hash(body: str) -> str:
    return hashlib.sha256(body.replace("\r\n", "\n").encode("utf-8")).hexdigest()[:16]


def wrap_block(body: str) -> str:
    """``body`` between the marker lines (LF)."""
    return f"{BEGIN_PREFIX} {BLOCK_VERSION} body-sha256={body_hash(body)}\n{body}{END_LINE}\n"


_BEGIN_RE: Final = re.compile(r"^# copperlint:begin(?P<rest>[^\r\n]*)(?:\r?\n|\Z)", re.MULTILINE)
_END_RE: Final = re.compile(r"^# copperlint:end[ \t]*(?:\r?\n|\Z)", re.MULTILINE)
_HASH_RE: Final = re.compile(r"body-sha256=([0-9a-f]{16})")
_VERSION_RE: Final = re.compile(r"^[ \t]*\(version[ \t]+1[ \t]*\)[ \t]*(?:\r?\n|\Z)", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class Region:
    start: int
    end: int
    """The managed region ``text[start:end]``: begin line through end line, including its newline."""
    body: str
    marker_hash: str | None

    @property
    def edited(self) -> bool:
        return self.marker_hash is not None and body_hash(self.body) != self.marker_hash


def find_block(text: str) -> Region | None:
    """The managed region of ``text``, None when it has none. Raises ``DruError`` for broken markers."""
    begins = list(_BEGIN_RE.finditer(text))
    ends = list(_END_RE.finditer(text))
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1:
        raise DruError(
            f"expected one copperlint begin and one end marker, found {len(begins)} and {len(ends)}; "
            "fix the file by hand"
        )
    b, e = begins[0], ends[0]
    if e.start() < b.end():
        raise DruError("the copperlint end marker comes before the begin marker; fix the file by hand")
    m = _HASH_RE.search(b.group("rest"))
    return Region(b.start(), e.end(), text[b.end() : e.start()], m.group(1) if m else None)


def remove_block(text: str) -> str:
    """``text`` without its managed region (the inverse of ``merge_block`` on a file without one)."""
    r = find_block(text)
    return text if r is None else text[: r.start] + text[r.end :]


def merge_block(existing: str | None, block: str, *, force: bool = False) -> str:
    """The rules file with ``block`` in it: replaced between the markers, else inserted after ``(version 1)``.

    ``existing`` None or empty gives a new file. Bytes outside the markers are copied unchanged; the new
    block takes the line ends of the existing file. A block whose body no longer matches its marker hash
    (edited by hand) is refused unless ``force``.
    """
    if existing is None or existing == "":
        return "(version 1)\n" + block
    eol = "\r\n" if "\r\n" in existing else "\n"
    new = block if eol == "\n" else block.replace("\n", eol)
    region = find_block(existing)
    if region is not None:
        if region.edited and not force:
            raise DruError(
                "the copperlint block was edited by hand (its hash no longer matches); "
                "use the force option to replace it"
            )
        return existing[: region.start] + new + existing[region.end :]
    lead = 0
    for line in existing.splitlines(keepends=True):
        s = line.strip()
        if s and not s.startswith("#"):
            break
        lead += len(line)
    m = _VERSION_RE.match(existing, lead)
    if m is None:
        raise DruError("the rules file does not start with (version 1); not touching it")
    head = existing[: m.end()]
    if not head.endswith("\n"):
        head += eol
    return head + new + existing[m.end() :]


def canary_rule() -> str:
    """A rule every board with a footprint violates: its violation proves the whole file was read."""
    return _rule_text(CANARY_NAME, "disallow footprint", condition="A.Type == 'Footprint'")


def with_canary(text: str) -> str:
    sep = "" if text.endswith("\n") or not text else "\n"
    return text + sep + canary_rule() + "\n"


def check_syntax(text: str) -> list[str]:
    """Structural problems of rules text KiCad would drop the file for: unbalanced brackets or quotes."""
    problems: list[str] = []
    depth = 0
    in_str = False
    for no, line in enumerate(text.splitlines(), 1):
        if not in_str and line.lstrip().startswith("#"):
            continue
        for ch in line:
            if ch == '"':
                in_str = not in_str
            elif not in_str and ch == "(":
                depth += 1
            elif not in_str and ch == ")":
                depth -= 1
                if depth < 0:
                    problems.append(f"line {no}: unmatched )")
                    depth = 0
        if in_str:
            problems.append(f"line {no}: string not closed")
            in_str = False
    if depth:
        problems.append("unclosed (")
    return problems
