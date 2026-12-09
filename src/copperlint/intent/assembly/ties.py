# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""Ties: which parts a placement rule binds to a seed, so they may join the seed's leaf. Pure.

Only the sources of ``SOURCES`` make ties; nothing else puts a part into a leaf. A part tied to several
seeds goes to the first by precedence; the losing ties are kept (``Tie.lost``) for the plan card.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, cast

from copperlint.core.model import BoardStatic, Footprint, Pad
from copperlint.intent.assembly import domain as dm
from copperlint.intent.assembly.params import Params
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _decap_home as dh
from copperlint.rules.builtin import _esd_lines as esd
from copperlint.rules.builtin import _mixed as mx
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.tokens import resolve_token

RANK_DECLARED: Final = 0
RANK_POWER: Final = 1
RANK_HOT_LOOP: Final = 2
RANK_CRYSTAL: Final = 3
RANK_ESD: Final = 4
RANK_DEDICATED: Final = 5
"""A part on a net that only one IC pin (and passives) uses: the strongest functional tie of the netlist."""
RANK_REGPIN: Final = 6
"""An input or output capacitor of a regulator, on a net other parts share (``via: regulator_pin:<pin>``)."""
RANK_REGPIN_ALT: Final = 7
"""The other regulators such a capacitor could serve: always lost ties."""
RANK_SOLE_IC: Final = 8
RANK_SHEET: Final = 9
RANK_OTHER: Final = 10
RANK_SHARED: Final = 11
"""A decoupling capacitor of a rail shared by several ICs, given to one of them (``via: shared_rail``)."""
RANK_SHARED_ALT: Final = 12
"""The other ICs that capacitor could serve: always lost ties, kept as the record of the ambiguity."""

SHARED_RAIL: Final = "shared_rail"
TAG: Final = "tag"
"""``via`` of a shared-rail decap given to the IC its designator tag names (``C_D10A`` -> the IC tagged
``U10``)."""
_TAG_FIELD: Final = re.compile(r"^(?!reference$)\w*ref$|^tag$", re.IGNORECASE)
"""A reference-style symbol field (``RptRef``, any field named ``*Ref`` but ``Reference``, or ``Tag``)."""
_CAP_TAG: Final = re.compile(r"^C_([A-Za-z0-9_]+)$")
"""A decap tag that names an IC: ``C_`` and the IC's key. A plain reference such as ``C12`` (a field holding
the part's own or original designator) names no IC: its number matching ``U12`` is a coincidence."""
_IC_TAG: Final = re.compile(r"^(?:U|IC)_?([A-Za-z0-9_]+)$")

SOURCES: Final[tuple[tuple[str, str], ...]] = (
    ("PROX-DECAP", "derive_homes"),
    ("PROX-CRIT", "facts.crystals, proximity_rules"),
    ("PWR-CIN-ORDER", "regulators"),
    ("PSU-AN-LDO", "ldos"),
    ("PWR-GATE-ROUTE", "power_stages"),
    ("REF-TOPO", "references"),
    ("LOOP-AREA", "hot_loops"),
    ("ESD-FIRST", "facts.connectors"),
    ("PSU-AN-FILTER", "filters"),
    ("ACNET-CHECK", "ac_couplings"),
    ("SENSE-PAIR", "sensor_chains"),
)
"""``(rule id, source)`` of every tie the proposer makes; a test checks the rule ids against the registry."""


@dataclass(frozen=True, slots=True)
class Tie:
    sat: int
    """Footprint row of the satellite."""
    seed: int
    """Footprint row of the seed."""
    rule: str
    via: str
    """``declared``, ``sole_ic``, ``sheet``, ``shared_rail``, ``section:<name>``, ``crystal``, ``esd_line``,
    ``regulator_pin:<pin>`` or ``dedicated_pin:<pin>``."""
    rank: int
    pads: tuple[int, ...] = ()
    """Pads of the seed the satellite serves (packing targets), may be empty."""
    lost: bool = False
    to: int | None = None
    """For a lost tie: the seed the satellite went to."""


@dataclass(frozen=True, slots=True)
class TieSet:
    ties: tuple[Tie, ...]
    """Winning ties, sorted by ``(seed, sat)`` rows."""
    lost: tuple[Tie, ...]
    notes: tuple[str, ...]
    dropped: tuple[Tie, ...] = ()
    """Candidate ties ``allow`` refused (a group boundary between satellite and seed), sorted by
    ``(sat, rank, seed, rule)``; they never reach the resolution."""
    held_out: tuple[tuple[int, str, str], ...] = ()
    """Parts left out of every tie on purpose: ``(row, why, detail)`` with ``why`` ``bulk`` (a bulk
    capacitor joins only a regulator or power stage) or ``ambiguous`` (a decap of a rail no IC can be chosen
    for); sorted by row."""


class _FactsCtx:
    def __init__(self, facts: Mapping[str, Any]) -> None:
        self.facts = facts


