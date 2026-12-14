"""Label miner: recover the design intent a human already encoded in a public KiCad project.

Inputs are the board (read with ``io.kicad_file.reader``), optionally the project file (JSON), the custom
rules file, and the schematic sheet files. The output is one draft intent document (every entry
``status: proposed``, with a ``provenance.source`` naming where it came from) and a mining summary.

All inputs are untrusted text: they are parsed, never executed. The functions here take text and return
plain data; reading and writing files is the job of ``scripts/mine_labels.py``.

Fields the intent schema on main does not have yet are written under top-level ``x-`` extension keys
(``EXTENSION_KEYS``) so the document stays schema-valid; the summary lists which ones were used.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

import yaml

from copperlint.core.geometry import courtyards_on_board, outside_distance, point_in
from copperlint.core.model import Footprint, Outline, Polygon
from copperlint.io.kicad_file.project_exclusions import (
    exemption_entries,
    parse_exclusions,
    resolve_exclusions,
)
from copperlint.io.kicad_file.reader import ReadResult, parse_board
from copperlint.io.kicad_file.sexpr import SExprError, arg, find, head, lists, parse

MINER_VERSION = 1
MM = 1_000_000

EXTENSION_KEYS = {
    "x-notes": "free-text notes found on the board that name a design constraint",
    "x-label-miner": "miner version, inputs, coordinate frame",
}
"""Extension keys the miner may write, with what each holds."""

EDGE_BAND_NM = 1_500_000
"""A connector whose courtyard is closer to the outline than this counts as sitting on the edge."""
MIN_NOTE_LEN = 14
MAX_NOTES = 50
MIN_SHEET_GROUP = 3
MAX_SHEET_GROUP = 60
MIN_POWER_SEGMENTS = 3
POWER_WIDTH_MM = 0.4
"""Routed power nets at least this wide get a current hint."""
IPC_DELTA_T_C = 10

# --------------------------------------------------------------------------- name tables

_GROUND_RE = re.compile(r"^(?:[ADPSCE]?GND\w*|VSS\w*|GROUND\w*|0V)$", re.IGNORECASE)
_POWER_RE = re.compile(
    r"^(?:[+-]?\d+V\d*\w*|[+-]?V\d+\w*|\+?V(?:CC|DD|BUS|BAT|IN|OUT|SYS|REF|DDA|CCA|DDIO|CORE)\w*|\+\w*V\w*\d*)$",
    re.IGNORECASE,
)
_ANALOG_NET_RE = re.compile(
    r"^(?:AGND|AVCC|AVDD|AVSS|AREF|VDDA|VCCA|VSSA|VREFP|VREFN|ANA[_+-]\w+)$", re.IGNORECASE
)
_RF_NET_RE = re.compile(r"^(?:(?:RF|ANT|LNA|LO|IF)(?:[_0-9+-]\w*)?|\w+_(?:RF|ANT))$", re.IGNORECASE)

_HS_FAMILIES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "USB",
        "high_speed",
        re.compile(r"(?:^|[_-])USB\d*[_-]?(?:D[PMN+-]|D_[PN]|DATA\w*)|^D[+-]$", re.IGNORECASE),
    ),
    (
        "ETH",
        "high_speed",
        re.compile(r"^(?:ETH|RGMII|RMII|MDI|MII|PHY)\w*(?:TX|RX|TD|RD|CLK|D\d|[PN])", re.IGNORECASE),
    ),
    ("SDIO", "high_speed", re.compile(r"^(?:SDIO|SDMMC|SD)[_\d]*\w*(?:CLK|CMD|D\d)", re.IGNORECASE)),
    ("MEM", "high_speed", re.compile(r"QSPI|SDRAM|DDR|(?:^|_)DQS?\d|FSMC|FMC_", re.IGNORECASE)),
    (
        "SERDES",
        "high_speed",
        re.compile(r"MIPI|(?:^|_)(?:CSI|DSI)\d?|LVDS|HDMI|TMDS|PCIE|PCI_E|SATA|JESD", re.IGNORECASE),
    ),
    (
        "CLOCK",
        "clock",
        re.compile(
            r"(?:^|[_-])(?:X?CLK|CLOCK|SCK|SCLK|OSC\w*|XTAL\w*|XIN|XOUT|MCLK|BCLK|REFCLK)(?:$|[_\d-])",
            re.IGNORECASE,
        ),
    ),
)

_DIFF_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("_P", "_N"),
    ("+", "-"),
    ("_DP", "_DM"),
    ("_DP", "_DN"),
    ("DP", "DM"),
    ("_POS", "_NEG"),
    ("P", "N"),
)

_KIND_TOKENS: dict[str, frozenset[str]] = {
    "analog": frozenset(
        "analog analogue adc dac afe audio amp amplifier opamp preamp frontend sensing".split()
    ),
    "rf": frozenset("rf radio antenna lna synth vco transceiver".split()),
    "digital": frozenset("digital mcu cpu fpga logic memory ram processor mpu soc".split()),
    "power": frozenset(
        "power psu supply regulator regulators buck boost ldo charger battery pmic dcdc converter vreg".split()  # noqa: E501
    ),
}
_BOUNDARY_TOKENS = frozenset("adc dac isolator isolation optocoupler digital_isolator".split())
_BOUNDARY_VALUE_RE = re.compile(
    r"ADC|DAC|ISO\d|ADUM|SI86|ISO7|TLC|MCP3|MCP4|ADS1|AD7|AD5|PCM1", re.IGNORECASE
)

_CLASS_KIND_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ground", re.compile(r"gnd|ground", re.IGNORECASE)),
    ("high_current", re.compile(r"hi.?cur|high.?current|heavy|motor|power.?hi", re.IGNORECASE)),
    ("power", re.compile(r"power|pwr|vcc|vdd|supply|rail|batt", re.IGNORECASE)),
    (
        "high_speed",
        re.compile(
            r"(?:^|[^a-z])(?:hs|usb|ddr|eth|pcie|hdmi|mipi|lvds|sdio|qspi|diff|highspeed|high.?speed)",
            re.IGNORECASE,
        ),
    ),
    ("clock", re.compile(r"clk|clock", re.IGNORECASE)),
    ("analog", re.compile(r"analog|analogue|\bana\b|adc|sens", re.IGNORECASE)),
)
_MATCH_CLASS_RE = re.compile(r"match|length|skew|byte.?lane|ddr", re.IGNORECASE)
_NOTE_RE = re.compile(
    r"keep|match|impedance|ohm|\bdo not\b|must|critical|thermal|high.?speed|analog|isolat|away from|clearance|place",  # noqa: E501
    re.IGNORECASE,
)
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_PROJECT_UNITS_RE = re.compile(r"^\s*([-+]?\d*\.?\d+)\s*(mm|mil|in|inch)?\s*$", re.IGNORECASE)


# --------------------------------------------------------------------------- small helpers


def local_name(net: str) -> str:
    """Net name without its sheet prefix (``/Power/+3V3`` -> ``+3V3``)."""
    return net.rsplit("/", 1)[-1]


def _tokens(text: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [t for t in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if t]


def _mm(nm: float) -> float:
    return round(nm / MM, 6)


def _ipc_current_a(width_mm: float) -> float:
    """IPC-2221 external-layer estimate: 1 oz copper, ``IPC_DELTA_T_C`` rise."""
    area_mil2 = (width_mm / 0.0254) * 1.378
    return round(0.048 * IPC_DELTA_T_C**0.44 * area_mil2**0.725, 1)


def _parse_length_mm(text: str) -> float | None:
    m = _PROJECT_UNITS_RE.match(text)
    if not m:
        return None
    v = float(m.group(1))
    unit = (m.group(2) or "mm").lower()
    return round(v * {"mm": 1.0, "mil": 0.0254, "in": 25.4, "inch": 25.4}[unit], 6)


def _wildcard(pattern: str) -> re.Pattern[str]:
    out = []
    for ch in pattern:
        out.append(".*" if ch == "*" else "." if ch == "?" else re.escape(ch))
    return re.compile("^" + "".join(out) + "$")


class _Ids:
    """Unique entry ids matching the schema pattern."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    def make(self, prefix: str, name: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{prefix}_{name}").strip("_")
        if not base or not base[0].isalpha():
            base = "N" + base
        cand, i = base, 2
        while cand in self.used:
            cand = f"{base}_{i}"
            i += 1
        self.used.add(cand)
        return cand


