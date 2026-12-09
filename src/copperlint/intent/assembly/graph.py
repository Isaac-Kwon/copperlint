# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
"""The netlist graph a planner groups from: parts, who serves whom, and how strongly masters are tied. Pure.

Reads the static board, the facts and the approved intent; no placement, no file, no network. Same inputs
give the same graph (rows in key order, every tie broken by key or reference).

* **Nodes** are footprints: reference, value, role (facts), domain where the nets or the sheet say one
  (``domain.py``), schematic sheet from the symbol path, and the body area (courtyard box, pad box without
  one; ``propose.part_area``).
* **Edges** are shared signal nets. A net of ``k`` parts adds ``WEIGHT_UNIT // (k - 1)`` to every pair of
  them (milli-nets: a two-part net weighs 1000, a net of five 250 per pair), so a part's total pull through
  one net is one net whatever the fan-out. A control net (``CONTROL``: its name, or an IC pin function on
  it, holds a control word such as CS, SEL, EN, RANGE, RESET) adds ``CONTROL_PERMILLE`` of that: select and
  enable lines follow the analog and signal paths, they do not lead them. Nets of more than ``FANOUT_MAX``
  parts are buses or strobes and make no pairs (they are listed). Power and ground rails make no edges: they
  are rail membership per part and rail summaries with fan-out.
* **Identity** per node for the views: value (``~`` reads as none), part number, a reference-style symbol
  field (``RptRef``, any field named ``*Ref`` but ``Reference``, or ``Tag``) and a size class from the
  footprint name (``0603``, ``SOT-23``).
* **Dependencies** say which part a part serves, with a reason and a confidence. The placement ties of
  ``ties.derive_ties`` come first (decaps by rail and pin, regulator pins, dedicated pins, crystals, ESD,
  declared intent; their precedence decides) with confidence ``high`` (``medium`` for a sheet or shared-rail
  guess); then the netlist heuristics of this module for the passives they leave (pull-ups and pull-downs,
  series and termination parts, LEDs and their resistors, filter and clamp parts on connector lines), with
  ``medium`` for one candidate on the part's own sheet and ``low`` otherwise. Every dependent hangs under one
  master; the other candidates are its ``alts``.
* **Masters** are the ICs, connectors, transistors, crystals and other functional parts no tie hangs under
  another part. Each master's tree is the master and its dependents; masters link to each other by the
  summed edge weights between their trees.
* **Candidate clusters** (optional) merge master trees bottom-up by link weight per master, inside one sheet
  unless the link is several times stronger; suggestions for the planner to name and edit, not a plan.

All thresholds are heuristics.
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from math import isqrt
from typing import Any, Final

from copperlint.core.model import BoardStatic, Footprint
from copperlint.intent import facts as fx
from copperlint.intent.assembly import domain as dm
from copperlint.intent.assembly import ties as tz
from copperlint.intent.assembly.params import Params
from copperlint.intent.assembly.propose import part_area

SCHEMA: Final = "copperlint/netgraph@0"
WEIGHT_UNIT: Final = 1000
"""One whole net between two parts (milli-nets)."""
FANOUT_MAX: Final = 32
"""(heuristic) A signal net of more parts than this makes no pair edges (a bus or a strobe)."""
CONTROL_PERMILLE: Final = 250
"""(heuristic) Weight of a control net against a signal net of the same fan-out."""
WEIGHTING: Final = (
    "clique: a signal net of k parts adds 1/(k-1) to each pair, a control net 1/4 of that; nets over 32 "
    "parts and rails add none"
)
CONTROL_WORDS: Final = frozenset(
    """CS NCS SS NSS CE SEL EN ENA ENABLE OE RANGE RNG RST RESET NRST LDAC SYNC CLR SHDN PWDN MODE INT IRQ
    ALERT FAULT PG PGOOD PWRGD RDY DRDY BUSY LATCH WP HOLD ADDR""".split()
)
GENERIC_WORDS: Final = frozenset({"GPIO", "GPA", "GPB"})
EXPANDER_PORTS: Final = 8
"""(heuristic) Fewest port pins of an expander-like part."""
"""Port pins: a control word only on an expander-like part (port pins, none of ``MCU_WORDS``)."""
DATA_WORDS: Final = frozenset(
    """SDA SCL TX TXD RX RXD MOSI MISO SCK SCLK SDI SDO SI SO DIN DOUT DATA SDATA BCK BCLK LRCK LRCLK WS MCLK
    SCKI I2S CLK""".split()
)
ANALOG_WORDS: Final = frozenset("ADC DAC AIN AOUT IN OUT INP INN VIN VOUT FB SENSE SNS REF VREF".split())
MCU_WORDS: Final = frozenset(
    "XIN XOUT XI XO XTAL OSC OSCIN OSCOUT SWCLK SWDIO SWD TCK TMS TDI TDO USB QSPI BOOT VCAP".split()
)
CONTROL: Final = (
    "control net: a data word (SDA, SCL, TX, RX, MOSI, SCK, DOUT, BCK, CLK, ...) in its name wins; else a "
    "control word (CS, SEL, EN, RANGE, RESET, LDAC, SYNC, CLR, INT, FAULT, PG, ...) in its name; else, when "
    "no pin on it has a data or analog function (ADC, AIN, IN, OUT, FB, REF, ...), a control word in a pin "
    "function, a port pin (GPIO, GPA, GPB) only on an expander; marked * in net lists"
)
MERGE_MIN: Final = 1000
"""(heuristic) Least link weight per master (milli-nets) for two candidate clusters to merge."""
CROSS_SHEET_MIN: Final = 3000
"""(heuristic) Least link weight per master for a merge across schematic sheets."""
CLUSTER_MAX_PARTS: Final = 48
"""(heuristic) Largest candidate cluster, in parts."""
CLUSTERING: Final = (
    "agglomerative over master trees: merge the pair with the most link weight per master (of the smaller); "
    "same sheet from 1.0, across sheets from 3.0; at most 48 parts"
)
HOPS: Final = 2
"""How many nets of passives only a heuristic dependency looks through for a master."""

MASTER_ROLES: Final = frozenset({"ic", "connector", "transistor", "crystal", "other"})
"""Roles that make a part a master unless a tie hangs it under another part."""
_SUPPORT_ROLES: Final = frozenset({"passive", "diode", "inductor", "test_point"})
_ROLE_RANK: Final = {"ic": 0, "transistor": 1, "crystal": 2, "other": 3, "connector": 4}
"""Which master a heuristic dependency prefers when the sheet does not decide."""
_HIGH_RANKS: Final = frozenset(
    {
        tz.RANK_DECLARED,
        tz.RANK_POWER,
        tz.RANK_HOT_LOOP,
        tz.RANK_CRYSTAL,
        tz.RANK_ESD,
        tz.RANK_DEDICATED,
        tz.RANK_REGPIN,
        tz.RANK_SOLE_IC,
    }
)
_LED: Final = re.compile(r"(^|[_:])LED", re.IGNORECASE)
_CHIP: Final = re.compile(r"(?<!\d)(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?!\d)")


@dataclass(frozen=True, slots=True)
class Node:
    row: int
    ref: str
    value: str
    role: str
    domain: str | None
    sheet: str
    """Sheet path (the symbol path without its last segment); ``""`` for the root sheet."""
    area_nm2: int
    rails: tuple[str, ...]
    """Power and ground nets the part touches, sorted."""
    mpn: str = ""
    tag: str = ""
    """A reference-style symbol field (``RptRef``), else ``""``."""
    size: str = ""
    """Size class from the footprint name (``0603``, ``SOT-23``)."""

    def ident(self) -> str:
        """Value (or part number), size class and ``[tag]``, compact: ``100n 0402 [C_D25A]``."""
        v = self.value or self.mpn
        out = [v[:24]] if v else []
        if self.size and self.size not in v:
            out.append(self.size)
        if self.tag:
            out.append(f"[{self.tag[:20]}]")
        return " ".join(out)


@dataclass(frozen=True, slots=True)
class Dep:
    sat: int
    master: int
    why: str
    """``RULE:via`` for a placement tie (``PROX-DECAP:sole_ic``), else the heuristic (``pull-up SDA``)."""
    conf: str
    """``high`` | ``medium`` | ``low``."""
    alts: tuple[int, ...] = ()
    """Other masters the part could serve."""


@dataclass(frozen=True, slots=True)
class Rail:
    net: str
    kind: str
    """``power`` | ``ground``."""
    domain: str | None
    rows: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Sheet:
    path: str
    name: str
    parent: str | None
    """Path of the nearest ancestor sheet that has parts; ``None`` for the top."""
    parts: int
    """Parts on this sheet itself."""


@dataclass(frozen=True, slots=True)
class Cluster:
    id: str
    seed: int
    masters: tuple[int, ...]
    rows: tuple[int, ...]
    area_nm2: int
    sheets: tuple[str, ...]
    outside: tuple[tuple[str, int], ...]
    """Strongest links to other clusters ``(cluster id, weight)``, at most 3."""
    nets: tuple[str, ...]
    """Strongest nets inside, at most 3."""


@dataclass(frozen=True)
class Graph:
    nodes: tuple[Node, ...]
    edges: Mapping[tuple[int, int], int]
    """``(a, b) -> weight`` with ``a < b`` (milli-nets)."""
    edge_nets: Mapping[tuple[int, int], tuple[str, ...]]
    """The nets of an edge, heaviest first (at most 3)."""
    wide_nets: tuple[tuple[str, int], ...]
    """Signal nets left out for their fan-out ``(net, parts)``."""
    rails: tuple[Rail, ...]
    deps: Mapping[int, Dep]
    masters: tuple[int, ...]
    loose: Mapping[int, str]
    """Support parts without a master, and why (a bulk capacitor on rails only, no owner)."""
    mechanical: tuple[int, ...]
    links: Mapping[tuple[int, int], int]
    """``(master a, master b) -> weight`` with ``a < b``: the edges between their trees."""
    link_nets: Mapping[tuple[int, int], tuple[str, ...]]
    sheets: tuple[Sheet, ...]
    tree: Mapping[int, int]
    """Row -> its master (a master maps to itself); loose and mechanical parts are absent."""
    control: Mapping[str, str]
    """Signal net -> why it is a control net (``name RANGE``, ``pin U3.SEL``)."""

    def net_label(self, net: str) -> str:
        """A net for output: the name without its sheet path, ``*`` for a control net."""
        return net.rsplit("/", 1)[-1] + ("*" if net in self.control else "")

    def master_of(self, row: int) -> int | None:
        return self.tree.get(row)

    def dependents(self, master: int) -> list[int]:
        return sorted(
            (d.sat for d in self.deps.values() if d.master == master), key=lambda r: self.nodes[r].ref
        )


# --------------------------------------------------------------------------- helpers


def natural(ref: str) -> tuple[tuple[int, int, str], ...]:
    return tuple((0, int(s), "") if s.isdigit() else (1, 0, s) for s in re.split(r"(\d+)", ref) if s)


def sheet_path(fp: Footprint) -> str:
    return (fp.symbol_path or "").rsplit("/", 1)[0]


def sheet_name(fp: Footprint) -> str:
    name = (fp.field("Sheetname") or "").strip()
    return name.strip("/") or ("root" if name else "")


def body_width(static: BoardStatic, rows: Iterable[int], params: Params) -> int:
    """Estimated width of a staged body (as the proposer): ``isqrt(sum of areas x area factor)``."""
    area = sum(part_area(static.footprints[r]) for r in rows) * params.area_factor_permille // 1000
    return isqrt(area)


def _words(text: str) -> list[str]:
    """Upper-case words of a net name or pin function, digits and an active-low ``n`` or ``~{}`` dropped
    (``/CH1/~{CS}_DAC`` -> CS, DAC; ``SEL1_1`` -> SEL; ``nFAULT`` -> FAULT)."""
    base = text.rsplit("/", 1)[-1].replace("~{", "").replace("}", "")
    return _tokens(base)


def _tokens(base: str) -> list[str]:
    out: list[str] = []
    for tok in re.split(r"[^A-Za-z0-9]+", base):
        if len(tok) > 1 and tok[0] == "n" and tok[1:2].isupper():
            tok = tok[1:]
        w = tok.rstrip("0123456789").upper()
        if w:
            out.append(w)
    return out


def _pin_words(pinfunction: str | None) -> list[str]:
    """Words of every ``/`` alternative of a pin function (``SCL/GPIO5_7`` -> SCL, GPIO), the pin number
    suffix ``_7`` dropped."""
    fn = re.sub(r"_\d+$", "", pinfunction or "").replace("~{", "").replace("}", "")
    return _tokens(fn.replace("/", " "))


def _expanders(static: BoardStatic, roles: Sequence[str]) -> frozenset[str]:
    """References of expander-like parts: an IC with at least ``EXPANDER_PORTS`` port pins (GPIO, GPA, GPB)
    making at least half of its pins that are not power, and no clock, debug, USB (``MCU_WORDS``) or analog
    pins; an MCU or a module has those."""
    out: set[str] = set()
    for r, fp in enumerate(static.footprints):
        if roles[r] != "ic":
            continue
        ports = signal = 0
        words: set[str] = set()
        for p in fp.pads:
            ws = _pin_words(p.pinfunction)
            words.update(ws)
            if p.pintype in ("power_in", "power_out") or not ws:
                continue
            signal += 1
            ports += any(w in GENERIC_WORDS for w in ws)
        if ports >= EXPANDER_PORTS and 2 * ports >= signal and not words & (MCU_WORDS | ANALOG_WORDS):
            out.add(fp.ref)
    return frozenset(out)


def _control(net: str, pads: Sequence[tuple[Footprint, Any]], expanders: frozenset[str] = frozenset()) -> str:
    """Why ``net`` is a control net, else ``""`` (``CONTROL``): data words in the name win, then a control
    word in the name, then (no data or analog pin on the net) a control word in a pin function, first by
    reference and pin; a port pin counts only on an expander."""
    name = _words(net)
    if any(w in DATA_WORDS for w in name):
        return ""
    for w in name:
        if w in CONTROL_WORDS:
            return f"name {w}"
    if any(w in ANALOG_WORDS for w in name):
        return ""
    pins = sorted(pads, key=lambda t: (natural(t[0].ref), str(t[1].number)))
    words = [(fp, _pin_words(p.pinfunction)) for fp, p in pins]
    if any(w in DATA_WORDS or w in ANALOG_WORDS for _, ws in words for w in ws):
        return ""
    for fp, ws in words:
        for w in ws:
            if w in CONTROL_WORDS or (w in GENERIC_WORDS and fp.ref in expanders):
                return f"pin {fp.ref}.{w}"
    return ""


def _size(fp: Footprint) -> str:
    name = fp.lib_id.split(":", 1)[-1]
    m = _CHIP.search(name)
    if m:
        return m.group(1)
    m = re.match(r"[A-Za-z]+(?:-\d+[A-Za-z]?)?", name)
    return m.group(0)[:12] if m else ""


def _tag(fp: Footprint) -> str:
    return tz.tag_of(fp)


def _net_kinds(static: BoardStatic, facts: Mapping[str, Any]) -> dict[str, str]:
    """Net kind from the facts; a net they do not list is classified here the same way."""
    kinds: dict[str, str] = {}
    for n in facts.get("nets") or ():
        if isinstance(n, Mapping):
            kinds[str(n.get("name"))] = str(n.get("kind"))  # pyright: ignore[reportUnknownArgumentType]
    pads: dict[str, list[tuple[Footprint, Any]]] = {}
    for fp in static.footprints:
        for p in fp.pads:
            if p.net is not None and p.net not in kinds:
                pads.setdefault(p.net, []).append((fp, p))
    for net in sorted(pads):
        kinds[net] = fx.classify_net(net, pads[net])[0]
    return kinds


def _roles(static: BoardStatic, facts: Mapping[str, Any]) -> list[str]:
    given: dict[str, str] = {}
    for c in facts.get("components") or ():
        if isinstance(c, Mapping):
            given[str(c.get("id"))] = str(c.get("role") or "")  # pyright: ignore[reportUnknownArgumentType]
    return [given.get(fp.key) or fx.classify_role(fp) or "" for fp in static.footprints]


def _domain(fp: Footprint, role: str, rails: Sequence[str]) -> str | None:
    if role == "ic" and dm.regulator_kind(fp.pads) is not None:
        return "power"
    return dm.rail_domain(rails) or dm.sheet_domain(fp)


def _sheets(static: BoardStatic) -> tuple[Sheet, ...]:
    count: dict[str, int] = {}
    names: dict[str, str] = {}
    for fp in static.footprints:
        p = sheet_path(fp)
        count[p] = count.get(p, 0) + 1
        if not names.get(p):
            names[p] = sheet_name(fp)
    out: list[Sheet] = []
    for p in sorted(count):
        parent: str | None = None
        if p:
            anc = p.rsplit("/", 1)[0]
            while anc and anc not in count:
                anc = anc.rsplit("/", 1)[0]
            parent = anc if anc in count else None
        out.append(Sheet(p, names.get(p, ""), parent, count[p]))
    return tuple(out)


# --------------------------------------------------------------------------- the graph


def build_graph(
    static: BoardStatic, facts: Mapping[str, Any], intent: Mapping[str, Any], params: Params
) -> Graph:
    fps = static.footprints
    kinds = _net_kinds(static, facts)
    roles = _roles(static, facts)
    on_net: dict[str, list[int]] = {}
    net_pads: dict[str, list[tuple[Footprint, Any]]] = {}
    for r, fp in enumerate(fps):
        for net in sorted({p.net for p in fp.pads if p.net is not None}):
            on_net.setdefault(net, []).append(r)
        for p in fp.pads:
            if p.net is not None:
                net_pads.setdefault(p.net, []).append((fp, p))
    rail_kinds = ("power", "ground")
    expanders = _expanders(static, roles)
    mpns: dict[str, str] = {}
    for c in facts.get("components") or ():
        if isinstance(c, Mapping) and c.get("mpn"):
            mpns[str(c.get("id"))] = str(c.get("mpn"))  # pyright: ignore[reportUnknownArgumentType]

    nodes: list[Node] = []
    for r, fp in enumerate(fps):
        rails = tuple(
            sorted({p.net for p in fp.pads if p.net is not None and kinds.get(p.net) in rail_kinds})
        )
        value = (fp.field("Value") or "").strip()
        nodes.append(
            Node(r, fp.ref, "" if value == "~" else value, roles[r], _domain(fp, roles[r], rails),
                 sheet_path(fp), part_area(fp), rails, mpns.get(fp.key, ""), _tag(fp), _size(fp))
        )  # fmt: skip

    edges: dict[tuple[int, int], int] = {}
    per_net: dict[tuple[int, int], dict[str, int]] = {}
    wide: list[tuple[str, int]] = []
    control: dict[str, str] = {}
    for net in sorted(on_net):
        rows = on_net[net]
        if kinds.get(net) != "signal" or len(rows) < 2:
            continue
        why = _control(net, net_pads.get(net, ()), expanders)
        if why:
            control[net] = why
        if len(rows) > FANOUT_MAX:
            wide.append((net, len(rows)))
            continue
        w = WEIGHT_UNIT // (len(rows) - 1)
        if why:
            w = w * CONTROL_PERMILLE // 1000
        for i, a in enumerate(rows):
            for b in rows[i + 1 :]:
                edges[(a, b)] = edges.get((a, b), 0) + w
                per_net.setdefault((a, b), {})[net] = w
    edge_nets = {k: _top(v) for k, v in per_net.items()}

    rails_out = tuple(
        Rail(net, kinds[net], dm.rail_domain([net]), tuple(on_net[net]))
        for net in sorted(on_net)
        if kinds.get(net) in rail_kinds
    )

    deps, masters, loose, mech = _dependencies(static, facts, intent, params, kinds, roles, on_net)
    tree = {m: m for m in masters}
    tree.update({s: d.master for s, d in deps.items()})
    links: dict[tuple[int, int], int] = {}
    lnets: dict[tuple[int, int], dict[str, int]] = {}
    for (a, b), w in edges.items():
        ta, tb = tree.get(a), tree.get(b)
        if ta is None or tb is None or ta == tb:
            continue
        key = (ta, tb) if ta < tb else (tb, ta)
        links[key] = links.get(key, 0) + w
        acc = lnets.setdefault(key, {})
        for net, nw in per_net[(a, b)].items():
            acc[net] = acc.get(net, 0) + nw
    return Graph(
        nodes=tuple(nodes), edges=edges, edge_nets=edge_nets, wide_nets=tuple(wide), rails=rails_out,
        deps=deps, masters=masters, loose=loose, mechanical=mech, links=links,
        link_nets={k: _top(v) for k, v in lnets.items()}, sheets=_sheets(static), tree=tree,
        control=control,
    )  # fmt: skip


def _top(weights: Mapping[str, int], n: int = 3) -> tuple[str, ...]:
    return tuple(k for k, _ in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))[:n])


# --------------------------------------------------------------------------- dependencies


def _dependencies(
    static: BoardStatic,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any],
    params: Params,
    kinds: Mapping[str, str],
    roles: Sequence[str],
    on_net: Mapping[str, Sequence[int]],
) -> tuple[dict[int, Dep], tuple[int, ...], dict[int, str], tuple[int, ...]]:
    fps = static.footprints
    mech = {r for r, role in enumerate(roles) if role == "mechanical"}
    ts = tz.derive_ties(static, facts, intent, params)
    ties = [t for t in ts.ties if t.sat not in mech and t.seed not in mech]  # the categories stay disjoint
    alts: dict[int, set[int]] = {}
    for t in ts.lost:
        if t.lost and t.to is not None and t.seed not in mech:
            alts.setdefault(t.sat, set()).add(t.seed)
    deps: dict[int, Dep] = {}
    for t in ties:
        conf = "high" if t.rank in _HIGH_RANKS else "medium"
        deps[t.sat] = Dep(t.sat, t.seed, f"{t.rule}:{t.via}", conf, ())
    # a tie may hang a part under a part another tie hangs elsewhere: follow to the top; a chain that
    # comes back (no top) drops the tie and the part is placed like an untied one below
    for s in sorted(deps, key=lambda r: fps[r].key):
        d = deps[s]
        top, seen = d.master, {s}
        while top in deps and top not in seen:
            seen.add(top)
            top = deps[top].master
        if top == s or top in deps:
            del deps[s]
        elif top != d.master:
            deps[s] = Dep(s, top, d.why, d.conf, ())
    mset = (
        (
            {r for r, role in enumerate(roles) if role in MASTER_ROLES}
            | {r for r, fp in enumerate(fps) if roles[r] == "" and len(fp.pads) >= 3}
            | {d.master for d in deps.values()}
        )
        - set(deps)
        - mech
    )
    masters = sorted(mset, key=lambda r: fps[r].key)
    for s, d in list(deps.items()):
        others = tuple(
            sorted(
                {m for a in alts.get(s, ()) if (m := _top_of(deps, a)) in mset} - {d.master},
                key=lambda r: fps[r].key,
            )
        )
        if others:
            deps[s] = Dep(s, d.master, d.why, d.conf, others)

    h = _Heuristics(static, kinds, roles, on_net, mset, deps)
    loose: dict[int, str] = {}
    guessed: set[int] = set()
    for r in range(len(fps)):
        if r in deps or r in mset or r in mech:
            continue
        got = h.place(r)
        if isinstance(got, Dep):
            deps[r] = got
            guessed.add(r)
        else:
            loose[r] = got
    for r, d in sorted(h.extra.items()):  # LED resistors found through their LED win over a net guess
        if r in loose or r in guessed:
            loose.pop(r, None)
            deps[r] = d
    return deps, tuple(masters), loose, tuple(sorted(mech))


def _top_of(deps: Mapping[int, Dep], r: int) -> int:
    d = deps.get(r)
    return r if d is None else d.master


class _Heuristics:
    """Masters for the support parts no placement tie takes, from the netlist alone."""

    def __init__(
        self,
        static: BoardStatic,
        kinds: Mapping[str, str],
        roles: Sequence[str],
        on_net: Mapping[str, Sequence[int]],
        masters: set[int],
        deps: Mapping[int, Dep],
    ) -> None:
        self.fps = static.footprints
        self.kinds = kinds
        self.roles = roles
        self.on_net = on_net
        self.masters = masters
        self.deps = deps
        self.extra: dict[int, Dep] = {}

    def _signal(self, net: str | None) -> bool:
        return net is not None and self.kinds.get(net, "signal") == "signal"

    def _owners(self, net: str, skip: int) -> dict[int, int]:
        """Masters reachable from ``net`` through nets of passives only, ``row -> hops`` (0: on the net).
        A dependent found on the way counts as its master."""
        out: dict[int, int] = {}
        seen_nets = {net}
        frontier = [net]
        for hop in range(HOPS + 1):
            nxt: list[str] = []
            for n in frontier:
                for r in self.on_net.get(n, ()):
                    if r == skip:
                        continue
                    m = r if r in self.masters else (self.deps[r].master if r in self.deps else None)
                    if m is not None and m != skip:
                        out.setdefault(m, hop)
                    elif r not in self.masters and self.roles[r] in _SUPPORT_ROLES:
                        for p in self.fps[r].pads:
                            if self._signal(p.net) and p.net not in seen_nets:
                                seen_nets.add(p.net)  # pyright: ignore[reportArgumentType]
                                nxt.append(p.net)  # pyright: ignore[reportArgumentType]
            if out:
                return out
            frontier = sorted(nxt)
        return out

    def _pick(
        self, r: int, cands: Mapping[int, int], prefer_conn: bool = False
    ) -> tuple[int, tuple[int, ...]]:
        mine = sheet_path(self.fps[r])

        def key(m: int) -> tuple[Any, ...]:
            role = self.roles[m]
            rank = _ROLE_RANK.get(role, 3)
            if prefer_conn:
                rank = -1 if role == "connector" else rank
            return (
                cands[m],
                sheet_path(self.fps[m]) != mine,
                rank,
                natural(self.fps[m].ref),
                self.fps[m].key,
            )

        order = sorted(cands, key=key)
        return order[0], tuple(order[1:])

    def _dep(
        self, r: int, cands: Mapping[int, int], why: str, prefer_conn: bool = False, guess: bool = False
    ) -> Dep:
        """``medium``: one candidate, on the part's own net and sheet; else, and for a ``guess``, ``low``."""
        m, rest = self._pick(r, cands, prefer_conn)
        same = sheet_path(self.fps[m]) == sheet_path(self.fps[r])
        conf = "medium" if not guess and not rest and same and cands[m] == 0 else "low"
        return Dep(r, m, why, conf, rest)

    def place(self, r: int) -> Dep | str:
        fp = self.fps[r]
        role = self.roles[r]
        if role not in _SUPPORT_ROLES and role != "":
            return "no master found"
        nets = sorted({p.net for p in fp.pads if p.net is not None})
        sig = [n for n in nets if self._signal(n)]
        rails = [n for n in nets if self.kinds.get(n) in ("power", "ground")]
        if not sig:
            return "on rails only" if rails else "no nets"
        if role == "diode" and (_LED.search(fp.lib_id) or fp.ref.upper().startswith("LED")):
            return self._led(r, sig)
        cands: dict[int, int] = {}
        for n in sig:
            for m, hop in self._owners(n, r).items():
                cands[m] = min(hop, cands.get(m, hop))
        if not cands:
            return "no owner on its nets"
        short = sig[0].rsplit("/", 1)[-1]
        if len(sig) == 1 and rails:
            what = {"diode": "clamp", "test_point": "test point"}.get(role, "")
            if not what:
                kind = _kind(fp)
                up = any(self.kinds.get(n) == "power" for n in rails)
                what = {"res": "pull-up" if up else "pull-down", "cap": "filter cap"}.get(kind, "shunt")
            return self._dep(r, cands, f"{what} {short}", prefer_conn=role == "diode")
        if len(sig) == 1:
            return self._dep(r, cands, f"on {short}")
        if role == "diode":
            return self._dep(r, cands, "clamp on lines", prefer_conn=True)
        drv = {m: h for m, h in cands.items() if self._drives(m, sig)}
        if drv:  # a part between two masters' nets: which one it serves is a guess
            return self._dep(r, drv, "series at driver", guess=len(cands) > 1)
        return self._dep(r, cands, "series " + "/".join(n.rsplit("/", 1)[-1] for n in sig[:2]))

    def _drives(self, m: int, nets: Sequence[str]) -> bool:
        return any(p.net in nets and p.pintype in ("output", "power_out") for p in self.fps[m].pads)

    def _led(self, r: int, sig: Sequence[str]) -> Dep | str:
        """An LED: the master on its signal net, else through its series resistor; the resistor goes with
        it."""
        direct: dict[int, int] = {}
        via: dict[int, int] = {}
        resistor: int | None = None
        for n in sig:
            for x in self.on_net.get(n, ()):
                if x == r:
                    continue
                m = x if x in self.masters else (self.deps[x].master if x in self.deps else None)
                if m is not None:
                    direct[m] = 0
                elif _kind(self.fps[x]) == "res" and x not in self.deps:
                    resistor = x if resistor is None else min(resistor, x, key=lambda y: self.fps[y].key)
        if not direct and resistor is not None:
            far = [p.net for p in self.fps[resistor].pads if p.net is not None and p.net not in sig]
            for n in far:
                if self._signal(n):
                    for x in self.on_net.get(n, ()):
                        m = x if x in self.masters else (self.deps[x].master if x in self.deps else None)
                        if m is not None and x not in (r, resistor):
                            via[m] = 0
        cands = direct or via
        if not cands:
            return "LED without a driver (indicator on a rail)"
        d = self._dep(r, cands, "LED")
        if resistor is not None and not direct:
            self.extra[resistor] = Dep(resistor, d.master, f"LED {self.fps[r].ref} resistor", d.conf, d.alts)
        return d


