"""Compact read views for the agent tools: sheet names, short ids, pins of a part, parts of a net.

Pure functions of the static board (and the facts); they never write and never reach the network. The
tools page and size-fit what these return.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from copperlint.core.model import BoardStatic, Footprint

JsonDict = dict[str, Any]
SHORT_LEN: Final = 8
SHEET_LABEL: Final = re.compile(r"^sheet ([0-9a-f]{8})$")
MEMBER_REFS: Final = 12
"""Refs listed per plan or proposal row; ``members_more`` counts the rest."""


def short_id(key: str) -> str:
    """A short handle of a component id: the first characters of the last symbol-path segment (or of the
    footprint uuid for a board-only part). Not unique by contract and never accepted back as an id."""
    tail = key.rsplit("/", 1)[-1]
    return tail.removeprefix("fp:")[:SHORT_LEN]


def sheet_path(fp: Footprint) -> str:
    """The schematic sheet of a part: its symbol path without the last segment; ``""`` for the root sheet
    and for board-only parts."""
    return (fp.symbol_path or "").rsplit("/", 1)[0]


def _clean_name(raw: str | None) -> str:
    """A sheet's name without the path slashes around it (``/CH1/Logic/`` -> ``CH1/Logic``); the root sheet,
    named ``/``, is ``root``."""
    name = (raw or "").strip()
    return name.strip("/") or ("root" if name else "")


def sheet_names(static: BoardStatic) -> dict[str, str]:
    """``sheet path -> sheet name`` (the parts' ``Sheetname`` property; the first non-empty one wins)."""
    out: dict[str, str] = {}
    for fp in static.footprints:
        name = _clean_name(fp.field("Sheetname"))
        if name and not out.get(sheet_path(fp)):
            out[sheet_path(fp)] = name
    return out


def sheet_rows(static: BoardStatic) -> list[JsonDict]:
    """One row per sheet: its name, file, the first characters of its id (the plan labels a block
    ``sheet <id>`` by these), the full path and the part count. Sorted by path."""
    rows: dict[str, JsonDict] = {}
    for fp in static.footprints:
        p = sheet_path(fp)
        r = rows.setdefault(p, {"path": p, "name": "", "file": "", "parts": 0})
        r["parts"] += 1
        r["name"] = r["name"] or _clean_name(fp.field("Sheetname"))
        r["file"] = r["file"] or (fp.field("Sheetfile") or "").strip()
    out: list[JsonDict] = []
    for p in sorted(rows):
        r = rows[p]
        r["id"] = short_id(p) if p else ""
        out.append({k: r[k] for k in ("id", "name", "file", "parts", "path")})
    return out


def sheet_label_names(static: BoardStatic) -> dict[str, str]:
    """``uuid8 -> sheet name`` for relabelling the plan's ``sheet <uuid8>`` blocks."""
    out: dict[str, str] = {}
    for p, name in sheet_names(static).items():
        if p:
            out.setdefault(short_id(p), name)
    return out


def display_label(label: str, names: Mapping[str, str]) -> str:
    """``sheet 3eb74e5f`` becomes ``sheet <name>`` when the sheet's name is known."""
    m = SHEET_LABEL.match(label)
    if m is None:
        return label
    name = names.get(m.group(1))
    return f"sheet {name}" if name else label


def sheet_name_of(label: str, names: Mapping[str, str]) -> str | None:
    m = SHEET_LABEL.match(label)
    return names.get(m.group(1)) if m else None


def find_part(static: BoardStatic, token: str) -> list[Footprint]:
    """Parts whose id (symbol path or ``fp:<uuid>``) or reference is ``token``; ids first."""
    by_id = [fp for fp in static.footprints if fp.key == token]
    return by_id or [fp for fp in static.footprints if fp.ref == token]


def net_kinds(facts: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in facts.get("nets", ()) or ():
        if isinstance(n, Mapping):
            out[str(n.get("name"))] = str(n.get("kind"))  # pyright: ignore[reportUnknownArgumentType]
    return out


def _pad_sort(num: str) -> tuple[int, int, str]:
    m = re.match(r"^(\D*)(\d+)(.*)$", num)
    if m is None:
        return (1, 0, num)
    return (0, int(m.group(2)), m.group(1) + m.group(3))


def pin_rows(fp: Footprint, kinds: Mapping[str, str]) -> list[JsonDict]:
    """The pins of a part: number, name, electrical type and net (``kind`` only for power and ground).
    Pads without a number (mechanical) are left out."""
    out: list[JsonDict] = []
    for p in sorted((p for p in fp.pads if p.number), key=lambda p: (_pad_sort(p.number), p.number)):
        row: JsonDict = {"pad": p.number}
        if p.pinfunction:
            row["name"] = p.pinfunction
        if p.pintype:
            row["type"] = p.pintype
        row["net"] = p.net
        k = kinds.get(p.net or "")
        if k in ("power", "ground"):
            row["kind"] = k
        out.append(row)
    return out


def net_rows(static: BoardStatic, net: str) -> list[JsonDict]:
    """The pins on a net: part ref, pad, pin name and type. Sorted by reference, then pad."""
    out: list[JsonDict] = []
    for fp in static.footprints:
        for p in fp.pads:
            if p.net == net and p.number:
                row: JsonDict = {"ref": fp.ref, "pad": p.number}
                if p.pinfunction:
                    row["name"] = p.pinfunction
                if p.pintype:
                    row["type"] = p.pintype
                out.append(row)
    out.sort(key=lambda r: (_ref_key(r["ref"]), _pad_sort(r["pad"]), r["pad"]))
    return out


def _ref_key(ref: str) -> tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]*)(\d+)(.*)$", ref)
    if m is None:
        return (ref, 0, "")
    return (m.group(1), int(m.group(2)), m.group(3))