def _prov(source: str, evidence: str) -> dict[str, str]:
    return {"by": "auto", "source": source, "evidence": evidence}


# --------------------------------------------------------------------------- project / rules / schematic parsing  # noqa: E501


@dataclass(frozen=True)
class NetClassDef:
    name: str
    track_width_mm: float | None = None
    diff_pair_width_mm: float | None = None
    diff_pair_gap_mm: float | None = None
    clearance_mm: float | None = None


@dataclass(frozen=True)
class ProjectNets:
    """Net classes and net-to-class assignments read from a ``.kicad_pro``."""

    classes: tuple[NetClassDef, ...] = ()
    patterns: tuple[tuple[str, str], ...] = ()
    """``(pattern, class)`` in file order."""
    assignments: tuple[tuple[str, tuple[str, ...]], ...] = ()
    """``(net, classes)`` from the older explicit assignment table."""

    def class_def(self, name: str) -> NetClassDef | None:
        for c in self.classes:
            if c.name == name:
                return c
        return None

    def classes_of(self, net: str) -> tuple[str, ...]:
        """All non-Default classes that apply to ``net`` (explicit assignment first, then patterns)."""
        found: list[str] = []
        for n, cls in self.assignments:
            if n == net:
                found.extend(c for c in cls if c != "Default")
        for pat, cls in self.patterns:
            if cls != "Default" and (fnmatchcase(net, pat) or _wildcard(pat).match(net)):
                found.append(cls)
        return tuple(dict.fromkeys(found))