def _kind(fp: Footprint) -> str:
    m = re.match(r"[A-Za-z]+", fp.ref)
    prefix = m.group(0).upper() if m else ""
    lib = fp.lib_id.lower()
    if prefix == "C" or lib.startswith("capacitor"):
        return "cap"
    if prefix in ("R", "RN") or lib.startswith("resistor"):
        return "res"
    if prefix in ("L", "FB") or lib.startswith("inductor"):
        return "ind"
    return ""


# --------------------------------------------------------------------------- candidate clusters


def candidate_clusters(
    g: Graph, static: BoardStatic, params: Params, box: tuple[int, int, int, int] | None = None
) -> tuple[Cluster, ...]:
    """Agglomerative clusters of master trees (``CLUSTERING``); only those of two masters or more."""
    fps = static.footprints
    members: dict[int, list[int]] = {m: [m] for m in g.masters}
    rows: dict[int, set[int]] = {m: {m, *g.dependents(m)} for m in g.masters}
    sheets: dict[int, set[str]] = {m: {g.nodes[m].sheet} for m in g.masters}
    links: dict[int, dict[int, int]] = {m: {} for m in g.masters}
    for (a, b), w in g.links.items():
        links[a][b] = w
        links[b][a] = w
    short = min(box[2] - box[0], box[3] - box[1]) if box is not None else None
    area = {m: sum(g.nodes[r].area_nm2 for r in rows[m]) for m in g.masters}
    """Running body area of each cluster: the width test is one square root per candidate pair."""
    ver = dict.fromkeys(g.masters, 0)
    heap: list[tuple[int, str, str, int, int, int, int]] = []

    def push(a: int, b: int) -> None:
        if fps[b].key < fps[a].key:
            a, b = b, a
        s = links[a][b] // min(len(members[a]), len(members[b]))
        heapq.heappush(heap, (-s, fps[a].key, fps[b].key, a, b, ver[a], ver[b]))

    for a in links:
        for b in links[a]:
            if fps[a].key < fps[b].key:
                push(a, b)
    # the greedy merge of the best eligible pair, by a heap: an entry is stale once either cluster changed
    # (its newer entry is in the heap); a pair found ineligible stays so until one of them changes
    while heap:
        neg, _, _, a, b, va, vb = heapq.heappop(heap)
        if a not in members or b not in members or ver[a] != va or ver[b] != vb:
            continue
        if -neg < (CROSS_SHEET_MIN if sheets[a] != sheets[b] else MERGE_MIN):
            continue
        if len(rows[a]) + len(rows[b]) > CLUSTER_MAX_PARTS:
            continue
        if short is not None:
            width = isqrt((area[a] + area[b]) * params.area_factor_permille // 1000)
            if width * 1000 > params.split_max_body_share_permille * short:
                continue
        members[a].extend(members.pop(b))
        rows[a] |= rows.pop(b)
        sheets[a] |= sheets.pop(b)
        area[a] += area.pop(b)
        ver[a] += 1
        for c, w in links.pop(b).items():
            if c == a:
                continue
            links[c].pop(b, None)
            links[a][c] = links[a].get(c, 0) + w
            links[c][a] = links[a][c]
        links[a].pop(b, None)
        for c in sorted(links[a], key=lambda r: fps[r].key):
            push(a, c)

    def seed_of(ms: list[int]) -> int:
        return min(ms, key=lambda m: (_ROLE_RANK.get(g.nodes[m].role, 3), -len(fps[m].pads), fps[m].key))

    groups = sorted((k for k in members if len(members[k]) > 1), key=lambda k: fps[seed_of(members[k])].key)
    names = {k: f"k{i + 1}" for i, k in enumerate(groups)}
    out: list[Cluster] = []
    for k in groups:
        ms = members[k]
        inside = set(ms)
        nets: dict[str, int] = {}
        for i, a in enumerate(sorted(ms)):
            for b in sorted(ms)[i + 1 :]:
                for n in g.link_nets.get((a, b), ()):
                    nets[n] = nets.get(n, 0) + g.links[(a, b)]
        outside = sorted(
            ((names.get(c, fps[c].ref), w) for c, w in links[k].items() if c not in inside),
            key=lambda t: (-t[1], t[0]),
        )[:3]
        out.append(
            Cluster(
                id=names[k], seed=seed_of(ms), masters=tuple(sorted(ms, key=lambda m: natural(fps[m].ref))),
                rows=tuple(sorted(rows[k], key=lambda r: natural(fps[r].ref))),
                area_nm2=sum(g.nodes[r].area_nm2 for r in rows[k]), sheets=tuple(sorted(sheets[k])),
                outside=tuple(outside), nets=_top(nets),
            )
        )  # fmt: skip
    return tuple(out)


# --------------------------------------------------------------------------- views (I/O: mm, decimal weights)


def w_out(w: int) -> float:
    """A weight for output: nets, two decimals."""
    return round(w / WEIGHT_UNIT, 2)


def mm2(area_nm2: int) -> float:
    return round(area_nm2 / 1e12, 1)


def sheet_label(g: Graph, path: str) -> str:
    for s in g.sheets:
        if s.path == path:
            return s.name or (path.rsplit("/", 1)[-1][:8] if path else "root")
    return path.rsplit("/", 1)[-1][:8] if path else "root"


def summary(g: Graph, static: BoardStatic) -> dict[str, Any]:
    """Counts, the scheme, the sheet tree and the rails: the first thing a planner reads."""
    conf: dict[str, int] = {}
    for d in g.deps.values():
        conf[d.conf] = conf.get(d.conf, 0) + 1
    return {
        "schema": SCHEMA,
        "weighting": WEIGHTING,
        "parts": len(g.nodes),
        "masters": len(g.masters),
        "dependents": len(g.deps),
        "dependents_by_conf": dict(sorted(conf.items())),
        "loose": len(g.loose),
        "mechanical": len(g.mechanical),
        "edges": len(g.edges),
        "rails_n": len(g.rails),
        "wide_nets": [f"{n}({k})" for n, k in g.wide_nets[:10]],
        "control": {
            "rule": CONTROL,
            "nets": len(g.control),
            "first": [f"{g.net_label(n)} ({w})" for n, w in sorted(g.control.items())[:10]],
        },
        "sheets": sheet_rows(g),
        "rails": rail_rows(g, static)[:20],
    }


def sheet_rows(g: Graph) -> list[dict[str, Any]]:
    by_path = {s.path: s for s in g.sheets}
    out: list[dict[str, Any]] = []
    for s in g.sheets:
        row: dict[str, Any] = {"sheet": sheet_label(g, s.path), "parts": s.parts}
        if s.parent is not None:
            row["parent"] = sheet_label(g, by_path[s.parent].path)
        out.append(row)
    return out


def rail_rows(g: Graph, static: BoardStatic) -> list[dict[str, Any]]:
    """Rails by fan-out, largest first: net, kind, domain, parts."""
    rows = sorted(g.rails, key=lambda r: (-len(r.rows), r.net))
    out: list[dict[str, Any]] = []
    for r in rows:
        row: dict[str, Any] = {"net": r.net, "kind": r.kind, "parts": len(r.rows)}
        if r.domain:
            row["domain"] = r.domain
        out.append(row)
    return out


PIN_NETS_MAX: Final = 3
"""Parts with at most this many pins show their pin nets in the views (a diode, a jumper, a net tie)."""


def pin_nets(g: Graph, fp: Footprint) -> str:
    """``K=+15V A=AVDD12``: each pin (its short function name, else its number) and its net, for a part of
    at most ``PIN_NETS_MAX`` pins; ``""`` for a larger part."""
    seen: dict[str, str] = {}
    for p in fp.pads:
        if p.number in seen:
            continue
        fn = re.sub(r"_\d+$", "", (p.pinfunction or "").strip())  # KiCad's "K_1": the pin number suffix
        name = fn if fn and len(fn) <= 8 and " " not in fn else str(p.number)
        seen[str(p.number)] = f"{name}={g.net_label(p.net) if p.net else '-'}"
    if not 2 <= len(seen) <= PIN_NETS_MAX:
        return ""
    return " ".join(seen.values())


def forest_rows(
    g: Graph, static: BoardStatic, refs: Sequence[str] = (), sheet: str | None = None
) -> list[dict[str, Any]]:
    """One row per master: ``{m, id, role, domain, sheet, mm2, pins?, deps: ["C1 100n 0402
    PROX-DECAP:sole_ic", ...], links: ["U2 2.0", ...]}`` (``id``: value or part number, size class, ``[tag]``;
    ``pins``: pin nets of a part of 2 or 3 pins), by sheet then reference; then one row of loose parts per
    sheet (a part of 2 or 3 pins with its pin nets)."""
    fps = static.footprints
    want = set(refs)
    out: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    mlinks: dict[int, list[tuple[int, int]]] = {}
    for (a, b), w in g.links.items():
        mlinks.setdefault(a, []).append((b, w))
        mlinks.setdefault(b, []).append((a, w))
    for m in g.masters:
        n = g.nodes[m]
        deps = g.dependents(m)
        if want and n.ref not in want and not want & {fps[d].ref for d in deps}:
            continue
        label = sheet_label(g, n.sheet)
        if sheet and sheet != label:
            continue
        row: dict[str, Any] = {"m": n.ref}
        for k, v in (("id", n.ident()), ("role", n.role), ("domain", n.domain)):
            if v:
                row[k] = v
        row["sheet"] = label
        pins = pin_nets(g, fps[m])
        if pins:
            row["pins"] = pins
        tree_area = n.area_nm2 + sum(g.nodes[d].area_nm2 for d in deps)
        row["mm2"] = mm2(tree_area)
        row["deps"] = [_dep_text(g, fps, g.deps[d]) for d in deps]
        ls = sorted(mlinks.get(m, ()), key=lambda t: (-t[1], natural(fps[t[0]].ref)))
        if ls:
            row["links"] = [f"{fps[o].ref} {w_out(w)}" for o, w in ls[:6]]
            if len(ls) > 6:
                row["links_more"] = len(ls) - 6
        out.append((n.sheet, natural(n.ref), row))
    out.sort(key=lambda t: (t[0], t[1]))
    rows = [t[2] for t in out]
    loose: dict[str, list[str]] = {}
    for r in sorted(g.loose, key=lambda r: natural(fps[r].ref)):
        if want and fps[r].ref not in want:
            continue
        label = sheet_label(g, g.nodes[r].sheet)
        if sheet and sheet != label:
            continue
        text = " ".join(x for x in (fps[r].ref, g.nodes[r].ident(), pin_nets(g, fps[r])) if x)
        loose.setdefault(label, []).append(f"{text} ({g.loose[r]})")
    for label in sorted(loose):
        rows.append({"loose": label, "parts": loose[label]})
    return rows


def _dep_text(g: Graph, fps: Sequence[Footprint], d: Dep) -> str:
    ident = g.nodes[d.sat].ident()
    text = f"{fps[d.sat].ref} {ident + ' ' if ident else ''}{d.why}"
    if d.conf != "high":
        text += f" ~{d.conf}"
    if d.alts:
        text += " alt " + ",".join(fps[a].ref for a in d.alts[:3]) + ("+" if len(d.alts) > 3 else "")
    return text


def text_lines(
    g: Graph, static: BoardStatic, refs: Sequence[str] = (), sheet: str | None = None
) -> list[str]:
    """The forest as indented text: a line per sheet, a line per master (identity, role, domain, area,
    links), two spaces and a line per dependent (identity, why, ``~medium``/``~low``, ``alt``)."""
    lines: list[str] = []
    cur: str | None = None
    for row in forest_rows(g, static, refs, sheet):
        if "loose" in row:
            lines.append(f"[loose {row['loose']}] " + "; ".join(row["parts"]))
            continue
        if row["sheet"] != cur:
            cur = row["sheet"]
            lines.append(f"# {cur}")
        head = " ".join(str(row[k]) for k in ("m", "id", "role", "domain") if row.get(k))
        head += f" {row['mm2']}mm2"
        if row.get("pins"):
            head += f" {{{row['pins']}}}"
        if row.get("links"):
            head += (
                " | " + ", ".join(row["links"]) + (f" +{row['links_more']}" if row.get("links_more") else "")
            )
        lines.append(head)
        lines.extend(f"  {d}" for d in row["deps"])
    return lines


def edge_rows(g: Graph, static: BoardStatic, refs: Sequence[str] = ()) -> list[dict[str, Any]]:
    """Part-to-part edges, heaviest first: ``{a, b, w, nets}``; with ``refs`` only edges touching them."""
    fps = static.footprints
    want = set(refs)
    rows = [
        (a, b, w) for (a, b), w in g.edges.items() if not want or fps[a].ref in want or fps[b].ref in want
    ]
    rows.sort(key=lambda t: (-t[2], natural(fps[t[0]].ref), natural(fps[t[1]].ref)))
    return [
        {
            "a": fps[a].ref,
            "b": fps[b].ref,
            "w": w_out(w),
            "nets": [g.net_label(n) for n in g.edge_nets[(a, b)]],
        }
        for a, b, w in rows
    ]


def block_rows(
    g: Graph, static: BoardStatic, home: Mapping[int, str], limit: int | None = None
) -> list[dict[str, Any]]:
    """The graph at block level: per pair of groups (``home``: row -> group id) the summed edge weight
    between their parts and the heaviest nets, heaviest first: ``{a, b, w, nets}``. Parts with no group are
    left out."""
    del static
    w: dict[tuple[str, str], int] = {}
    nets: dict[tuple[str, str], dict[str, int]] = {}
    for (a, b), x in g.edges.items():
        ha, hb = home.get(a), home.get(b)
        if ha is None or hb is None or ha == hb:
            continue
        k = (ha, hb) if ha < hb else (hb, ha)
        w[k] = w.get(k, 0) + x
        acc = nets.setdefault(k, {})
        for n in g.edge_nets[(a, b)]:
            acc[n] = acc.get(n, 0) + x
    keys = sorted(w, key=lambda k: (-w[k], k))[:limit]
    return [
        {"a": k[0], "b": k[1], "w": w_out(w[k]), "nets": [g.net_label(n) for n in _top(nets[k])]}
        for k in keys
    ]


def cluster_rows(g: Graph, static: BoardStatic, clusters: Sequence[Cluster]) -> list[dict[str, Any]]:
    fps = static.footprints
    out: list[dict[str, Any]] = []
    for c in clusters:
        sheets = [sheet_label(g, s) for s in c.sheets]
        reason = f"{len(c.masters)} masters tied by signal nets"
        if c.nets:
            reason += " (" + ", ".join(g.net_label(n) for n in c.nets) + ")"
        reason += "; one sheet" if len(sheets) == 1 else "; across sheets by strong links"
        out.append({
            "id": c.id, "seed": fps[c.seed].ref, "masters": [fps[m].ref for m in c.masters],
            "parts": len(c.rows), "mm2": mm2(c.area_nm2), "sheets": sheets,
            "outside": [f"{k} {w_out(w)}" for k, w in c.outside], "reason": reason,
        })  # fmt: skip
    return out