def refs_of(static: BoardStatic, rows: Sequence[int]) -> list[str]:
    return [static.footprints[r].ref for r in rows]


# ---- compact fact rows ---------------------------------------------------------------------------------

PINS_SHOWN: Final = 10
"""Pins listed per decoupling candidate; ``pins_n`` counts all of them."""


def _ref_of(c: Any) -> str:
    return str(c.get("ref", "")) if isinstance(c, Mapping) else str(c)  # pyright: ignore[reportUnknownMemberType]


def _pin(p: Any) -> str:
    return f"{p.get('ref', '')}.{p.get('pad', '')}" if isinstance(p, Mapping) else str(p)  # pyright: ignore[reportUnknownMemberType]


def _drop(d: Mapping[str, Any], *keys: str) -> JsonDict:
    return {k: v for k, v in d.items() if k not in keys}


def fact_compactor(static: BoardStatic | None) -> Any:
    """A function ``(kind, data) -> compact data`` for ``get_facts``: refs and short ids instead of symbol
    paths, pins as ``U1.8``, no evidence text and no duplicate heights. Unknown shapes pass unchanged."""
    sheets = sheet_names(static) if static is not None else {}
    sheet_of = {fp.key: sheet_names_of(fp, sheets) for fp in static.footprints} if static is not None else {}

    def components(d: Mapping[str, Any]) -> JsonDict:
        out: JsonDict = {"ref": d.get("ref")}
        if d.get("id"):
            out["sid"] = short_id(str(d["id"]))
        for key in ("value", "mpn", "package_class", "role"):
            if d.get(key):
                out[key] = d[key]
        if d.get("lib_id"):
            out["fp"] = str(d["lib_id"]).split(":", 1)[-1]
        name = sheet_of.get(str(d.get("id")))
        if name:
            out["sheet"] = name
        return out

    def nets(d: Mapping[str, Any]) -> JsonDict:
        out = _drop(d, "evidence", "has_zone", "plane_net")
        if d.get("plane_net"):
            out["plane"] = True
        return out

    def decaps(d: Mapping[str, Any]) -> JsonDict:
        pins = [_pin(p) for p in d.get("pins", ())]
        out: JsonDict = {"cap": _ref_of(d.get("component")), "class": d.get("class"), "nets": d.get("nets")}
        if "value_f" in d:
            out["value_f"] = d["value_f"]
        out["pins"] = pins[:PINS_SHOWN]
        if len(pins) > PINS_SHOWN:
            out["pins_n"] = len(pins)
        return out

    def serves(d: Mapping[str, Any]) -> JsonDict:
        out = _drop(d, "cap_id", "ic_id", "net_ics")
        out["basis"] = "placement"
        if d.get("net_ics"):
            out["net_ics"] = list(d["net_ics"])[:6]
        return out

    def crystals(d: Mapping[str, Any]) -> JsonDict:
        return {
            "ref": _ref_of(d.get("component")),
            "load_caps": [_ref_of(c) for c in d.get("load_caps", ())],
            "clock_pins": [_pin(p) for p in d.get("clock_pins", ())],
            "evidence": d.get("evidence"),
        }

    def with_ref(d: Mapping[str, Any]) -> JsonDict:
        out = _drop(d, "component")
        if "component" in d:
            out = {"ref": _ref_of(d["component"]), **out}
        return out

    table: dict[str, Any] = {
        "components": components,
        "nets": nets,
        "decap_candidates": decaps,
        "decap_serves": serves,
        "crystals": crystals,
        "connectors": with_ref,
        "unknowns": with_ref,
    }

    def compact(kind: str, data: Any) -> Any:
        fn = table.get(kind)
        if fn is None or not isinstance(data, Mapping):
            return data
        try:
            return fn(data)
        except (AttributeError, KeyError, TypeError):  # a shape this view does not know: leave it as it is
            return data

    return compact