def _f(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def parse_project(text: str) -> ProjectNets:
    """Read net classes from ``.kicad_pro`` JSON. Unknown or malformed parts are skipped."""
    try:
        doc = json.loads(text)
    except ValueError:
        return ProjectNets()
    settings = doc.get("net_settings") if isinstance(doc, dict) else None
    if not isinstance(settings, dict):
        return ProjectNets()
    classes: list[NetClassDef] = []
    for c in settings.get("classes") or []:
        if isinstance(c, dict) and isinstance(c.get("name"), str):
            classes.append(
                NetClassDef(
                    c["name"],
                    _f(c.get("track_width")),
                    _f(c.get("diff_pair_width")),
                    _f(c.get("diff_pair_gap")),
                    _f(c.get("clearance")),
                )
            )
    patterns = [
        (p["pattern"], p["netclass"])
        for p in settings.get("netclass_patterns") or []
        if isinstance(p, dict) and isinstance(p.get("pattern"), str) and isinstance(p.get("netclass"), str)
    ]
    assigns: list[tuple[str, tuple[str, ...]]] = []
    raw = settings.get("netclass_assignments")
    if isinstance(raw, dict):
        for net in sorted(raw):
            v = raw[net]
            names = v if isinstance(v, list) else str(v).split(",") if isinstance(v, str) else []
            assigns.append((str(net), tuple(str(x).strip() for x in names if str(x).strip())))
    return ProjectNets(tuple(classes), tuple(patterns), tuple(assigns))


@dataclass(frozen=True)
class DruRule:
    name: str
    condition: str
    constraints: tuple[tuple[str, dict[str, float]], ...]
    """``(kind, {min|opt|max: mm})``."""


def _strip_dru_comments(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


def _split_forms(text: str) -> list[str]:
    forms: list[str] = []
    depth = 0
    start = 0
    in_str = False
    i = 0
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 1
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                forms.append(text[start : i + 1])
        i += 1
    return forms


def parse_dru(text: str) -> list[DruRule]:
    """Rules of a ``.kicad_dru`` file (or custom rule text). Malformed rules are skipped."""
    rules: list[DruRule] = []
    for form in _split_forms(_strip_dru_comments(text)):
        try:
            node = parse(form)
        except SExprError:
            continue
        if head(node) != "rule":
            continue
        name = arg(node) or ""
        cond = arg(find(node, "condition")) or ""
        cons: list[tuple[str, dict[str, float]]] = []
        for c in lists(node, "constraint"):
            kind = arg(c) or ""
            vals: dict[str, float] = {}
            for sub in c[2:]:
                if isinstance(sub, list) and sub and sub[0] in ("min", "opt", "max") and len(sub) > 1:
                    v = _parse_length_mm(str(sub[1])) if isinstance(sub[1], str) else None
                    if v is not None:
                        vals[str(sub[0])] = v
            cons.append((kind, vals))
        rules.append(DruRule(str(name), str(cond), tuple(cons)))
    return rules


_COND_ATOM_RE = re.compile(
    r"A\.(NetClass\s*==\s*|hasNetclass\(\s*|NetName\s*==\s*|inDiffPair\(\s*)(['\"])(.*?)\2", re.IGNORECASE
)


@dataclass(frozen=True)
class Condition:
    classes: tuple[str, ...]
    names: tuple[str, ...]
    diff_pairs: tuple[str, ...]
    complex: bool

    @property
    def empty(self) -> bool:
        return not (self.classes or self.names or self.diff_pairs)


def parse_condition(cond: str) -> Condition:
    classes: list[str] = []
    names: list[str] = []
    pairs: list[str] = []
    for m in _COND_ATOM_RE.finditer(cond):
        op = m.group(1).lower()
        val = m.group(3)
        if op.startswith("nets") or op.startswith("netname"):
            names.append(val)
        elif op.startswith("indiffpair"):
            pairs.append(val)
        else:
            classes.append(val)
    return Condition(
        tuple(classes), tuple(names), tuple(pairs), "&&" in cond or "!" in cond.replace("!=", "")
    )


# --- schematic hierarchy


@dataclass(frozen=True)
class SchSymbol:
    uuid: str
    ref: str
    lib_id: str
    value: str


@dataclass(frozen=True)
class SchSheetRef:
    uuid: str
    name: str
    file: str


@dataclass(frozen=True)
class SchFile:
    uuid: str
    symbols: tuple[SchSymbol, ...]
    sheets: tuple[SchSheetRef, ...]
    hier_labels: tuple[tuple[str, str], ...]
    """``(text, shape)``."""


def _prop(node: list[Any], *names: str) -> str:
    """First property among ``names`` (KiCad 6 wrote ``Sheetname``, later versions ``Sheet name``)."""
    for want in names:
        for p in lists(node, "property"):
            if len(p) >= 3 and p[1] == want and isinstance(p[2], str):
                return str(p[2])
    return ""


def parse_schematic(text: str) -> SchFile | None:
    try:
        root = parse(text)
    except SExprError:
        return None
    if head(root) != "kicad_sch":
        return None
    syms: list[SchSymbol] = []
    sheets: list[SchSheetRef] = []
    labels: list[tuple[str, str]] = []
    for c in root[1:]:
        if not isinstance(c, list) or not c:
            continue
        h = c[0]
        if h == "symbol":
            uid = arg(find(c, "uuid")) or ""
            syms.append(
                SchSymbol(
                    str(uid), _prop(c, "Reference"), str(arg(find(c, "lib_id")) or ""), _prop(c, "Value")
                )
            )
        elif h == "sheet":
            sheets.append(
                SchSheetRef(
                    str(arg(find(c, "uuid")) or ""),
                    _prop(c, "Sheetname", "Sheet name"),
                    _prop(c, "Sheetfile", "Sheet file"),
                )
            )
        elif h == "hierarchical_label" and len(c) > 1 and isinstance(c[1], str):
            labels.append((str(c[1]), str(arg(find(c, "shape")) or "")))
    return SchFile(str(arg(find(root, "uuid")) or ""), tuple(syms), tuple(sheets), tuple(sorted(labels)))


@dataclass(frozen=True)
class SheetInfo:
    path: str
    """Sheet-name path, ``/`` for the root, ``/Power/`` below it."""
    file: str
    symbol_paths: tuple[str, ...]
    hier_labels: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Hierarchy:
    sheets: tuple[SheetInfo, ...] = ()
    sheet_of: Mapping[str, str] = field(default_factory=dict[str, str])
    """Symbol path (as in the board's footprint ``path``) -> sheet-name path."""
    missing_files: tuple[str, ...] = ()


def build_hierarchy(sch_texts: Mapping[str, str], root_name: str | None = None) -> Hierarchy:
    """Walk the sheet tree from the root schematic. ``sch_texts`` maps file names (base names work) to text."""  # noqa: E501
    if not sch_texts:
        return Hierarchy()
    by_base = {k.replace("\\", "/").rsplit("/", 1)[-1]: v for k, v in sorted(sch_texts.items())}
    root_key = (root_name or sorted(by_base)[0]).replace("\\", "/").rsplit("/", 1)[-1]
    if root_key not in by_base:
        return Hierarchy(missing_files=(root_key,))
    parsed: dict[str, SchFile | None] = {}
    sheets: list[SheetInfo] = []
    sheet_of: dict[str, str] = {}
    missing: set[str] = set()

    def get(fname: str) -> SchFile | None:
        if fname not in parsed:
            parsed[fname] = parse_schematic(by_base[fname]) if fname in by_base else None
        return parsed[fname]

    stack: list[tuple[str, str, str, int]] = [(root_key, "", "/", 0)]
    while stack:
        fname, uuid_path, name_path, depth = stack.pop()
        sch = get(fname)
        if sch is None:
            missing.add(fname)
            continue
        sym_paths = []
        for s in sch.symbols:
            if not s.uuid:
                continue
            p = f"{uuid_path}/{s.uuid}"
            sheet_of[p] = name_path
            sym_paths.append(p)
        sheets.append(SheetInfo(name_path, fname, tuple(sorted(sym_paths)), sch.hier_labels))
        if depth >= 12:
            continue
        for sh in sch.sheets:
            child = sh.file.replace("\\", "/").rsplit("/", 1)[-1]
            if not child:
                continue
            if child not in by_base:
                missing.add(child)
                continue
            if sh.uuid:
                stack.append((child, f"{uuid_path}/{sh.uuid}", f"{name_path}{sh.name}/", depth + 1))
    sheets.sort(key=lambda s: s.path)
    return Hierarchy(tuple(sheets), sheet_of, tuple(sorted(missing)))


# --------------------------------------------------------------------------- board-side extraction


@dataclass(frozen=True)
class BoardExtras:
    groups: tuple[tuple[str, tuple[str, ...]], ...]
    """``(group name, member uuids)`` in file order; nested groups are expanded."""
    notes: tuple[tuple[str, float, float, str], ...]
    """``(text, x_mm, y_mm, layer)`` of ``gr_text`` items, KiCad file frame."""


def _extras(text: str) -> BoardExtras:
    root = parse(text)
    raw_groups: dict[str, tuple[str, list[str]]] = {}
    order: list[str] = []
    notes: list[tuple[str, float, float, str]] = []
    for c in root[1:]:
        if not isinstance(c, list) or not c:
            continue
        if c[0] == "group":
            gname = str(arg(c) or "")
            guid = str(arg(find(c, "uuid")) or arg(find(c, "id")) or f"g{len(order)}")
            mem = find(c, "members")
            members = [str(m) for m in (mem[1:] if mem else []) if isinstance(m, str)]
            raw_groups[guid] = (gname, members)
            order.append(guid)
        elif c[0] == "gr_text" and len(c) > 1 and isinstance(c[1], str):
            at = find(c, "at")
            try:
                x = float(str(at[1])) * MM if at else 0.0
                y = float(str(at[2])) * MM if at else 0.0
            except (ValueError, IndexError):
                continue
            notes.append((str(c[1]), _mm(x), _mm(y), str(arg(find(c, "layer")) or "")))

    def expand(guid: str, seen: frozenset[str]) -> list[str]:
        out: list[str] = []
        for m in raw_groups[guid][1]:
            if m in raw_groups and m not in seen:
                out.extend(expand(m, seen | {m}))
            else:
                out.append(m)
        return out

    groups = tuple((raw_groups[g][0], tuple(expand(g, frozenset({g})))) for g in order)
    return BoardExtras(groups, tuple(notes))


# --------------------------------------------------------------------------- result types


@dataclass
class MiningResult:
    doc: dict[str, Any]
    summary: dict[str, Any]


def dump_yaml(doc: Mapping[str, Any]) -> str:
    return yaml.safe_dump(dict(doc), sort_keys=False, default_flow_style=False, allow_unicode=True, width=110)


# --------------------------------------------------------------------------- the miner


def _point_seg(
    px: float, py: float, a: tuple[int, int], b: tuple[int, int]
) -> tuple[float, tuple[float, float]]:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    d2 = dx * dx + dy * dy
    t = 0.0 if d2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / d2))
    qx, qy = ax + t * dx, ay + t * dy
    return math.hypot(px - qx, py - qy), (qx, qy)


