"""The one reader of the per-net speed and noise records (``net_signals``) and the one definition of a net's
speed rank. Pure: reads the intent and the board, writes nothing (I-11).

A record names nets and gives integer facts about them: the fastest edge in ps, the toggle rate in kHz, for a
victim the band that must stay clean (kHz) and the noise it tolerates (uV), for an aggressor the voltage step
of an edge (mV). Each number carries a basis (``datasheet``, ``intent`` or ``heuristic``) and, for the first
two, a citation. A field a record leaves out is unknown, never zero.

Reading rules (one place, so lint, the router and the planner agree):

* approved entries only; a proposed or rejected entry is not read;
* globs resolve in net-name order, and a name that matches no net is a context unknown;
* a net in two records keeps the conservative value per field (smallest ``edge_rise_ps`` and
  ``noise_tolerance_uv``, largest ``swing_mv``, ``toggle_khz`` and ``bandwidth_khz``) and the context says
  which two records met;
* a victim field (``bandwidth_khz``, ``noise_tolerance_uv``) counts only with basis ``datasheet``: it is never
  guessed, so a victim without it is unknown, and an unknown victim is treated as intolerant
  (:func:`intolerant`).

The speed rank (:func:`speed_rank`) is the order in which the router lets nets yield and the lint scopes read
speed: 3 fast, 2 medium, 1 slow, 0 quiet. The step sizes and the per-category defaults below are HEURISTIC
(from memory, unverified, open question) and stay so until a person approves other values.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from copperlint.core.model import BoardStatic
from copperlint.rules.base import Param, RuleContext, Unknown
from copperlint.rules.builtin._clock import read_clocks
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.builtin._mixed import (
    expand_nets,
    net_domains,
    net_of,
    quiet,
    read_converters,
)
from copperlint.rules.builtin._prox import as_list
from copperlint.rules.builtin._return_common import SCOPE_KINDS, net_kinds, plane_nets, scope_nets

SECTION: Final = "net_signals"
ROLES: Final = ("aggressor", "victim", "both")
BASES: Final = ("datasheet", "intent", "heuristic")
FIELDS: Final = ("edge_rise_ps", "toggle_khz", "bandwidth_khz", "swing_mv", "noise_tolerance_uv")
VICTIM_FIELDS: Final = ("bandwidth_khz", "noise_tolerance_uv")
"""Read only with basis ``datasheet``: a victim's band and tolerance are never guessed."""
MINIMUM: Final = {
    "edge_rise_ps": 1,
    "toggle_khz": 0,
    "bandwidth_khz": 0,
    "swing_mv": 1,
    "noise_tolerance_uv": 1,
}

# --------------------------------------------------------------------------- heuristic defaults

FAST_MAX_PS: Final = 1000
"""HEURISTIC. An edge of at most this many ps ranks fast (3): about where return-path care is routine."""
MEDIUM_MAX_PS: Final = 10000
"""HEURISTIC. An edge of at most this many ps ranks medium (2); a slower one ranks slow (1)."""
KNEE_NUMERATOR: Final = 350_000_000
"""``knee_khz = KNEE_NUMERATOR // edge_rise_ps`` (0.35 / t_r with t_r in ps, f in kHz)."""

CAT_CLOCK_STATED: Final = "clock_stated"
CAT_FAST: Final = "fast"
CAT_MEDIUM: Final = "medium"
CAT_SLOW: Final = "slow"
HEURISTIC_EDGE_PS: Final = {CAT_FAST: 500, CAT_MEDIUM: 2000, CAT_SLOW: 20000}
"""HEURISTIC edge time per category. ``fast``: a clock source with no stated rise time, ``high_speed`` class,
usb2 / usb3 / pcie / hdmi / lvds / mipi_dphy / jesd204 / ethernet_mdi interfaces, differential pairs.
``medium``: spi interfaces, converter digital and clock pins. ``slow``: other digital nets."""
HEURISTIC_RAIL_MV: Final = 3300
"""HEURISTIC swing when no I/O rail is known."""