def _rows(static: BoardStatic, intent: Mapping[str, Any], tokens: list[Any]) -> list[int]:
    out: list[int] = []
    for t in tokens:
        r = resolve_token(static, intent, str(t)) if isinstance(t, str) else None
        if r is not None and r not in out:
            out.append(r)
    return out


def _tok(static: BoardStatic, intent: Mapping[str, Any], entry: Mapping[str, Any], name: str) -> int | None:
    v = entry.get(name)
    return resolve_token(static, intent, v) if isinstance(v, str) else None


def _pin_row(static: BoardStatic, intent: Mapping[str, Any], pin: Any) -> tuple[int, int | None] | None:
    if not isinstance(pin, str):
        return None
    comp, pad = px.split_pin(pin)
    row = resolve_token(static, intent, comp)
    if row is None:
        return None
    return row, px.pad_by_token(static.footprints[row], pad) if pad else None


def _facts_row(static: BoardStatic, ref: Any) -> int | None:
    comp = as_map(ref)
    return static.index.get(str(comp.get("id"))) if comp else None


def derive_ties(
    static: BoardStatic,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any],
    params: Params,
    allow: Callable[[int, int], bool] | None = None,
) -> TieSet:
    """All ties of the board, resolved by precedence. ``allow(sat, seed)`` drops a candidate tie before the
    resolution, so a part whose best home is not allowed falls back to the next one."""
    notes: list[str] = []
    cands: list[Tie] = []
    held_out: list[tuple[int, str, str]] = []
    fps = static.footprints

    def add(
        sat: int | None, seed: int | None, rule: str, via: str, rank: int, pads: tuple[int, ...] = ()
    ) -> None:
        if sat is not None and seed is not None and sat != seed:
            cands.append(Tie(sat, seed, rule, via, rank, pads))

    # PROX-DECAP: class decap only. A bulk capacitor ties only through a PWR rule (regulators below);
    # otherwise it stays loose and joins the power block above.
    klass = {
        r: str(c.get("class"))
        for c in px.as_list(facts.get("decap_candidates"))
        if (r := _facts_row(static, c.get("component"))) is not None
    }
    held_out.extend(
        (r, "bulk", "joins a leaf only through a regulator") for r, k in klass.items() if k == "bulk"
    )
    homes, ambiguous, hnotes = dh.derive_homes(static, intent, facts, netlist=True)
    notes.extend(hnotes)
    for h in homes:
        if klass.get(h.cap) == "bulk":
            continue
        rank = {dh.DECLARED: RANK_DECLARED, dh.SOLE_IC: RANK_SOLE_IC}.get(h.source, RANK_SHEET)
        add(h.cap, h.ic, "PROX-DECAP", h.source, rank, h.pads)
    shared, left, snotes = _shared_rail(static, facts, ambiguous)
    cands.extend(shared)
    notes.extend(snotes)
    pin_ties, pnotes = _pin_ties(static, facts, klass)
    cands.extend(pin_ties)
    notes.extend(pnotes)
    for a in left:
        notes.append(f"{fps[a.cap].ref}: decap of {a.net} is ambiguous between {len(a.ics)} ICs; left loose")
        held_out.append((a.cap, "ambiguous", f"decap of {a.net} between {len(a.ics)} ICs"))

    # PROX-CRIT: facts crystals, then declared entries
    for cr in sorted(
        px.as_list(facts.get("crystals")), key=lambda c: str(as_map(c.get("component")).get("id"))
    ):
        xt = _facts_row(static, cr.get("component"))
        pins = [as_map(p) for p in px.as_list(cr.get("clock_pins"))]
        owners = {static.index.get(str(p.get("id"))) for p in pins}
        owner = next(iter(owners)) if len(owners) == 1 and None not in owners else None
        caps = [_facts_row(static, c) for c in px.as_list(cr.get("load_caps"))]
        if owner is not None:
            pads = tuple(
                sorted(
                    {i for p in pins if (i := px.pad_by_number(fps[owner], str(p.get("pad")))) is not None}
                )
            )
            add(xt, owner, "PROX-CRIT", "crystal", RANK_CRYSTAL, pads)
            for c in caps:
                add(c, owner, "PROX-CRIT", "crystal", RANK_CRYSTAL)
        else:
            for c in caps:
                add(c, xt, "PROX-CRIT", "crystal", RANK_CRYSTAL)
    for e in px.approved_entries(intent, "PROX-CRIT"):
        tgt = as_map(e.get("target"))
        seed = resolve_token(static, intent, str(tgt.get("ref"))) if tgt else None
        add(_tok(static, intent, e, "component"), seed, "PROX-CRIT", "declared", RANK_DECLARED)

    def section(
        name: str,
        rule: str,
        rank: int,
        fn: Callable[[Mapping[str, Any]], tuple[int | None, list[int | None]]],
    ) -> None:
        for e in approved(intent, name):
            seed, sats = fn(e)
            for s in sats:
                add(s, seed, rule, f"section:{name}", rank)

    def regulators(e: Mapping[str, Any]) -> tuple[int | None, list[int | None]]:
        sats: list[int | None] = [_tok(static, intent, e, "inductor")]
        for key in ("input_caps", "output_caps", "divider"):
            sats.extend(_rows(static, intent, px.as_list(e.get(key))))
        return _tok(static, intent, e, "ic"), sats

    def ldos(e: Mapping[str, Any]) -> tuple[int | None, list[int | None]]:
        ic = _tok(static, intent, e, "ic")
        src = _pin_row(static, intent, e.get("source"))
        sats: list[int | None] = []
        for key in ("input_pin", "output_pin", "ground_pin", "feedback_pin"):
            hit = _pin_row(static, intent, e.get(key))
            if hit is not None and hit[0] != ic and (src is None or hit[0] != src[0]):
                sats.append(hit[0])
        return ic, sats

    def stages(e: Mapping[str, Any]) -> tuple[int | None, list[int | None]]:
        sats = [
            _tok(static, intent, g, "resistor") for g in px.as_list(e.get("gates")) if isinstance(g, Mapping)
        ]
        return _tok(static, intent, e, "driver"), sats

    def references(e: Mapping[str, Any]) -> tuple[int | None, list[int | None]]:
        seed = _tok(static, intent, e, "part")
        caps: list[int | None] = list(_rows(static, intent, px.as_list(e.get("caps"))))
        return seed, caps

    def sensors(e: Mapping[str, Any]) -> tuple[int | None, list[int | None]]:
        sats: list[int | None] = [_tok(static, intent, e, "shunt")]
        sats.extend(_rows(static, intent, px.as_list(e.get("filter"))))
        return _tok(static, intent, e, "amp"), sats

    def filters(e: Mapping[str, Any]) -> tuple[int | None, list[int | None]]:
        if e.get("kind") == "psu_filter":
            loads = {r for r in (_pin_row(static, intent, p) for p in px.as_list(e.get("loads"))) if r}
            owners = {r[0] for r in loads}
            return (next(iter(owners)) if len(owners) == 1 else None), [_tok(static, intent, e, "element")]
        hit = _pin_row(static, intent, e.get("target"))
        return (hit[0] if hit else None), list(_rows(static, intent, px.as_list(e.get("components"))))

    def couplings(e: Mapping[str, Any]) -> tuple[int | None, list[int | None]]:
        hit = _pin_row(static, intent, e.get("end_pin"))
        sats: list[int | None] = [_tok(static, intent, e, "cap")]
        sats.extend(_rows(static, intent, px.as_list(e.get("bias_parts"))))
        return (hit[0] if hit else None), sats

    section("regulators", "PWR-CIN-ORDER", RANK_POWER, regulators)
    section("ldos", "PSU-AN-LDO", RANK_POWER, ldos)
    section("power_stages", "PWR-GATE-ROUTE", RANK_POWER, stages)
    section("references", "REF-TOPO", RANK_OTHER, references)
    section("sensor_chains", "SENSE-PAIR", RANK_OTHER, sensors)
    section("filters", "PSU-AN-FILTER", RANK_OTHER, filters)
    section("ac_couplings", "ACNET-CHECK", RANK_OTHER, couplings)

    # LOOP-AREA: the part with most pads among the loop's parts is the seed
    for e in approved(intent, "hot_loops"):
        loop_rows = sorted(
            {h[0] for h in (_pin_row(static, intent, p) for p in px.as_list(e.get("pins"))) if h}
        )
        if len(loop_rows) < 2:
            continue
        seed = min(loop_rows, key=lambda r: (-len(fps[r].pads), fps[r].key))
        for r in loop_rows:
            add(r, seed, "LOOP-AREA", "section:hot_loops", RANK_HOT_LOOP)

    # ESD-FIRST: protection parts on connector lines
    sc = esd.scope(static, intent, cast(RuleContext, _FactsCtx(facts)))
    for p in sc.protection:
        nets = {
            pad.net for pad in fps[p].pads if pad.net is not None and sc.kind(pad.net) not in esd.NON_SIGNAL
        }
        hits = [c for c in sc.connectors if c != p and any(pad.net in nets for pad in fps[c].pads)]
        if hits:
            seed = hits[0]  # connectors sorted by key
            pads = tuple(i for i, pad in enumerate(fps[seed].pads) if pad.net in nets)
            add(p, seed, "ESD-FIRST", "esd_line", RANK_ESD, pads)

    dropped: list[Tie] = []
    if allow is not None:
        kept: list[Tie] = []
        for t in cands:
            (kept if allow(t.sat, t.seed) else dropped).append(t)
        dropped.sort(key=lambda t: (t.sat, t.rank, t.seed, t.rule))
        cands = kept
    ties, lost = _resolve(cands)
    return TieSet(
        tuple(ties),
        tuple(lost),
        tuple(sorted(set(notes))),
        tuple(dropped),
        tuple(sorted(set(held_out))),
    )