def _nearest_edge(
    outline: Outline, pts: Iterable[tuple[int, int]], cx: float, cy: float
) -> tuple[float, tuple[float, float]]:
    """Smallest distance from any point to the outer outline ring, and the nearest edge point to ``(cx, cy)``."""  # noqa: E501
    ring = [tuple(int(v) for v in p) for p in outline.outer.pts.tolist()]
    best_d = math.inf
    for px, py in pts:
        for i in range(len(ring)):
            d, _ = _point_seg(px, py, ring[i - 1], ring[i])  # type: ignore[arg-type]
            best_d = min(best_d, d)
    near = (cx, cy)
    near_d = math.inf
    for i in range(len(ring)):
        d, q = _point_seg(cx, cy, ring[i - 1], ring[i])  # type: ignore[arg-type]
        if d < near_d:
            near_d, near = d, q
    return best_d, near


def _edge_of(cx: float, cy: float, near: tuple[float, float]) -> str:
    dx, dy = near[0] - cx, near[1] - cy
    if abs(dx) >= abs(dy):
        return "E" if dx > 0 else "W"
    return "S" if dy > 0 else "N"


def _classify_kind(name: str) -> list[str]:
    toks = set(_tokens(name))
    return sorted(k for k, words in _KIND_TOKENS.items() if toks & words)


def _class_kind(name: str) -> str | None:
    for kind, rx in _CLASS_KIND_RULES:
        if rx.search(name):
            return kind
    return None


def _net_role(net: str) -> str | None:
    """``ground`` / ``power`` from the local net name, else ``None``."""
    ln = local_name(net)
    if _GROUND_RE.match(ln):
        return "ground"
    if _POWER_RE.match(ln):
        return "power"
    return None


def _diff_pairs_by_name(nets: Sequence[str]) -> list[tuple[str, str]]:
    names = set(nets)
    pairs: dict[tuple[str, str], None] = {}
    for n in sorted(nets):
        for sp, sn in _DIFF_SUFFIXES:
            if n.upper().endswith(sp) and len(n) > len(sp):
                base = n[: -len(sp)]
                if sp == "P" and len(base) < 2:
                    continue
                other = base + (sn if n.endswith(sp) else sn.lower())
                if other in names and other != n:
                    pairs[(n, other)] = None
    return sorted(pairs)


def _median_width_by_length(tracks: Sequence[Any]) -> float:
    """Track width (nm) carrying the most routed length."""
    acc: dict[int, float] = defaultdict(float)
    for t in tracks:
        acc[int(t.width)] += math.hypot(t.end[0] - t.start[0], t.end[1] - t.start[1])
    return float(max(sorted(acc), key=lambda w: (acc[w], -w)))