FAST_PROFILES: Final = frozenset(
    {"usb2", "usb3", "pcie", "hdmi", "lvds", "mipi_dphy", "jesd204", "ethernet_mdi"}
)
MEDIUM_PROFILES: Final = frozenset({"spi"})
_PROFILE = re.compile(r"^builtin:([a-z][a-z0-9_]*)@[0-9]+$")


def default_record(
    category: str,
    *,
    clock_id: str | None = None,
    rise_time_ns: float | None = None,
    io_rail_mv: int | None = None,
    io_rail_cite: str | None = None,
) -> dict[str, Any]:
    """The fields (without ``id``, ``nets``, ``provenance`` and ``status``) a planner proposes for an
    aggressor net of ``category``. Every number is heuristic unless it comes from the intent: a ``clocks``
    entry's stated rise time (``clock_id``) and an I/O rail the intent gives (``io_rail_cite`` names the
    entry). A victim gets no defaults: its fields come from a datasheet or stay unknown."""
    basis: dict[str, str] = {}
    cite: dict[str, str] = {}
    if category == CAT_CLOCK_STATED and rise_time_ns is not None and clock_id is not None:
        edge = int((Decimal(str(rise_time_ns)) * 1000).to_integral_value())
        basis["edge_rise_ps"], cite["edge_rise_ps"] = "intent", f"clocks/{clock_id}"
    else:
        edge = HEURISTIC_EDGE_PS[CAT_FAST if category == CAT_CLOCK_STATED else category]
        basis["edge_rise_ps"] = "heuristic"
    if io_rail_mv is not None and io_rail_cite:
        swing = io_rail_mv
        basis["swing_mv"], cite["swing_mv"] = "intent", io_rail_cite
    else:
        swing = HEURISTIC_RAIL_MV
        basis["swing_mv"] = "heuristic"
    out: dict[str, Any] = {
        "role": "aggressor",
        "edge_rise_ps": max(1, edge),
        "swing_mv": swing,
        "basis": basis,
    }
    if cite:
        out["cite"] = cite
    return out


def knee_khz(edge_rise_ps: int) -> int:
    """Knee frequency of an edge in kHz, one floor division."""
    return KNEE_NUMERATOR // edge_rise_ps


def rank_of_edge(edge_rise_ps: int) -> int:
    """Speed rank of a digital net from its edge time: 3 fast, 2 medium, 1 slow."""
    return 3 if edge_rise_ps <= FAST_MAX_PS else (2 if edge_rise_ps <= MEDIUM_MAX_PS else 1)


# --------------------------------------------------------------------------- the record


@dataclass(frozen=True, slots=True)
class SignalRec:
    """What the approved records say about one net after the merge. ``None`` is unknown."""

    net: str
    ids: tuple[str, ...]
    role: str | None
    edge_rise_ps: int | None = None
    toggle_khz: int | None = None
    bandwidth_khz: int | None = None
    swing_mv: int | None = None
    noise_tolerance_uv: int | None = None
    basis: tuple[tuple[str, str], ...] = ()
    cite: tuple[tuple[str, str], ...] = ()

    def basis_of(self, field: str) -> str | None:
        return dict(self.basis).get(field)

    def cite_of(self, field: str) -> str | None:
        return dict(self.cite).get(field)

    @property
    def knee_khz(self) -> int | None:
        return None if self.edge_rise_ps is None else knee_khz(self.edge_rise_ps)

    @property
    def heuristic_fields(self) -> tuple[str, ...]:
        """Fields whose number is a heuristic (the window marks them)."""
        return tuple(f for f, b in self.basis if b == "heuristic")


def intolerant(rec: SignalRec | None, *, quiet_net: bool = False) -> bool:
    """Whether a net must be treated as unable to tolerate coupled noise. With no record the answer is
    ``quiet_net``: True for an analog or guard net, False for a plain digital one. A record with
    ``role: victim`` or ``both`` and no datasheet ``noise_tolerance_uv`` is intolerant; a datasheet number
    lifts it; any other record is not."""
    if rec is None:
        return quiet_net
    return rec.role in ("victim", "both") and rec.noise_tolerance_uv is None


def _int(value: object, name: str) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < MINIMUM[name]:
        return None
    return value


@dataclass(frozen=True, slots=True)
class _One:
    eid: str
    role: str | None
    values: tuple[tuple[str, int], ...]
    basis: tuple[tuple[str, str], ...]
    cite: tuple[tuple[str, str], ...]