def tag_of(fp: Footprint) -> str:
    """The part's reference-style symbol field (``RptRef``), else ``""``."""
    for k, v in sorted(fp.fields):
        if _TAG_FIELD.match(k) and v.strip() and v.strip() != "~":
            return v.strip()
    return ""


def _tag_keys(fp: Footprint) -> set[str]:
    """What names an IC in a capacitor's tag: its tag and its reference without the ``U``/``IC`` prefix
    (``U10`` -> ``10``, ``U_FS`` -> ``FS``); a tag of several units names each (``U5+U8B`` -> ``5``,
    ``8B``)."""
    out: set[str] = set()
    for s in (*tag_of(fp).split("+"), fp.ref):
        m = _IC_TAG.match(s.strip())
        if m:
            out.add(m.group(1).upper())
    return out


def tag_named_ic(static: BoardStatic, cap: int, ics: Sequence[int]) -> int | None:
    """The IC of ``ics`` a decap's designator tag names, else ``None``: the tag is ``C_<x>`` where ``<x>``
    is the IC's key (``_tag_keys``), optionally after a ``D`` (decap) and before one unit letter (``_``
    before it allowed: ``C_OFS_N``) (``C_D10A``, ``C_D10B`` -> ``U10``; ``C_DFS`` -> ``U_FS``;
    ``C_D36_ADC1`` -> ``U36_ADC1``). An exact name beats one with the unit
    letter; of several ICs named alike (one per channel sheet) the one on the capacitor's own sheet, else
    the longest common sheet path, wins; still several name none."""
    m = _CAP_TAG.match(tag_of(static.footprints[cap]))
    if not m:
        return None
    body = m.group(1).upper()
    stem = {body[:-1], body[:-1].rstrip("_")} if len(body) > 2 and body[-1].isalpha() else set()
    best: dict[int, list[int]] = {}
    for ic in ics:
        for key in _tag_keys(static.footprints[ic]):
            if body in (key, "D" + key):
                best.setdefault(0, []).append(ic)
            elif stem & {key, "D" + key}:
                best.setdefault(1, []).append(ic)
    for rank in (0, 1):
        hits = sorted(set(best.get(rank, ())))
        if len(hits) > 1:
            hits = _nearest_sheet(static, cap, hits)
        if hits:
            return hits[0] if len(hits) == 1 else None
    return None


