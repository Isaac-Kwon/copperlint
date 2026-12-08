# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false
"""Ties: which parts a placement rule binds to a seed, so they may join the seed's leaf. Pure.

Only the sources of ``SOURCES`` make ties; nothing else puts a part into a leaf. A part tied to several
seeds goes to the first by precedence; the losing ties are kept (``Tie.lost``) for the plan card.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Final, cast

from copperlint.core.model import BoardStatic
from copperlint.intent.assembly import domain as dm
from copperlint.intent.assembly.params import Params
from copperlint.rules.base import RuleContext
from copperlint.rules.builtin import _decap_home as dh
from copperlint.rules.builtin import _esd_lines as esd
from copperlint.rules.builtin import _prox as px
from copperlint.rules.builtin._intent import approved, as_map
from copperlint.rules.tokens import resolve_token

RANK_DECLARED: Final = 0
RANK_POWER: Final = 1
RANK_HOT_LOOP: Final = 2
RANK_CRYSTAL: Final = 3
RANK_ESD: Final = 4
RANK_SOLE_IC: Final = 5
RANK_SHEET: Final = 6
RANK_OTHER: Final = 7
RANK_SHARED: Final = 8
"""A decoupling capacitor of a rail shared by several ICs, given to one of them (``via: shared_rail``)."""
RANK_SHARED_ALT: Final = 9
"""The other ICs that capacitor could serve: always lost ties, kept as the record of the ambiguity."""

SHARED_RAIL: Final = "shared_rail"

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
    """``declared``, ``sole_ic``, ``sheet``, ``shared_rail``, ``section:<name>``, ``crystal`` or
    ``esd_line``."""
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
    static: BoardStatic, facts: Mapping[str, Any], intent: Mapping[str, Any], params: Params
) -> TieSet:
    """All ties of the board, resolved by precedence."""
    notes: list[str] = []
    cands: list[Tie] = []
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
    for a in left:
        notes.append(f"{fps[a.cap].ref}: decap of {a.net} is ambiguous between {len(a.ics)} ICs; left loose")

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

    ties, lost = _resolve(cands)
    return TieSet(tuple(ties), tuple(lost), tuple(sorted(set(notes))))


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
    The capacitors of one rail and candidate set are then dealt to the candidates' pins in annotation order:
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
    for a in ambiguous:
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

    out: list[Tie] = []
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