def _parse(entry: Mapping[str, Any], eid: str, ctx: RuleContext) -> _One:
    basis_in, cite_in = as_map(entry.get("basis")), as_map(entry.get("cite"))
    values: list[tuple[str, int]] = []
    basis: list[tuple[str, str]] = []
    cite: list[tuple[str, str]] = []
    for f in FIELDS:
        v = _int(entry.get(f), f)
        if v is None:
            continue
        b = basis_in.get(f)
        b = b if b in BASES else "heuristic"
        if f in VICTIM_FIELDS and b != "datasheet":
            ctx.unknown(
                "SIGNAL:victim_field_not_datasheet",
                f"net_signals/{eid}: {f} has basis {b}, not datasheet; it is left unknown",
            )
            continue
        values.append((f, v))
        basis.append((f, str(b)))
        c = cite_in.get(f)
        if isinstance(c, str) and c.strip():
            cite.append((f, c))
    role = entry.get("role")
    return _One(eid, role if role in ROLES else None, tuple(values), tuple(basis), tuple(cite))


_PREFER_SMALL: Final = frozenset({"edge_rise_ps", "noise_tolerance_uv"})


def _merge(net: str, ones: list[_One]) -> SignalRec:
    roles = {o.role for o in ones if o.role is not None}
    role = None if not roles else (next(iter(roles)) if len(roles) == 1 else "both")
    chosen: dict[str, int] = {}
    basis: dict[str, str] = {}
    cite: dict[str, str] = {}
    for f in FIELDS:
        best: tuple[int, _One] | None = None
        for o in ones:
            v = dict(o.values).get(f)
            if v is None:
                continue
            if best is None or (v < best[0] if f in _PREFER_SMALL else v > best[0]):
                best = (v, o)
        if best is not None:
            chosen[f] = best[0]
            basis[f] = dict(best[1].basis)[f]
            if f in dict(best[1].cite):
                cite[f] = dict(best[1].cite)[f]
    return SignalRec(
        net,
        tuple(o.eid for o in ones),
        role,
        chosen.get("edge_rise_ps"),
        chosen.get("toggle_khz"),
        chosen.get("bandwidth_khz"),
        chosen.get("swing_mv"),
        chosen.get("noise_tolerance_uv"),
        tuple(sorted(basis.items())),
        tuple(sorted(cite.items())),
    )


def net_signals(static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext) -> dict[str, SignalRec]:
    """The merged record of every net an approved ``net_signals`` entry covers, in net-name order. A net
    pattern that matches no net, a net in two records and a victim field without a datasheet basis are
    reported as context unknowns (kinds ``SIGNAL:...``). Their text names the record (``net_signals/<id>``);
    ``ids`` stays empty, because an unknown's ids are component ids and a record is not a component. Rules
    call this with a quiet context; the lint run reports the notes once, through :func:`record_issues`."""
    per_net: dict[str, list[_One]] = {}
    for n, e in enumerate(approved(intent, SECTION)):
        eid = str(e.get("id", f"{SECTION}{n}"))
        one = _parse(e, eid, ctx)
        for pattern in as_list(e.get("nets")):
            if not expand_nets(static, [pattern]):
                ctx.unknown(
                    "SIGNAL:net_missing",
                    f"net_signals/{eid}: {str(pattern)!r} names no net on the board",
                )
        for net in expand_nets(static, e.get("nets")):
            per_net.setdefault(net, []).append(one)
    out: dict[str, SignalRec] = {}
    for net in sorted(per_net):
        ones = per_net[net]
        if len({o.eid for o in ones}) > 1:
            ids = sorted({o.eid for o in ones})
            ctx.unknown(
                "SIGNAL:net_in_two_records",
                f"{net} is in net_signals/{' and net_signals/'.join(ids)}; the conservative value is used",
                refs=(net,),
            )
        out[net] = _merge(net, ones)
    return out


