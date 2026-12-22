"""Python reference for the router terms, in the same Q16 integers as the kernel.

Pure and deterministic: ints only, one floor division per formula at its end. The hinges (F1, F2), the
rule cost (F3) and the G1 sums (F9, F10) are the routing key's own formulas (``key.py``, the kernel's twin),
so they decline (``None``) outside their domain instead of clamping. A term built from a lint rule steers
only the quantity that rule reports; nothing here reads or writes a report.

A G1 field gives two numbers per (term, paying net):

- ``soft``: the rule's reported cost, F3 of the payer's in-band length (F10) per source store, summed over the
  stores. 0 wherever the rule reports nothing;
- ``shape``: the unreported pull, F9 over the payer's moves in the margin and the band. It ranks after every
  reported cost in the key, so it can break a tie between equal reported costs and never buy one.

TODO (integrator): ``plan.py`` builds ``aux`` sections from the terms of ``CopperShapingRule`` rules, skipping
rules switched off in an intent routing entry's ``terms``, and refuses every term that ``check_rule_terms``
objects to.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from copperlint.rules.base import CopperTerm, FieldSpec, InstanceKey, PathSpec, Rule, RuleContext
from copperlint.rules.copper_terms import check_terms
from copperlint.solver.route import key

Q16: Final = 65536
MULT_MAX: Final = 16 * Q16

PULL_BELOW_ALLOWANCE: Final = True
"""Whether a G1 term still pulls a pair whose in-band length is within the rule's allowance. Pending the
owner's answer: yes, but only through ``shape`` (never against a reported cost). False makes such a pair add
nothing (``shape`` 0 unless some store of the payer is over its allowance)."""


def f4(h_q16: int, scale_q16: int, step: int) -> int:
    """Q16 hinge value to A* cost units for one move of length ``step``."""
    return h_q16 * scale_q16 * step // (Q16 * Q16)


def f5(step: int, mult_q16: int) -> int:
    """A G2 multiplier applied to a step cost."""
    return step * mult_q16 // Q16


def f6(mult_q16: int, eta_q16: int, x: int, limit: int) -> int:
    """G2 multiplier update from the net's overshoot of ``limit`` (negative under budget, so it decays)."""
    over = (x - limit) * Q16 // max(limit, 1)
    return min(MULT_MAX, max(Q16, mult_q16 + eta_q16 * over // Q16))


@dataclass(frozen=True, slots=True)
class FieldMove:
    """One move of a paying net into a cell, as a G1 store sees it.

    ``distance_nm``: the stored distance of the destination cell to the store's source copper; ``step``:
    the move's ORTH or DIAG; ``via``: a layer change (no length in the band, counts 0); ``along_source``: the
    move's grid axis equals the axis of the nearest source move (read only by ``axis_only`` terms).
    """

    distance_nm: int
    step: int
    via: bool = False
    along_source: bool = True


def field_value(spec: FieldSpec, distance_nm: int) -> int | None:
    """Q16 hinge of one cell for a net that pays, from its distance to the source copper and the band."""
    if spec.kind == "at_most":
        return key.f1(spec.w_q16, distance_nm, spec.band_nm, spec.margin_nm)
    return key.f2(spec.w_q16, distance_nm, spec.band_nm, spec.margin_nm)


def field_cell_cost(spec: FieldSpec, distance_nm: int, step: int) -> int | None:
    """A* cost units added to a move into a cell at ``distance_nm`` (never negative)."""
    h = field_value(spec, distance_nm)
    return None if h is None else f4(h, spec.scale_q16, step)


def _counts(spec: FieldSpec, m: FieldMove) -> bool:
    return not m.via and (m.along_source or not spec.axis_only)


def in_band_nm(spec: FieldSpec, moves: Iterable[FieldMove], pitch_nm: int) -> int | None:
    """F10: the payer's length inside the band of one source store, nm (the proxy for the lint's length)."""
    return key.f10((m.step for m in moves if _counts(spec, m) and m.distance_nm < spec.band_nm), pitch_nm)


def pair_cost(spec: FieldSpec, in_band: int) -> int | None:
    """F3 of one (payer, source store) pair: the rule's cost of ``in_band`` over the allowance, Q16."""
    return key.f3(spec.w_q16, in_band, spec.allow_nm, spec.den_nm)


def shape_q16(spec: FieldSpec, moves: Iterable[FieldMove], pitch_nm: int) -> int | None:
    """F9: the payer's pull, Q16 weight x mm of path inside the margin and the band, one floor at the end."""
    hs: list[tuple[int, int]] = []
    for m in moves:
        if not _counts(spec, m):
            continue
        h = field_value(spec, m.distance_nm)
        if h is None:
            return None
        hs.append((h, m.step))
    return key.f9(hs, pitch_nm)


def payer_value(
    spec: FieldSpec,
    stores: Sequence[Sequence[FieldMove]],
    pitch_nm: int,
    *,
    pull_below_allowance: bool = PULL_BELOW_ALLOWANCE,
) -> tuple[int, int] | None:
    """``(soft, shape)`` of one (term, paying net) over its moves as seen by each of the term's source stores.

    ``soft`` sums F3 per store; ``shape`` is F9 over every store's moves, floored once. ``None`` when any
    formula declines.
    """
    soft = 0
    over = False
    for moves in stores:
        length = in_band_nm(spec, moves, pitch_nm)
        if length is None:
            return None
        cost = pair_cost(spec, length)
        if cost is None:
            return None
        soft += cost
        over = over or length > spec.allow_nm
    if not (pull_below_allowance or over):
        return soft, 0
    shape = shape_q16(spec, (m for moves in stores for m in moves), pitch_nm)
    return None if shape is None else (soft, shape)


def path_multiplier(spec: PathSpec, mult_q16: int, measured: int) -> int:
    """The net's multiplier after one negotiation iteration in which the rule's measure was ``measured``."""
    return f6(mult_q16, spec.eta_q16, measured, spec.limit)


def check_rule_terms(
    rule: Rule,
    terms: Sequence[CopperTerm],
    ctx: RuleContext,
    keys: Sequence[InstanceKey],
    pitch_nm: int,
    victims: Collection[str] | None = None,
) -> list[str]:
    """Every check of the term contract, F3 against the rule's cost included: what a builder must run on a
    rule's terms before they reach the kernel (empty = accept)."""
    return check_terms(rule, terms, ctx, keys, pitch_nm=pitch_nm, f3=key.f3, victims=victims)
