"""Python reference for the router terms, in the same Q16 integers as the kernel (spec formulas F1..F6).

Pure and deterministic: ints only, one floor division per formula at its end. A term built from a lint rule
steers only the quantity that rule reports; nothing here reads or writes a report.

TODO (integrator): f1..f3 duplicate the R2-1 key formulas (``key.py``) with different domain rules
(clamps here, bounds and None there); call one definition. Rust F6a has a negative numerator under budget: use
``div_euclid``.

TODO (integrator): ``plan.py`` builds ``aux`` sections from the terms of ``CopperShapingRule`` rules, skipping
rules switched off in an intent routing entry's ``terms``.
"""

from __future__ import annotations

from typing import Final

from copperlint.rules.base import FieldSpec, PathSpec

Q16: Final = 65536
MULT_MAX: Final = 16 * Q16


def f1(w_q16: int, x: int, limit: int, margin: int) -> int:
    """At-most hinge: ``w * max(0, x - (L - m))^2 / m``."""
    m = max(1, margin)
    d = max(0, x - (limit - m))
    return w_q16 * d * d // m


def f2(w_q16: int, x: int, limit: int, margin: int) -> int:
    """At-least hinge: ``w * max(0, (L + m) - x)^2 / m``."""
    m = max(1, margin)
    d = max(0, (limit + m) - x)
    return w_q16 * d * d // m


def f3(w_q16: int, x: int, limit: int, denom: int) -> int:
    """Rule cost in Q16 for a rule whose cost is ``(x - L) / D``."""
    return w_q16 * max(0, x - limit) // max(1, denom)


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


def field_value(spec: FieldSpec, distance_nm: int) -> int:
    """Q16 hinge of one cell for a net that pays, from its distance to the source copper."""
    if spec.kind == "at_most":
        return f1(spec.w_q16, distance_nm, spec.limit_nm, spec.margin_nm)
    return f2(spec.w_q16, distance_nm, spec.limit_nm, spec.margin_nm)


def field_cell_cost(spec: FieldSpec, distance_nm: int, step: int) -> int:
    """A* cost units added to a move into a cell at ``distance_nm`` (never negative)."""
    return f4(field_value(spec, distance_nm), spec.scale_q16, step)


def path_multiplier(spec: PathSpec, mult_q16: int, measured: int) -> int:
    """The net's multiplier after one negotiation iteration in which the rule's measure was ``measured``."""
    return f6(mult_q16, spec.eta_q16, measured, spec.limit)