def record_issues(static: BoardStatic, intent: Mapping[str, Any]) -> tuple[Unknown, ...]:
    """The notes :func:`net_signals` makes about the approved records (kinds ``SIGNAL:...``), for the lint
    run to report once whatever rules run: the records apply to every rule that reads them, so their
    problems do not depend on one rule running. Empty when the intent has no approved ``net_signals``
    entry."""
    if not approved(intent, SECTION):
        return ()
    sink = RuleContext("SIGNAL", 0.0, {})
    net_signals(static, intent, sink)
    return tuple(sink.unknowns)


# --------------------------------------------------------------------------- speed rank


def _profile_nets(static: BoardStatic, intent: Mapping[str, Any], names: frozenset[str]) -> dict[str, str]:
    """Net to profile name of every net an approved ``interfaces`` entry of one of the profiles binds."""
    found: dict[str, str] = {}
    for e in approved(intent, "interfaces"):
        m = _PROFILE.match(str(e.get("profile", "")))
        if m is None or m.group(1) not in names:
            continue
        bind = as_map(e.get("bind"))
        for n in expand_nets(static, bind.get("nets")):
            found.setdefault(n, m.group(1))
        for pair in as_list(bind.get("pairs")):
            for n in expand_nets(static, [as_map(pair).get("p"), as_map(pair).get("n")]):
                found.setdefault(n, m.group(1))
    return found


def _ns_to_ps(rise_time_ns: float) -> int:
    return int((Decimal(str(rise_time_ns)) * 1000).to_integral_value())


def _ranked(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    recs: Mapping[str, SignalRec] | None,
) -> dict[str, tuple[int, str]]:
    """``(rank, source)`` of every net: the one place the precedence of :func:`speed_rank` is written."""
    q = quiet(ctx)
    if recs is None:
        recs = net_signals(static, intent, q)
    kinds = net_kinds(q)
    plane = plane_nets(q, static)
    dom = net_domains(static, intent, q)
    classed: dict[str, str] = {}
    for k, e in enumerate(approved(intent, "net_classes")):
        if e.get("kind") in SCOPE_KINDS:
            for n in expand_nets(static, e.get("nets")):
                classed.setdefault(n, f"class:{e.get('id', f'net_classes{k}')}")
    named: set[str] = set(scope_nets(static, intent, q, plane, "classified")) - set(classed)
    fast: dict[str, str] = dict(classed)
    for n, prof in _profile_nets(static, intent, FAST_PROFILES).items():
        fast.setdefault(n, f"profile:{prof}")
    for k, e in enumerate(approved(intent, "diff_pairs")):
        for n in expand_nets(static, [e.get("p"), e.get("n")]):
            fast.setdefault(n, f"diff_pair:{e.get('id', f'diff_pairs{k}')}")
    named -= set(fast)
    medium: dict[str, str] = {
        n: f"profile:{prof}" for n, prof in _profile_nets(static, intent, MEDIUM_PROFILES).items()
    }
    for c in read_converters(static, intent, q, "SIGNAL"):
        for r in (*c.digital, *c.clock):
            if (n := net_of(static, r)) is not None and n not in dom.ground:
                medium.setdefault(n, f"converter:{c.id}")
    stated: dict[str, tuple[int, str]] = {}
    for clk in read_clocks(static, intent, q, "SIGNAL"):
        nets = {n for r in (*clk.sources, *clk.loads) if (n := net_of(static, r)) is not None}
        nets -= dom.ground
        if clk.rise_time_ns is None:
            for n in sorted(nets):
                fast.setdefault(n, f"clock:{clk.id}")
            continue
        r = rank_of_edge(_ns_to_ps(clk.rise_time_ns))
        for n in sorted(nets):
            if n not in stated or r > stated[n][0]:
                stated[n] = (r, f"clock:{clk.id}")
    guard: set[str] = set()
    for e in approved(intent, "guards"):
        guard.update(
            expand_nets(static, [*as_list(e.get("guarded")), *([e["guard"]] if e.get("guard") else [])])
        )
    quiet_nets = set(dom.analog) | guard
    out: dict[str, tuple[int, str]] = {}
    for n in static.nets:
        name = n.name
        rec = recs.get(name)
        if kinds.get(name, "signal") in ("ground", "power") or name in plane or name in dom.ground:
            out[name] = (0, "quiet")
        elif rec is not None and rec.role == "victim":
            out[name] = (0, "quiet")
        elif name in quiet_nets and not (rec is not None and rec.role == "aggressor"):
            out[name] = (0, "quiet")
        elif rec is not None and rec.edge_rise_ps is not None:
            out[name] = (rank_of_edge(rec.edge_rise_ps), "record:" + "+".join(rec.ids))
        elif name in stated:
            out[name] = stated[name]
        elif name in fast:
            out[name] = (3, fast[name])
        elif name in medium:
            out[name] = (2, medium[name])
        elif name in named:
            out[name] = (3, "name")
        elif name in quiet_nets:
            out[name] = (0, "quiet")
        else:
            out[name] = (1, "default")
    return out