def mine_board(
    name: str,
    pcb_text: str,
    *,
    pro_text: str | None = None,
    dru_text: str | None = None,
    sch_texts: Mapping[str, str] | None = None,
    root_sch: str | None = None,
    mixed: bool = False,
    patterns: bool = False,
    intent: Mapping[str, Any] | None = None,
) -> MiningResult:
    """Mine one board. Deterministic: same texts give the same result.

    ``mixed`` also drafts the ``data_converters``, ``references`` and ``ground_domains`` sections
    (``tools.mixed_proposer``) and the decoupling targets of ``proximity_rules`` (``tools.decap_proposer``);
    off by default so existing drafts stay byte-identical. ``patterns`` also drafts ``layout_patterns``
    (``intent.patterns.detect``); ``intent`` is the board's current intent, read for the edge rails and for
    the capacitors an approved entry already names."""
    # legacy (KiCad 4 / 5) schematics and symbol libraries only feed the pin names of the mixed proposer
    legacy_sch = {k: v for k, v in (sch_texts or {}).items() if k.lower().endswith(".sch")}
    legacy_lib = {k: v for k, v in (sch_texts or {}).items() if k.lower().endswith(".lib")}
    sch_texts = {k: v for k, v in (sch_texts or {}).items() if k not in legacy_sch and k not in legacy_lib}
    rr: ReadResult = parse_board(pcb_text)
    static, placement = rr.static, rr.placement
    ox, oy = static.origin
    extras = _extras(pcb_text)
    pro = parse_project(pro_text) if pro_text else ProjectNets()
    rules = parse_dru(dru_text) if dru_text else []
    hier = build_hierarchy(sch_texts or {}, root_sch)
    ids = _Ids()
    net_names = [n.name for n in static.nets]

    conflicts: list[str] = []
    unmapped: list[str] = []
    used_ext: set[str] = set()

    # ---- component aliases ------------------------------------------------------------------
    alias_of: dict[str, str] = {}
    used_alias: set[str] = set()
    comp_table: dict[str, dict[str, str]] = {}

    def alias(fp: Footprint) -> str:
        if fp.key in alias_of:
            return alias_of[fp.key]
        base = re.sub(r"[^A-Za-z0-9_+-]", "_", fp.ref) or "X"
        if not (base[0].isalpha() or base[0] == "_"):
            base = "X" + base
        cand, i = base, 2
        while cand in used_alias:
            cand = f"{base}_{i}"
            i += 1
        used_alias.add(cand)
        alias_of[fp.key] = cand
        entry = {"sym_path": fp.symbol_path} if fp.symbol_path else {"fp_uuid": fp.fp_uuid}
        entry["ref"] = fp.ref
        comp_table[cand] = entry
        return cand

    fps = static.footprints
    by_uuid = {fp.fp_uuid: i for i, fp in enumerate(fps)}
    sheet_of_fp: dict[int, str] = {}
    for i, fp in enumerate(fps):
        sp = hier.sheet_of.get(fp.symbol_path or "")
        if sp is None:
            sn = fp.field("Sheetname") or fp.field("Sheet name")
            sp = f"/{sn}/" if sn else None
        if sp is not None:
            sheet_of_fp[i] = sp

    # ---- net classes ------------------------------------------------------------------------
    net_classes: list[dict[str, Any]] = []
    net_kind_claimed: dict[str, tuple[str, str]] = {}
    class_nets: dict[str, list[str]] = defaultdict(list)
    for n in net_names:
        cl = pro.classes_of(n)
        if len(cl) > 1:
            conflicts.append(f"net '{n}' is in several net classes: {', '.join(cl)}; first one used")
        if cl:
            class_nets[cl[0]].append(n)
    for cname in sorted(class_nets):
        members = sorted(class_nets[cname])
        cdef = pro.class_def(cname)
        kind = _class_kind(cname)
        width = cdef.track_width_mm if cdef else None
        if kind is None and width is not None and width >= 0.5:
            kind = "high_current"
        if kind is None:
            unmapped.append(f"kicad_pro net class '{cname}' ({len(members)} nets): kind not recognised")
            kind = "other"
        if kind in ("power", "high_current"):
            # A ground-named net is never put in a power class: a capacitor's other net would then not be
            # seen as ground. It falls through to the name-based ground class below.
            gnd = [n for n in members if _net_role(n) == "ground"]
            if gnd:
                members = [n for n in members if n not in gnd]
                conflicts.append(
                    f"net class '{cname}' lists ground net(s) {', '.join(gnd)}: classed as ground by name"
                )
                if not members:
                    continue
        entry: dict[str, Any] = {
            "id": ids.make("NC", cname),
            "nets": members,
            "kind": kind,
        }
        if kind in ("high_speed", "clock"):
            entry["critical"] = True
        ev = f"{len(members)} nets assigned"
        if width is not None:
            ev += f", track width {width:g} mm"
        if kind in ("power", "high_current") and width is not None and width >= POWER_WIDTH_MM:
            entry["max_current_a"] = _ipc_current_a(width)
            ev += f", current from width by IPC-2221 external 1 oz {IPC_DELTA_T_C} C rise"
        entry["provenance"] = _prov(f"kicad_pro net class '{cname}'", ev)
        entry["status"] = "proposed"
        net_classes.append(entry)
        for n in members:
            net_kind_claimed[n] = (kind, f"kicad_pro net class '{cname}'")

    # routed widths on power nets
    tracks_by_net: dict[str, list[Any]] = defaultdict(list)
    for t in (*rr.routing.tracks, *rr.routing.arcs):
        if t.net:
            tracks_by_net[t.net].append(t)

    name_power: list[str] = []
    name_ground: list[str] = []
    for n in net_names:
        role = _net_role(n)
        if role is None:
            continue
        claimed = net_kind_claimed.get(n)
        if claimed is not None:
            if claimed[0] != role and not (role == "power" and claimed[0] == "high_current"):
                conflicts.append(f"net '{n}': {claimed[1]} says {claimed[0]}, net name says {role}")
            continue
        (name_power if role == "power" else name_ground).append(n)

    for n in list(name_power):
        trk = tracks_by_net.get(n, [])
        if len(trk) < MIN_POWER_SEGMENTS:
            continue
        w_mm = _mm(_median_width_by_length(trk))
        if w_mm < POWER_WIDTH_MM:
            continue
        name_power.remove(n)
        net_classes.append(
            {
                "id": ids.make("NC_PWR", local_name(n)),
                "nets": [n],
                "kind": "power",
                "max_current_a": _ipc_current_a(w_mm),
                "provenance": _prov(
                    f"routed copper on net '{n}'",
                    f"most-used routed width {w_mm:g} mm over {len(trk)} segments; current by IPC-2221 "
                    f"external 1 oz {IPC_DELTA_T_C} C rise",
                ),
                "status": "proposed",
            }
        )
        net_kind_claimed[n] = ("power", "routed width")
    if name_power:
        net_classes.append(
            {
                "id": ids.make("NC", "NAME_POWER"),
                "nets": name_power,
                "kind": "power",
                "provenance": _prov("net names", f"{len(name_power)} nets named like supply rails"),
                "status": "proposed",
            }
        )
    if name_ground:
        net_classes.append(
            {
                "id": ids.make("NC", "NAME_GROUND"),
                "nets": name_ground,
                "kind": "ground",
                "provenance": _prov("net names", f"{len(name_ground)} nets named like ground"),
                "status": "proposed",
            }
        )
    fam_nets: dict[tuple[str, str], list[str]] = defaultdict(list)
    for n in net_names:
        if _net_role(n):
            continue
        ln = local_name(n)
        for fam, kind, rx in _HS_FAMILIES:
            if rx.search(ln):
                claimed = net_kind_claimed.get(n)
                if claimed is not None and claimed[0] != kind:
                    conflicts.append(
                        f"net '{n}': {claimed[1]} says {claimed[0]}, net name says {kind} ({fam})"
                    )
                elif claimed is None:
                    fam_nets[(fam, kind)].append(n)
                break
    labels = {t for s in hier.sheets for t, _ in s.hier_labels}
    for (fam, kind), members in sorted(fam_nets.items()):
        in_labels = sum(1 for m in members if local_name(m) in labels)
        ev = f"{len(members)} nets named like {fam}"
        if in_labels:
            ev += f"; {in_labels} also appear as hierarchical labels"
        net_classes.append(
            {
                "id": ids.make("NC", f"NAME_{fam}"),
                "nets": sorted(members),
                "kind": kind,
                "critical": True,
                "provenance": _prov("net names", ev),
                "status": "proposed",
            }
        )

    # ---- diff pairs ---------------------------------------------------------------------------
    pairs = _diff_pairs_by_name(net_names)
    diff_pairs: list[dict[str, Any]] = []
    dflt = pro.class_def("Default")
    for p, n in pairs:
        item: dict[str, Any] = {
            "id": ids.make("DP", local_name(p).rstrip("+-_PNpn") or local_name(p)),
            "p": p,
            "n": n,
        }
        src = ["net names"]
        cl = pro.classes_of(p)
        cdef = pro.class_def(cl[0]) if cl else None
        if (
            cdef
            and cdef.diff_pair_gap_mm is not None
            and (dflt is None or cdef.diff_pair_gap_mm != dflt.diff_pair_gap_mm)
        ):
            item["gap_mm"] = cdef.diff_pair_gap_mm
            src.append(f"kicad_pro net class '{cdef.name}' diff pair gap")
        for r in rules:
            cond = parse_condition(r.condition)
            if not _cond_hits_pair(cond, p, n, pro):
                continue
            for kind, vals in r.constraints:
                if kind == "diff_pair_gap" and vals:
                    item["gap_mm"] = vals.get("opt", vals.get("min", vals.get("max", 0.0)))
                    src.append(f"custom rule '{r.name}'")
                elif kind == "skew" and "max" in vals:
                    item["max_skew_mm"] = vals["max"]
                    src.append(f"custom rule '{r.name}'")
                elif kind == "diff_pair_uncoupled" and "max" in vals:
                    item["max_uncoupled_mm"] = vals["max"]
                    src.append(f"custom rule '{r.name}'")
        item["provenance"] = _prov("; ".join(dict.fromkeys(src)), f"pair {local_name(p)} / {local_name(n)}")
        item["status"] = "proposed"
        diff_pairs.append(item)

    # ---- matched groups -----------------------------------------------------------------------
    matched: list[dict[str, Any]] = []
    for r in rules:
        cond = parse_condition(r.condition)
        for kind, vals in r.constraints:
            if kind not in ("skew", "length"):
                continue
            if cond.empty:
                unmapped.append(f"custom rule '{r.name}' ({kind}): no net condition")
                continue
            if cond.diff_pairs and not (cond.classes or cond.names):
                continue  # intra-pair skew, folded into the diff pairs above
            members = sorted(n for n in net_names if _cond_hits_net(cond, n, pro))
            if len(members) < 2:
                unmapped.append(f"custom rule '{r.name}' ({kind}): matches {len(members)} nets")
                continue
            if cond.complex:
                unmapped.append(
                    f"custom rule '{r.name}': condition has && or !; read as the union of its terms"
                )
            ent: dict[str, Any] = {"id": ids.make("MG", r.name), "nets": members}
            if kind == "skew" and "max" in vals:
                ent["max_skew_mm"] = vals["max"]
            elif kind == "length" and "max" in vals:
                ent["max_length_mm"] = vals["max"]
            else:
                unmapped.append(f"custom rule '{r.name}' ({kind}): no max value")
                continue
            ent["provenance"] = _prov(
                f"custom rule '{r.name}'", f"{kind} constraint over {len(members)} nets"
            )
            ent["status"] = "proposed"
            matched.append(ent)
    for cname in sorted(class_nets):
        if _MATCH_CLASS_RE.search(cname) and len(class_nets[cname]) >= 2:
            matched.append(
                {
                    "id": ids.make("MG", cname),
                    "nets": sorted(class_nets[cname]),
                    "provenance": _prov(
                        f"kicad_pro net class '{cname}'", "class name suggests length matching"
                    ),
                    "status": "proposed",
                }
            )

    # ---- anchors, connectors ------------------------------------------------------------------
    anchors: list[dict[str, Any]] = []
    for i, fp in enumerate(fps):
        is_conn = fp.lib_id.lower().startswith("connector") or re.match(r"^(?:J|CN|P|X|CON)\d", fp.ref)
        is_hole = fp.lib_id.startswith("MountingHole") or "board_only" in fp.attributes and not fp.pads
        locked = bool(placement.locked[i])
        edge: str | None = None
        overhang = 0.0
        if is_conn:
            top, bot = courtyards_on_board(static, placement, i)
            polys: list[Polygon] = [*top, *bot]
            pts = [tuple(int(v) for v in pt) for poly in polys for pt in poly.pts.tolist()]
            cx, cy = float(placement.x[i]), float(placement.y[i])
            if not pts:
                pts = [(int(cx), int(cy))]
            d, near = _nearest_edge(placement.outline, pts, cx, cy)  # type: ignore[arg-type]
            over = max((outside_distance(p, placement.outline) for p in polys), default=0)
            if d <= EDGE_BAND_NM or over > 0:
                edge = _edge_of(cx, cy, near)
                overhang = _mm(over)
        if not (edge or locked or is_hole):
            continue
        a: dict[str, Any] = {"id": ids.make("ANCHOR", fp.ref), "component": alias(fp)}
        src = []
        if edge:
            a["edge"] = edge
            if overhang > 0:
                a["overhang_mm"] = overhang
            src.append(f"connector {fp.ref} within {EDGE_BAND_NM / MM:g} mm of the outline")
            a["external"] = True
        if locked or is_hole or not edge:
            a["at_mm"] = [_mm(int(placement.x[i]) + ox), _mm(int(placement.y[i]) + oy)]
            a["rot_deg"] = round(int(placement.rot[i]) / 1000, 3)
            a["side"] = "bottom" if int(placement.side[i]) else "top"
            src.append("locked footprint" if locked else "mounting hole")
        a["provenance"] = _prov("; ".join(src), f"{fp.ref} position taken from the board")
        a["status"] = "proposed"
        anchors.append(a)

    # ---- groups -------------------------------------------------------------------------------
    groups: list[dict[str, Any]] = []
    for gname, members in extras.groups:
        refs = [fps[by_uuid[m]] for m in members if m in by_uuid]
        if not refs:
            continue
        groups.append(
            {
                "id": ids.make("GRP", gname or "unnamed"),
                "components": [alias(f) for f in refs],
                "provenance": _prov(f"board group '{gname}'", f"{len(refs)} footprints in the group"),
                "status": "proposed",
            }
        )
    by_sheet: dict[str, list[int]] = defaultdict(list)
    for i, sp in sorted(sheet_of_fp.items()):
        by_sheet[sp].append(i)
    for sp in sorted(by_sheet):
        idx = by_sheet[sp]
        if sp != "/" and MIN_SHEET_GROUP <= len(idx) <= MAX_SHEET_GROUP:
            groups.append(
                {
                    "id": ids.make("SHEET", sp.strip("/").replace("/", "_")),
                    "components": [alias(fps[i]) for i in idx],
                    "provenance": _prov(f"sheet '{sp}'", f"{len(idx)} footprints on this sheet"),
                    "status": "proposed",
                }
            )

    # ---- partitions ---------------------------------------------------------------------------
    partitions: list[dict[str, Any]] = []
    comp_kinds: dict[int, dict[str, str]] = defaultdict(dict)

    def gpolicy(kind: str) -> str:
        return "split_at_boundary" if kind == "analog" else "solid_partitioned"

    def boundary(idx: Iterable[int]) -> list[str]:
        out = []
        for i in idx:
            fp = fps[i]
            toks = set(_tokens(fp.lib_id.split(":")[-1])) | set(_tokens(fp.field("Value") or ""))
            if (toks & _BOUNDARY_TOKENS or _BOUNDARY_VALUE_RE.search(fp.field("Value") or "")) and len(
                fp.pads
            ) >= 4:
                out.append(alias(fp))
        return out

    for sp in sorted(by_sheet):
        if sp == "/":
            continue
        segs = [s for s in sp.strip("/").split("/") if s]
        kinds: list[str] = []
        for seg in reversed(segs):
            kinds = _classify_kind(seg)
            if kinds:
                break
        if len(kinds) > 1:
            conflicts.append(f"sheet '{sp}' name matches several partition kinds: {', '.join(kinds)}")
            continue
        if not kinds:
            continue
        idx = by_sheet[sp]
        ent = {
            "id": ids.make("PART_SHEET", sp.strip("/").replace("/", "_")),
            "kind": kinds[0],
            "components": [alias(fps[i]) for i in idx],
        }
        b = boundary(idx)
        if b:
            ent["boundary_components"] = b
        ent["ground_policy"] = gpolicy(kinds[0])
        ent["provenance"] = _prov(
            f"sheet '{sp}'", f"sheet name reads as {kinds[0]}; ground policy is a draft default"
        )
        ent["status"] = "proposed"
        partitions.append(ent)
        for i in idx:
            comp_kinds[i]["sheet"] = kinds[0]

    for kind, rx in (("analog", _ANALOG_NET_RE), ("rf", _RF_NET_RE)):
        hit_nets = {n for n in net_names if rx.match(local_name(n)) and not (kind == "rf" and _net_role(n))}
        if not hit_nets:
            continue
        idx = [i for i, fp in enumerate(fps) if any(p.net in hit_nets for p in fp.pads)]
        if not idx:
            continue
        ent = {
            "id": ids.make("PART_NETS", kind.upper()),
            "kind": kind,
            "components": [alias(fps[i]) for i in idx],
        }
        b = boundary(idx)
        if b:
            ent["boundary_components"] = b
        ent["ground_policy"] = gpolicy(kind)
        ent["provenance"] = _prov(
            "net names",
            f"{len(hit_nets)} nets named like {kind} ({', '.join(sorted(map(local_name, hit_nets))[:4])})",
        )
        ent["status"] = "proposed"
        partitions.append(ent)
        for i in idx:
            comp_kinds[i]["nets"] = kind

    for ra in static.rule_areas:
        kinds = _classify_kind(ra.name)
        if len(kinds) != 1:
            label = ra.name if _tokens(ra.name) and not _UUID_RE.match(ra.name) else "unnamed"
            unmapped.append(
                f"rule area '{label}' (forbids {', '.join(ra.forbids) or 'nothing'}): "
                + ("no partition kind in name" if not kinds else "ambiguous name")
            )
            continue
        inside = [
            i
            for i in range(len(fps))
            if point_in((int(placement.x[i]), int(placement.y[i])), ra.polygon) >= 0
        ]
        ent = {
            "id": ids.make("PART_AREA", ra.name),
            "kind": kinds[0],
            "components": [alias(fps[i]) for i in inside],
            "region_mm": [[_mm(int(x) + ox), _mm(int(y) + oy)] for x, y in ra.polygon.pts.tolist()],
            "ground_policy": gpolicy(kinds[0]),
            "provenance": _prov(
                f"rule area '{ra.name}'", f"area name reads as {kinds[0]}; {len(inside)} footprints inside"
            ),
            "status": "proposed",
        }
        partitions.append(ent)
        for i in inside:
            comp_kinds[i]["area"] = kinds[0]
    for i in sorted(comp_kinds):
        k = comp_kinds[i]
        if len(set(k.values())) > 1:
            conflicts.append(
                f"{fps[i].ref}: " + ", ".join(f"{src} says {kind}" for src, kind in sorted(k.items()))
            )

    # ---- notes --------------------------------------------------------------------------------
    notes = []
    for text, x, y, layer in sorted(set(extras.notes)):
        t = text.strip()
        if len(t) >= MIN_NOTE_LEN and _NOTE_RE.search(t) and not t.startswith("${") and layer != "Edge.Cuts":
            notes.append({"text": t, "at_mm": [x, y], "layer": layer})
    notes = notes[:MAX_NOTES]

    # ---- DRC exclusions the board author recorded in the project -------------------------------
    limits_doc: list[dict[str, Any]] = []
    excl = resolve_exclusions(static, parse_exclusions(pro_text or ""))
    if excl.pairs:
        tokens = [
            (alias(fps[static.index[p.keys[0]]]), alias(fps[static.index[p.keys[1]]])) for p in excl.pairs
        ]
        limits_doc.extend(exemption_entries(excl.pairs, status="proposed", tokens=tokens))
    for kind, n in excl.unmapped_types.items():
        unmapped.append(f"KiCad DRC exclusion of type {kind} has no native rule of the same meaning (x{n})")
    if excl.unresolved:
        unmapped.append(f"KiCad DRC exclusions naming no pair of parts on this board (x{excl.unresolved})")

    mixed_sections: dict[str, list[dict[str, Any]]] = {}
    if mixed:
        from copperlint.intent.facts import extract_facts
        from copperlint.tools.decap_proposer import propose_decap_targets
        from copperlint.tools.mixed_proposer import propose_mixed
        from copperlint.tools.sch_pins import schematic_pin_names

        facts = extract_facts(static, rr.routing, None, {})
        all_sch = {**sch_texts, **legacy_sch}
        pin_names = schematic_pin_names(static.footprints, all_sch, legacy_lib) if all_sch else None
        mixed_sections = {
            k: v
            for k, v in propose_mixed(
                static, rr.routing, facts, alias, pin_names=pin_names, placement=placement
            ).sections.items()
            if v
        }
        targets = propose_decap_targets(static, facts, intent, alias)
        if targets:
            mixed_sections["proximity_rules"] = targets

    layout_patterns: list[dict[str, Any]] = []
    if patterns:
        from copperlint.intent.patterns.detect import detect_patterns

        found = detect_patterns(static, intent)
        layout_patterns = list(found.entries)
        unmapped.extend(found.listed)

    # ---- assemble -----------------------------------------------------------------------------
    copper = len(static.stackup.copper_layers)
    doc: dict[str, Any] = {
        "schema": "copperlint/intent@0",
        "project": {"name": name, "layers": {"preferred": copper}} if copper else {"name": name},
    }
    if comp_table:
        doc["components"] = dict(sorted(comp_table.items()))
    if limits_doc:
        doc["limits"] = limits_doc
    if groups:
        doc["groups"] = groups
    if anchors:
        doc["anchors"] = anchors
    if partitions:
        doc["partitions"] = partitions
    if net_classes:
        doc["net_classes"] = net_classes
    doc.update(mixed_sections)
    if layout_patterns:
        doc["layout_patterns"] = layout_patterns
    if matched:
        doc["matched_groups"] = matched
    if diff_pairs:
        doc["diff_pairs"] = diff_pairs
    if notes:
        doc["x-notes"] = notes
        used_ext.add("x-notes")
    inputs = {
        "pcb_sha256": hashlib.sha256(pcb_text.encode()).hexdigest(),
        "kicad_pro": bool(pro_text),
        "kicad_dru": bool(dru_text),
        "schematic_files": sorted(hier_files(sch_texts)),
        "sheets": len(hier.sheets),
    }
    doc["x-label-miner"] = {
        "version": MINER_VERSION,
        "frame": "KiCad board file coordinates, mm, y down",
        "inputs": inputs,
    }
    used_ext.add("x-label-miner")

    counts = {
        "groups": len(groups),
        "anchors": len(anchors),
        "partitions": len(partitions),
        "net_classes": len(net_classes),
        "matched_groups": len(matched),
        "diff_pairs": len(diff_pairs),
        "connector_external": sum(1 for a in anchors if a.get("external")),
        "notes": len(notes),
    }
    counts.update({k: len(v) for k, v in mixed_sections.items()})
    if patterns:
        counts["layout_patterns"] = len(layout_patterns)
    if hier.missing_files:
        unmapped.append("schematic sheet files not available: " + ", ".join(hier.missing_files))
    if not pro_text:
        unmapped.append("no .kicad_pro: net classes and diff pair settings not mined")
    if not sch_texts:
        unmapped.append("no schematic: partitions and groups use only footprint Sheetname fields")
    kinds_count = Counter(e["kind"] for e in net_classes)
    summary = {
        "board": name,
        "counts": counts,
        "net_class_kinds": dict(sorted(kinds_count.items())),
        "current_hints": sum(1 for e in net_classes if "max_current_a" in e),
        "conflicts": sorted(conflicts),
        "unmapped": sorted(f"{u} (x{n})" if n > 1 else u for u, n in Counter(unmapped).items()),
        "extension_keys_used": sorted(used_ext),
        "footprints": len(fps),
        "nets": len(net_names),
        "sheets": len(hier.sheets),
        "drc_exclusions": {
            "total": excl.total,
            "overlap_pairs": len(excl.pairs),
            "unmapped": dict(excl.unmapped_types),
        },
        "has_kicad_pro": bool(pro_text),
        "has_kicad_dru": bool(dru_text),
        "reader_warnings": len(rr.warnings),
    }
    return MiningResult(doc, summary)


