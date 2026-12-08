"""Pin names and pin types of schematic symbols, for boards whose footprints carry none.

KiCad 6 and later write a pin function and pin type on every pad. A KiCad 4 / 5 board does not, so the
only place the pin names live is the schematic: the symbol cache library next to the legacy ``.sch``
(``<name>-cache.lib``) and the ``$Comp`` blocks that place the symbols. This module reads both, matches
each placed symbol to a footprint (the footprint's symbol path ends in the component time stamp, else the
reference designator when it is unique), and returns ``{footprint key: {pad number: (name, pin type)}}``.

KiCad 6 and later schematics carry the pin names inside the file (``lib_symbols``); a board of that age can
still lack them (the netlist was never updated), so the same lookup reads ``.kicad_sch`` files too.

Pure text in, dict out: no files, no network. Whatever cannot be matched is left out; nothing is guessed.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from copperlint.core.model import Footprint
from copperlint.io.kicad_file.sexpr import SExprError, arg, find, head, lists, parse

# legacy pin electrical type letter -> the KiCad 6 pin type word the board files use
_LEGACY_PIN_TYPE: Final = {
    "I": "input",
    "O": "output",
    "B": "bidirectional",
    "T": "tri_state",
    "P": "passive",
    "U": "unspecified",
    "W": "power_in",
    "w": "power_out",
    "C": "open_collector",
    "E": "open_emitter",
    "N": "no_connect",
}


@dataclass(frozen=True, slots=True)
class PinDef:
    name: str
    pin_type: str


@dataclass(frozen=True, slots=True)
class PlacedSymbol:
    ref: str
    lib_id: str
    stamp: str
    """Identity the footprint's symbol path ends with: the legacy component time stamp (8 hex digits, upper
    case, after ``U unit mm``), or the lower-case symbol uuid of a KiCad 6+ schematic."""


def parse_legacy_lib(text: str) -> dict[str, dict[str, PinDef]]:
    """Symbols of a KiCad 4 / 5 ``.lib`` file: ``{symbol name or alias: {pin number: PinDef}}``.

    Pins of every unit and body style are merged (pin numbers are unique across units); a pin with the
    name ``~`` (unnamed) is kept with an empty name, so its pin type survives. Overbar markers (``~``) are
    kept in the name, as in the file."""
    out: dict[str, dict[str, PinDef]] = {}
    names: list[str] = []
    pins: dict[str, PinDef] = {}
    in_draw = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("DEF "):
            parts = line.split()
            names = [parts[1].lstrip("~")] if len(parts) > 1 else []
            pins = {}
            in_draw = False
        elif line.startswith("ALIAS ") and names:
            names.extend(line.split()[1:])
        elif line == "DRAW":
            in_draw = True
        elif line == "ENDDRAW":
            in_draw = False
        elif line == "ENDDEF":
            for n in names:
                out[n] = dict(pins)
            names = []
        elif in_draw and line.startswith("X "):
            f = line.split()
            # X name number x y length orientation sizeNum sizeName unit convert type [shape]
            if len(f) < 12:
                continue
            name, number, etype = f[1], f[2], f[11]
            if number in pins:
                continue
            pins[number] = PinDef("" if name == "~" else name, _LEGACY_PIN_TYPE.get(etype, "unspecified"))
    return out


_COMP_RE = re.compile(r"^\$Comp\s*$", re.M)
_L_RE = re.compile(r"^L\s+(\S+)\s+(\S+)\s*$", re.M)
_U_RE = re.compile(r"^U\s+\d+\s+\d+\s+([0-9A-Fa-f]+)\s*$", re.M)
_REF_FIELD_RE = re.compile(r'^F\s+0\s+"([^"]*)"', re.M)


def parse_legacy_sch(text: str) -> list[PlacedSymbol]:
    """Placed symbols of a KiCad 4 / 5 ``.sch``: reference, library id, component time stamp.

    The reference is the ``F 0`` field (the ``L`` line carries the same text but may hold a ``#PWR`` style
    name). Power symbols (references starting with ``#``) are left out."""
    out: list[PlacedSymbol] = []
    for block in text.split("$Comp")[1:]:
        block = block.split("$EndComp", 1)[0]
        lm, um = _L_RE.search(block), _U_RE.search(block)
        fm = _REF_FIELD_RE.search(block)
        if lm is None or um is None:
            continue
        ref = fm.group(1) if fm else lm.group(2)
        if ref.startswith("#") or "?" in ref:
            continue
        out.append(PlacedSymbol(ref, lm.group(1), um.group(1).upper().zfill(8)))
    return out


def parse_new_sch(text: str) -> tuple[dict[str, dict[str, PinDef]], list[PlacedSymbol]]:
    """``(lib_symbols pin tables, placed symbols)`` of a KiCad 6+ ``.kicad_sch``.

    Pin tables are keyed by the library id (``Lib:Name``); a derived symbol (``extends``) takes the pins of
    its base. Placed symbols are keyed by their uuid (the last element of the footprint's symbol path)."""
    try:
        root = parse(text)
    except SExprError:
        return {}, []
    if head(root) != "kicad_sch":
        return {}, []
    libs: dict[str, dict[str, PinDef]] = {}
    extends: dict[str, str] = {}
    for libsec in lists(root, "lib_symbols"):
        for sym in lists(libsec, "symbol"):
            lib_id = str(arg(sym) or "")
            pins: dict[str, PinDef] = {}
            for unit in [sym, *lists(sym, "symbol")]:
                for pin in lists(unit, "pin"):
                    number = str(arg(find(pin, "number")) or "")
                    name = str(arg(find(pin, "name")) or "")
                    if number and name and number not in pins:
                        pins[number] = PinDef(
                            "" if name == "~" else name, str(pin[1]) if len(pin) > 1 else "unspecified"
                        )
            libs[lib_id] = pins
            base = find(sym, "extends")
            if base is not None:
                extends[lib_id] = str(arg(base) or "")
    for lib_id, base_name in sorted(extends.items()):
        if not libs[lib_id]:
            prefix = lib_id.split(":", 1)[0] + ":" if ":" in lib_id else ""
            libs[lib_id] = dict(libs.get(prefix + base_name, libs.get(base_name, {})))
    placed: list[PlacedSymbol] = []
    for sym in lists(root, "symbol"):
        lib_id = str(arg(find(sym, "lib_name")) or arg(find(sym, "lib_id")) or "")
        uuid = str(arg(find(sym, "uuid")) or "").lower()
        ref = ""
        for prop in lists(sym, "property"):
            if len(prop) >= 3 and prop[1] == "Reference" and isinstance(prop[2], str):
                ref = prop[2]
        if lib_id and uuid and ref and not ref.startswith("#") and "?" not in ref:
            placed.append(PlacedSymbol(ref, lib_id, uuid))
    return libs, placed


def _stamp_keys(path: str | None) -> list[str]:
    """Identities of a footprint symbol path's last element: the uuid, and the legacy time stamp
    (``/0000...-0000607b0bcd`` -> ``607B0BCD``)."""
    if not path:
        return []
    last = path.rstrip("/").rsplit("/", 1)[-1]
    keys = [last.lower()]
    tail = last.rsplit("-", 1)[-1]
    if len(tail) == 12 and tail.startswith("0000"):
        tail = tail[4:]
    if re.fullmatch(r"[0-9A-Fa-f]{8}", tail):
        keys.append(tail.upper())
    return keys


def _lib_lookup(libs: Mapping[str, Mapping[str, PinDef]], lib_id: str) -> Mapping[str, PinDef] | None:
    """The cache library stores ``lib:name`` as ``lib_name``; plain names stay as they are."""
    for cand in (lib_id.replace(":", "_"), lib_id, lib_id.split(":", 1)[-1]):
        if cand in libs:
            return libs[cand]
    return None


def schematic_pin_names(
    footprints: Sequence[Footprint],
    sch_texts: Mapping[str, str],
    lib_texts: Mapping[str, str],
) -> dict[str, dict[str, PinDef]]:
    """``{footprint key: {pad number: PinDef}}`` for every footprint matched to a placed symbol.

    ``sch_texts``: schematic files, legacy ``.sch`` or ``.kicad_sch`` (told apart by the text); ``lib_texts``:
    ``.lib`` files (the cache library of the project, or any other symbol library). Footprints without a
    match get no entry."""
    libs: dict[str, dict[str, PinDef]] = {}
    for _name, text in sorted(lib_texts.items()):
        for k, v in parse_legacy_lib(text).items():
            libs.setdefault(k, v)
    placed: list[PlacedSymbol] = []
    for _name, text in sorted(sch_texts.items()):
        if text.lstrip().startswith("(kicad_sch"):
            new_libs, new_placed = parse_new_sch(text)
            for k, v in new_libs.items():
                libs.setdefault(k, v)
            placed.extend(new_placed)
        else:
            placed.extend(parse_legacy_sch(text))
    by_stamp: dict[str, list[PlacedSymbol]] = {}
    by_ref: dict[str, list[PlacedSymbol]] = {}
    for s in placed:
        by_stamp.setdefault(s.stamp, []).append(s)
        by_ref.setdefault(s.ref, []).append(s)
    out: dict[str, dict[str, PinDef]] = {}
    for fp in footprints:
        cands: list[PlacedSymbol] = []
        for key in _stamp_keys(fp.symbol_path):
            cands = by_stamp.get(key, [])
            if cands:
                break
        if len({(c.lib_id) for c in cands}) != 1:
            cands = by_ref.get(fp.ref, [])
        if len({c.lib_id for c in cands}) != 1:
            continue
        pins = _lib_lookup(libs, cands[0].lib_id)
        if pins:
            out[fp.key] = dict(pins)
    return out