SCOPE_MAX_RISE_PARAM: Final = Param(
    10000,
    "ps",
    "heuristic: a net whose approved net_signals record gives an edge of at most this many ps is judged "
    "as a fast net, besides the nets the classes, pairs and names already pick (the medium bound of the "
    "speed rank); nets with no record keep their scope; a record adds no net it marks a victim, no "
    "analog or guard net it does not mark an aggressor and no ground or power net; plane nets are never "
    "judged",
    minimum=0.0,
)
"""One definition of the record scope parameter shared by RET-PATH, RET-VIA, STACK-REF, HS-BEND and STUB."""


def record_scope(
    static: BoardStatic, intent: Mapping[str, Any], ctx: RuleContext, max_rise_ps: float
) -> frozenset[str]:
    """Nets a return-path or corner rule judges because an approved record says they are fast: the record
    decides the speed rank (source ``record:``), the rank is not quiet, and ``edge_rise_ps`` is at most
    ``max_rise_ps``. Empty when the intent has no approved ``net_signals`` entry. Unknowns of the record
    reading are reported once per lint run (:func:`record_issues`); the context here is a quiet view."""
    if not approved(intent, SECTION):
        return frozenset()
    q = quiet(ctx)
    recs = net_signals(static, intent, q)
    ranked = _ranked(static, intent, q, recs)
    return frozenset(
        n
        for n, (rank, src) in ranked.items()
        if rank > 0
        and src.startswith("record:")
        and (rec := recs.get(n)) is not None
        and rec.edge_rise_ps is not None
        and rec.edge_rise_ps <= max_rise_ps
    )


def speed_ranked(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    recs: Mapping[str, SignalRec] | None = None,
) -> dict[str, tuple[int, str]]:
    """``(rank, source)`` of every net from one evaluation: :func:`speed_rank` with :func:`speed_source`."""
    return _ranked(static, intent, ctx, recs)


def speed_rank(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    recs: Mapping[str, SignalRec] | None = None,
) -> dict[str, int]:
    """Speed rank of every net on the board: 3 fast, 2 medium, 1 slow, 0 quiet (analog, reference, guard,
    ground and power nets, a net whose approved record says ``role: victim`` and an analog or guard net
    unless its record says ``role: aggressor``; a ``both`` merge on such a net stays 0).
    Precedence, first match wins: the record's ``edge_rise_ps`` (<= 1000 ps fast, <= 10000 ps medium, else
    slow); the stated ``rise_time_ns`` of a ``clocks`` entry (same steps); explicit intent (3 for a
    high_speed / clock class, a fast interface profile, a differential pair, a clock with no rise time; 2 for
    a spi interface or a converter digital or clock pin); a fast net name; slow for every other digital or
    classless signal net. A board with no speed information ranks its signal nets 1.
    Speed is a search-order input, never a reported quantity."""
    return {n: r for n, (r, _) in _ranked(static, intent, ctx, recs).items()}


def speed_source(
    static: BoardStatic,
    intent: Mapping[str, Any],
    ctx: RuleContext,
    recs: Mapping[str, SignalRec] | None = None,
) -> dict[str, str]:
    """Why each net has its :func:`speed_rank`, the same precedence: ``record:<id>``, ``clock:<id>``,
    ``class:<id>``, ``profile:<name>``, ``diff_pair:<id>``, ``converter:<id>``, ``name`` (a fast net name),
    ``default`` (slow, no speed information) or ``quiet`` (rank 0)."""
    return {n: src for n, (_, src) in _ranked(static, intent, ctx, recs).items()}