def sheet_names_of(fp: Footprint, names: Mapping[str, str]) -> str:
    return names.get(sheet_path(fp), "")


# ---- board digest ----------------------------------------------------------------------------------------


def sheet_tree(static: BoardStatic) -> list[JsonDict]:
    """The sheets as a tree: ``{id, name, parent (id), parts}``; the root sheet has id ``root``."""
    rows = {r["path"]: r for r in sheet_rows(static)}
    out: list[JsonDict] = []
    for path in sorted(rows):
        r = rows[path]
        parent = path.rsplit("/", 1)[0] if path else None
        row: JsonDict = {"id": r["id"] or "root", "name": r["name"], "parts": r["parts"]}
        if path:
            pr = rows.get(parent or "")
            row["parent"] = (pr["id"] or "root") if pr else "root"
        out.append(row)
    return out


def digest_rows(
    static: BoardStatic, facts: Mapping[str, Any], *, pins: bool = True, sheet: str | None = None,
    role: str | None = None, refs: Sequence[str] = (),
) -> list[JsonDict]:  # fmt: skip
    """One row per part, grouped by sheet then reference: ``{ref, sheet, value, mpn, pkg, role, pins}`` where
    ``pins`` is ``"1=GND 2=VCC"`` (``"8(AVDD)=+5V"`` with the pin name for parts that have more than two
    pins). Only what the board and the facts say."""
    names = sheet_names(static)
    comp = {str(c.get("id")): c for c in facts.get("components", ()) if isinstance(c, Mapping)}  # pyright: ignore[reportUnknownVariableType,reportUnknownMemberType]
    wanted = set(refs)
    out: list[tuple[str, tuple[str, int, str], JsonDict]] = []
    for fp in static.footprints:
        sp = sheet_path(fp)
        name = names.get(sp, "")
        c = comp.get(fp.key, {})
        if wanted and fp.ref not in wanted:
            continue
        if sheet and sheet not in (name, short_id(sp) if sp else "root"):
            continue
        if role and c.get("role") != role:
            continue
        row: JsonDict = {"ref": fp.ref}
        if name:
            row["sheet"] = name
        for src, dst in (("value", "value"), ("mpn", "mpn"), ("package_class", "pkg"), ("role", "role")):
            if c.get(src):
                row[dst] = c[src]
        if pins:
            numbered = [p for p in fp.pads if p.number]
            named = len(numbered) > 2
            parts: list[str] = []
            for p in sorted(numbered, key=lambda p: (_pad_sort(p.number), p.number)):
                label = p.number + (f"({p.pinfunction})" if named and p.pinfunction else "")
                parts.append(f"{label}={p.net or ''}")
            row["pins"] = " ".join(parts)
        out.append((sp, _ref_key(fp.ref), row))
    out.sort(key=lambda t: (t[0], t[1]))
    return [t[2] for t in out]