def _nearest_sheet(static: BoardStatic, cap: int, ics: Sequence[int]) -> list[int]:
    """The ICs on the sheet nearest the capacitor's (its own, else the longest common symbol-path
    prefix); sharing only the root sheet decides nothing."""
    mine = _sheet_segments(static, cap)
    if mine is None:
        return list(ics)
    score = {ic: (int(t == mine), _common_depth(mine, t)) for ic in ics if (t := _sheet_segments(static, ic))}
    best = max(score.values(), default=(0, 0))
    if best == (0, 0):
        return list(ics)
    return [ic for ic in ics if score.get(ic) == best]


def _natural(ref: str) -> tuple[tuple[int, int, str], ...]:
    return tuple((0, int(s), "") if s.isdigit() else (1, 0, s) for s in re.split(r"(\d+)", ref) if s)


def _sheet_segments(static: BoardStatic, row: int) -> tuple[str, ...] | None:
    sheet = dh.sheet_of(static.footprints[row])
    return None if sheet is None else tuple(s for s in sheet.split("/") if s)


def _common_depth(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def _shared_rail(
    static: BoardStatic, facts: Mapping[str, Any], ambiguous: list[dh.Ambiguous]
) -> tuple[list[Tie], list[dh.Ambiguous], list[str]]:
    """Give each decoupling capacitor of a rail that several ICs share to one of them, deterministically.

    The candidates are the ICs ``derive_homes`` found on the rail. Kept, in turn: those on the schematic sheet
    nearest the capacitor's (its own sheet, else the longest common symbol-path prefix; sharing only the root
    sheet is no evidence); then those with a supply pin on the rail (a pin PROX-DECAP itself scores, from the
    facts ``pins``, or a power or supply-named pin whose type the schematic left out), else any pad on it.
    A capacitor whose designator tag names one of the candidates (``tag_named_ic``) goes to that IC first,
    with no other candidate (``via: tag``): the designer said whose it is. The capacitors of one rail and
    candidate set that are left are then dealt to the candidates' pins in annotation order:
    KiCad numbers parts by their position on the sheet, so the k-th capacitor goes with the IC whose pins hold
    the same share of the order (one capacitor per pin when the counts match, as the lint's assignment does).
    Reference designators only order the evidence; every id stays the symbol path. Each capacitor also gets
    lost ties to the other candidates, which record the ambiguity. A capacitor with no sheet in common with
    any candidate stays ambiguous (heuristic throughout).
    """
    fps = static.footprints
    lint_pins: dict[int, set[tuple[int, str]]] = {}
    for cand in px.as_list(facts.get("decap_candidates")):
        row = _facts_row(static, cand.get("component"))
        if row is None:
            continue
        lint_pins[row] = {
            (r, str(as_map(pin).get("pad")))
            for pin in px.as_list(cand.get("pins"))
            if (r := static.index.get(str(as_map(pin).get("id")))) is not None
        }

    def tier_pads(ic: int, net: str, cap: int) -> dict[int, int]:
        """Pad counts of the IC on the rail by tier: 1 supply pins (those the lint scores, and power or
        supply-named pins whose type the schematic left out), 2 any pad."""
        out: dict[int, int] = {}
        pads = [p for p in fps[ic].pads if p.net == net]
        sup = [p for p in pads if (ic, p.number) in lint_pins.get(cap, set()) or dm.is_supply_pin(p)]
        if sup:
            out[1] = len(sup)
        if pads:
            out[2] = len(pads)
        return out

    groups: dict[tuple[str, tuple[int, ...]], list[int]] = {}
    demand: dict[tuple[str, tuple[int, ...]], dict[int, int]] = {}
    left: list[dh.Ambiguous] = []
    out: list[Tie] = []
    for a in ambiguous:
        named = tag_named_ic(static, a.cap, a.ics)
        if named is not None:
            out.append(Tie(a.cap, named, "PROX-DECAP", TAG, RANK_SHARED, px.pads_on_net(fps[named], a.net)))
            continue
        mine = _sheet_segments(static, a.cap)
        score: dict[int, tuple[int, int]] = {}
        for ic in a.ics:
            theirs = _sheet_segments(static, ic)
            if mine is not None and theirs is not None:
                # the same sheet first, then the longest common sheet path
                score[ic] = (int(theirs == mine), _common_depth(mine, theirs))
        best = max(score.values(), default=(0, 0))
        near = [ic for ic, s in score.items() if s == best]
        if best == (0, 0) or not near:
            left.append(a)
            continue
        tiers = {ic: tier_pads(ic, a.net, a.cap) for ic in near}
        top = min((t for tp in tiers.values() for t in tp), default=2)
        chosen = tuple(
            sorted((ic for ic in near if top in tiers[ic]), key=lambda r: (_natural(fps[r].ref), fps[r].key))
        )
        if not chosen:
            left.append(a)
            continue
        key = (a.net, chosen)
        groups.setdefault(key, []).append(a.cap)
        demand[key] = {ic: max(1, tiers[ic][top]) for ic in chosen}

    notes: list[str] = []
    for key in sorted(groups, key=lambda k: (k[0], [fps[r].key for r in k[1]])):
        net, chosen = key
        caps = sorted(groups[key], key=lambda r: (_natural(fps[r].ref), fps[r].key))
        slots = [ic for ic in chosen for _ in range(demand[key][ic])]
        n, m = len(caps), len(slots)
        for i, cap in enumerate(caps):
            home = slots[((2 * i + 1) * m - 1) // (2 * n)]  # the slot at the capacitor's share, ties low
            out.append(Tie(cap, home, "PROX-DECAP", SHARED_RAIL, RANK_SHARED, px.pads_on_net(fps[home], net)))
            for other in chosen:
                if other != home:
                    out.append(Tie(cap, other, "PROX-DECAP", SHARED_RAIL, RANK_SHARED_ALT))
        if len(chosen) > 1:
            notes.append(
                f"{', '.join(fps[r].ref for r in caps)}: decaps of {net} shared by "
                f"{', '.join(fps[r].ref for r in chosen)}; given by sheet and annotation order"
            )
    return out, left, notes


# --------------------------------------------------------------------------- ties from pins and nets

_IGNORE: Final = frozenset({"passive", "inductor", "diode", "test_point"})
"""Roles of parts a net may touch besides the one IC pin that makes it dedicated."""


class _Netlist:
    """Connectivity of the board, schematic only: no position is read."""

    def __init__(self, static: BoardStatic, facts: Mapping[str, Any]) -> None:
        self.fps = static.footprints
        roles = mx.roles_of(facts)
        self.role = [roles.get(fp.key, "") for fp in self.fps]
        self.kinds = px.facts_nets(facts)
        self.pads: dict[str, list[tuple[int, int]]] = {}
        for r, fp in enumerate(self.fps):
            for i, pad in enumerate(fp.pads):
                if pad.net is not None:
                    self.pads.setdefault(pad.net, []).append((r, i))
        self.part: dict[int, str] = {}
        for r, fp in enumerate(self.fps):
            k = _part_kind(fp, self.role[r])
            if k is not None:
                self.part[r] = k
        self.reg: dict[int, str] = {}
        for r, fp in enumerate(self.fps):
            if self.role[r] == "ic":
                kind = dm.regulator_kind(fp.pads)
                if kind is not None:
                    self.reg[r] = kind

    def kind(self, net: str) -> str:
        return self.kinds.get(net, "signal")

    def owners(self, net: str) -> list[int]:
        """Rows of the parts on the net that are not passives, diodes or test points."""
        return sorted({r for r, _ in self.pads.get(net, []) if self.role[r] not in _IGNORE})

    def passives(self, net: str) -> list[int]:
        return sorted({r for r, _ in self.pads.get(net, []) if r in self.part})

    def far(self, row: int, net: str) -> str:
        """The net on the other side of a two-pad part."""
        a, b = (p.net for p in self.fps[row].pads)
        return cast(str, b if a == net else a)

    def consumes(self, row: int, net: str) -> bool:
        """An IC on the net that is a load of it: a part of three pads or more with the role ``ic`` (a
        two-pad fuse named ``U`` or a header is not)."""
        return self.role[row] == "ic" and len(self.fps[row].pads) >= 3

    def touches(self, row: int, net: str) -> bool:
        return any(r == row for r, _ in self.pads.get(net, []))


def _part_kind(fp: Footprint, role: str) -> str | None:
    """``cap``, ``res`` or ``ind`` for a two-terminal part on two different nets, else ``None``."""
    if len(fp.pads) != 2 or fp.pads[0].net is None or fp.pads[1].net is None:
        return None
    if fp.pads[0].net == fp.pads[1].net:
        return None
    m = re.match(r"[A-Za-z]+", fp.ref)
    prefix = m.group(0).upper() if m else ""
    lib = fp.lib_id.lower()
    if role == "inductor":
        return "ind"
    if role != "passive":
        return None
    if prefix == "C" or lib.startswith("capacitor"):
        return "cap"
    if prefix == "R" or lib.startswith("resistor"):
        return "res"
    return None


_RESERVOIR: Final = re.compile(r"(^|[_:])CP\d*_|elec|polari[sz]ed|tantalum", re.IGNORECASE)


def _reservoir(fp: Footprint) -> bool:
    """An electrolytic or tantalum capacitor: a rail's reservoir at its entry, which stays in the power block
    (heuristic, by the footprint and the value)."""
    return _RESERVOIR.search(fp.lib_id) is not None or "elec" in (fp.field("Value") or "").lower()


def _supply_input(pad: Pad) -> bool:
    """A supply input pin: by type, or by function name when the type is missing (heuristic)."""
    if pad.pintype == "power_in":
        return True
    return pad.pintype != "power_out" and dm.is_supply_pin(pad)


def _pin_name(fp: Footprint, pads: tuple[int, ...]) -> str:
    names = sorted({re.sub(r"[~{}]", "", dm.pin_function(fp.pads[i]) or fp.pads[i].number) for i in pads})
    return names[0] if names else ""


def _pin_ties(
    static: BoardStatic, facts: Mapping[str, Any], klass: Mapping[int, str]
) -> tuple[list[Tie], list[str]]:
    """Ties from the netlist and the pin names, no positions.

    Dedicated nets: a net that touches one IC (or connector) and otherwise only passives, diodes and test
    points. A capacitor or resistor on it whose other side is ground, another net of the same IC, or a net of
    passives only (then also the passives of that net, one step: a compensation network) belongs to that IC
    (``dedicated_pin:<pin>``; ``regulator_pin:<pin>`` when the IC is a regulator and the pin a regulator pin,
    which covers soft-start, feedback dividers, enable dividers, bootstrap and the inductor on the switch
    node). A resistor on the pin of a plain IC (series, pull-up, pull-down) is not tied: it may belong to the
    net's other side. Resistors join only through a regulator pin (dividers, compensation).
    A bulk capacitor joins only through a regulator pin; the rest stays in the power block.

    Regulator rails: the capacitors from a regulator's input or output net to ground (and the output net of
    an inductor on its switch node). On a net other parts load, only those on the capacitor's own schematic
    sheet count, and only when no load shares that sheet. Several regulators on the net take the capacitors in
    annotation order, like the decoupling capacitors of a shared rail.
    """
    nl = _Netlist(static, facts)
    fps = nl.fps
    out: list[Tie] = []
    notes: list[str] = []
    switch_out: list[tuple[int, str, tuple[int, ...]]] = []

    for net in sorted(nl.pads):
        if nl.kind(net) == "ground":
            continue
        owners = nl.owners(net)
        if len(owners) != 1:
            continue
        x = owners[0]
        if nl.role[x] not in ("ic", "connector"):
            continue
        xpads = tuple(i for r, i in nl.pads[net] if r == x)
        if nl.role[x] == "ic" and any(_supply_input(fps[x].pads[i]) for i in xpads):
            continue
        roles: set[str] = set()
        for i in xpads:
            roles |= dm.pin_roles(fps[x].pads[i])
        pin = _pin_name(fps[x], xpads)
        reg_pin = x in nl.reg and bool(roles)

        def emit(
            p: int,
            kind: str,
            x: int = x,
            xpads: tuple[int, ...] = xpads,
            pin: str = pin,
            reg_pin: bool = reg_pin,
        ) -> None:
            if reg_pin:
                out.append(Tie(p, x, "PWR-CIN-ORDER", f"regulator_pin:{pin}", RANK_DEDICATED, xpads))
            else:
                rule = "PROX-DECAP" if kind == "cap" else "PROX-CRIT"
                out.append(Tie(p, x, rule, f"dedicated_pin:{pin}", RANK_DEDICATED, xpads))

        def allowed(p: int, reg_pin: bool = reg_pin, x: int = x) -> bool:
            kind = nl.part[p]
            if nl.role[x] != "ic":
                return False  # a connector pin takes only a series resistor, below
            if kind == "res":
                return reg_pin  # a resistor of a plain IC pin (series, pull) is not tied: not clear enough
            return not (kind == "cap" and klass.get(p) == "bulk" and not reg_pin)

        for p in nl.passives(net):
            if p == x:
                continue
            kind = nl.part[p]
            m = nl.far(p, net)
            if kind == "ind":
                if nl.reg.get(x) == "switcher" and "SW" in roles:
                    emit(p, kind)
                    switch_out.append((x, m, xpads))
                continue
            mk = nl.kind(m)
            # a pull-up or pull-down of a plain IC pin is not tied: it may serve the net's other side
            pull = kind == "res" and mk in ("power", "ground") and not reg_pin
            divider = kind == "res" and reg_pin and bool(roles & {"FB", "EN"})
            if allowed(p) and not pull and (mk == "ground" or divider or nl.touches(x, m)):
                emit(p, kind)
            elif allowed(p) and mk != "power" and not nl.owners(m):
                # the first part of a network of passives, if the network ends at ground or at the pin's part
                tail = [
                    q
                    for q in nl.passives(m)
                    if q != p
                    and allowed(q)
                    and (
                        nl.kind(nl.far(q, m)) == "ground"
                        or nl.touches(x, nl.far(q, m))
                        or nl.far(q, m) == net
                    )
                ]
                if tail:
                    emit(p, kind)
                    for q in tail:
                        emit(q, nl.part[q])

    # regulator rails: (net, role) -> regulators with that pin on it
    rails: dict[tuple[str, str], dict[int, tuple[int, ...]]] = {}
    pin_of: dict[tuple[str, str], str] = {}
    for x in sorted(nl.reg):
        has_out = False
        for i, pad in enumerate(fps[x].pads):
            for role in sorted(dm.pin_roles(pad) & {"VIN", "VOUT"}):
                has_out = has_out or role == "VOUT"
                if pad.net is not None and nl.kind(pad.net) != "ground":
                    key = (pad.net, role)
                    rails.setdefault(key, {}).setdefault(x, ())
                    rails[key][x] = (*rails[key][x], i)
                    pin_of.setdefault(key, re.sub(r"[~{}]", "", dm.pin_function(pad) or pad.number))
        if not has_out:
            for sx, m, spads in switch_out:
                if sx == x:
                    key = (m, "VOUT")
                    rails.setdefault(key, {})[x] = spads
                    pin_of.setdefault(key, "SW")

    groups: dict[tuple[str, str, tuple[int, ...]], list[int]] = {}
    for key in sorted(rails):
        net, _role = key
        cands = sorted(rails[key])
        # a regulator on the net is no load: its input pin makes the capacitors of the net another regulator's
        # output capacitors, and its output pin makes them input capacitors only where no output pin shares
        # the capacitor's sheet
        loads = [r for r in nl.owners(net) if r not in cands and r not in nl.reg and nl.consumes(r, net)]
        makers = sorted(rails.get((net, "VOUT"), {})) if key[1] == "VIN" else []
        for cap in nl.passives(net):
            if nl.part[cap] != "cap" or nl.kind(nl.far(cap, net)) != "ground" or _reservoir(fps[cap]):
                continue
            mine = _sheet_segments(static, cap)
            if mine is not None and any(_sheet_segments(static, mk) == mine for mk in makers):
                continue
            pool = cands
            if loads:
                if mine is None or any(_sheet_segments(static, ld) == mine for ld in loads):
                    continue  # a load on the capacitor's sheet is as likely its home
                pool = [c for c in cands if _sheet_segments(static, c) == mine]
            if len(pool) > 1:
                if mine is None:
                    notes.append(f"{fps[cap].ref}: {net} has several regulators; left to the rail rule")
                    continue
                score = {c: _common_depth(mine, t) if (t := _sheet_segments(static, c)) else 0 for c in pool}
                top = max(score.values())
                if top == 0:
                    continue
                pool = [c for c in pool if score[c] == top]
            if pool:
                groups.setdefault(
                    (net, key[1], tuple(sorted(pool, key=lambda r: (_natural(fps[r].ref), fps[r].key)))), []
                ).append(cap)

    for gkey in sorted(groups, key=lambda k: (k[0], k[1], [fps[r].key for r in k[2]])):
        net, role, near = gkey
        caps = sorted(groups[gkey], key=lambda r: (_natural(fps[r].ref), fps[r].key))
        n, m = len(caps), len(near)
        for i, cap in enumerate(caps):
            home = near[((2 * i + 1) * m - 1) // (2 * n)]
            label = f"regulator_pin:{pin_of[(net, role)]}"
            out.append(Tie(cap, home, "PWR-CIN-ORDER", label, RANK_REGPIN, rails[(net, role)][home]))
            sheet = _sheet_segments(static, cap)
            rest = {*rails[(net, role)], *rails.get((net, "VIN" if role == "VOUT" else "VOUT"), {})}
            for other in sorted(rest):
                if other != home and (other in rails[(net, role)] or _sheet_segments(static, other) == sheet):
                    out.append(Tie(cap, other, "PWR-CIN-ORDER", label, RANK_REGPIN_ALT))
        if m > 1:
            notes.append(
                f"{', '.join(fps[r].ref for r in caps)}: {role.lower()} capacitors of {net} shared by "
                f"{', '.join(fps[r].ref for r in near)}; given by sheet and annotation order"
            )
    return out, notes


def _resolve(cands: list[Tie]) -> tuple[list[Tie], list[Tie]]:
    best: dict[int, Tie] = {}
    for t in sorted(cands, key=lambda t: (t.rank, t.seed, t.sat, t.rule)):
        best.setdefault(t.sat, t)
    lost: list[Tie] = []
    seen: set[tuple[int, int]] = set()
    for t in sorted(cands, key=lambda t: (t.sat, t.rank, t.seed, t.rule)):
        w = best[t.sat]
        if t.seed != w.seed and (t.sat, t.seed) not in seen:
            seen.add((t.sat, t.seed))
            lost.append(replace(t, lost=True, to=w.seed))
    # a seed that has satellites of its own stays a seed: its own tie as a satellite is dropped
    seeds = {t.seed for t in best.values()}
    final: list[Tie] = []
    for sat in sorted(best):
        t = best[sat]
        if sat in seeds:
            lost.append(replace(t, lost=True, to=None))
        else:
            final.append(t)
    # a satellite whose seed was demoted cannot occur: demoted parts are exactly those that are seeds
    final.sort(key=lambda t: (t.seed, t.sat))
    lost.sort(key=lambda t: (t.sat, t.seed, t.rule))
    return final, lost


# --------------------------------------------------------------------------- leaves inside given groups


@dataclass(frozen=True, slots=True)
class Group:
    """A group of the plan (a block or a function group) as far as the leaf filling needs it."""

    id: str
    members: frozenset[int]
    """Footprint rows placed directly in this group (not in a child group)."""
    pinned: frozenset[int] = frozenset()
    """Members the planner placed explicitly: they are never gathered into a leaf (a pinned member may still
    be a seed that other, plain members join)."""
    children: tuple[Group, ...] = ()


@dataclass(frozen=True, slots=True)
class Leaf:
    group: str
    """Id of the group the leaf lies in."""
    seed: int
    ties: tuple[Tie, ...]
    """Winning ties of the seed's satellites, sorted by satellite row; each has ``rule``, ``via`` and the
    seed's ``pads``."""


@dataclass(frozen=True, slots=True)
class Fill:
    leaves: tuple[Leaf, ...]
    """Depth-first in the order of the groups, then by seed key; only seeds with at least one satellite."""
    lost: tuple[Tie, ...]
    notes: tuple[str, ...]
    tieset: TieSet


def fill_leaves(
    static: BoardStatic,
    facts: Mapping[str, Any],
    intent: Mapping[str, Any],
    params: Params,
    groups: Sequence[Group] | None = None,
) -> Fill:
    """Leaves inside the given groups: an IC (or connector, crystal) seed and the parts tied to it by a
    placement rule or by the netlist (decoupling rail rule, regulator pins, dedicated pins; each tie says why
    in ``via``). Pure and deterministic.

    A tie never crosses a group boundary: seed and satellite must be members of the same group (not of a
    child). A pinned member is never a satellite. ``groups=None`` means one group with every part, which is
    what the automatic proposal uses.
    """
    where: dict[int, tuple[int, str, bool]] = {}
    order: dict[str, int] = {}

    def walk(g: Group) -> None:
        order[g.id] = len(order)
        for r in g.members:
            where.setdefault(r, (order[g.id], g.id, r in g.pinned))
        for c in g.children:
            walk(c)

    def same_group(sat: int, seed: int) -> bool:
        a, b = where.get(sat), where.get(seed)
        return a is not None and b is not None and a[0] == b[0] and not a[2]

    if groups is not None:
        for g in groups:
            walk(g)
    tieset = derive_ties(static, facts, intent, params, None if groups is None else same_group)
    by_seed: dict[int, list[Tie]] = {}
    for t in tieset.ties:
        by_seed.setdefault(t.seed, []).append(t)
    fps = static.footprints
    leaves = [
        Leaf(where[seed][1] if seed in where else "", seed, tuple(sorted(ts, key=lambda t: t.sat)))
        for seed, ts in by_seed.items()
    ]
    leaves.sort(key=lambda lf: (order.get(lf.group, -1), fps[lf.seed].key))
    return Fill(tuple(leaves), tieset.lost, tieset.notes, tieset)