def hier_files(sch_texts: Mapping[str, str] | None) -> list[str]:
    return [k.replace("\\", "/").rsplit("/", 1)[-1] for k in (sch_texts or {})]


def _cond_hits_net(cond: Condition, net: str, pro: ProjectNets) -> bool:
    if set(cond.classes) & set(pro.classes_of(net)):
        return True
    if any(_wildcard(p).match(net) for p in cond.names):
        return True
    return any(
        _wildcard(p + "*").match(net) or _wildcard(p + "*").match(local_name(net)) for p in cond.diff_pairs
    )


def _cond_hits_pair(cond: Condition, p: str, n: str, pro: ProjectNets) -> bool:
    if cond.empty:
        return False
    return _cond_hits_net(cond, p, pro) or _cond_hits_net(cond, n, pro)


def render_summary_table(rows: Sequence[Mapping[str, Any]]) -> str:
    """Markdown table over the per-board summaries (one row per board)."""
    cols = [
        "groups",
        "anchors",
        "partitions",
        "net_classes",
        "matched_groups",
        "diff_pairs",
        "connector_external",
        "notes",
    ]
    head_ = "| board | fps | nets | sheets | pro | " + " | ".join(cols) + " | conflicts | unmapped |"
    sep = "| --- | ---: | ---: | ---: | --- | " + " | ".join("---:" for _ in cols) + " | ---: | ---: |"
    lines = [head_, sep]
    tot: Counter[str] = Counter()
    for r in rows:
        c = r["counts"]
        tot.update(c)
        lines.append(
            f"| {r['board']} | {r['footprints']} | {r['nets']} | {r['sheets']} | "
            f"{'yes' if r['has_kicad_pro'] else 'no'} | "
            + " | ".join(str(c[k]) for k in cols)
            + f" | {len(r['conflicts'])} | {len(r['unmapped'])} |"
        )
    lines.append("| **total** | | | | | " + " | ".join(str(tot[k]) for k in cols) + " | | |")
    return "\n".join(lines) + "\n"
