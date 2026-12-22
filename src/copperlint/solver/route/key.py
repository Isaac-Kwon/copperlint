"""The routing key and the fixed-point formulas: the Python twin of the kernel's ``score`` module,
same integers.

``Key = (open, hard_count, hard_magnitude, soft, shape, tie)``, compared in that order, lower is better.
``soft`` holds the reported cost of the routing terms only; ``shape`` holds their unreported pull, so it
breaks a tie between equal reported costs and never buys one. Soft quantities are ints with 16 fractional
bits (Q16). Every formula multiplies exact ints and floors once, at its end. Inputs outside +-2^40 (weights
and limits: 0..2^40) give ``None``, as does a result outside int64.

Build a ``Key`` with keywords only (``Key(open=1, tie=5)``): a positional build would shift a field into its
neighbour without an error. ``from_words`` reads the six kernel words and checks their count.

The formulas: F1 / F2 the dimensionless, saturating hinges (``w`` at and past the limit, 0 a margin away), F3
the rule cost, F8 cooling, F9 / F10 the G1 sums of one (term, paying net), F12 the zone search price, F13 /
F14 the zone inside and crossing costs (spec: zone routing section 7).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Final, NamedTuple

__all__ = [
    "KEY_WORDS",
    "LIM",
    "Key",
    "f1",
    "f2",
    "f3",
    "f8",
    "f9",
    "f10",
    "f12",
    "f13",
    "f14",
    "from_words",
    "gain",
    "hard_not_worse",
    "key_sum",
]

LIM: Final = 1 << 40
_I64: Final = 1 << 63


class Key(NamedTuple):
    open: int
    hard_count: int = 0
    hard_magnitude: int = 0
    soft: int = 0
    shape: int = 0
    tie: int = 0


KEY_WORDS: Final = len(Key._fields)
"""Words of the key block in the kernel output (format 2)."""


def from_words(words: Sequence[int]) -> Key:
    """The key of the kernel's key block; ``ValueError`` unless it has exactly ``KEY_WORDS`` words."""
    if len(words) != KEY_WORDS:
        raise ValueError(f"routing key block has {len(words)} words, expected {KEY_WORDS}")
    return Key(**{name: int(v) for name, v in zip(Key._fields, words, strict=True)})


def key_sum(keys: Iterable[Key]) -> Key:
    """Field-wise sum (a run's key from the per-net keys)."""
    total = dict.fromkeys(Key._fields, 0)
    for k in keys:
        for name, v in zip(Key._fields, k, strict=True):
            total[name] += v
    return Key(**total)


def hard_not_worse(a: Key, base: Key) -> bool:
    """``a`` is not worse than ``base`` on ``(open, hard_count, hard_magnitude)``."""
    return a[:3] <= base[:3]


def gain(a: Key, b: Key) -> bool:
    """``a`` beats ``b`` on the first four fields (lower reported cost); ``shape`` and ``tie`` never count."""
    return a[:4] < b[:4]


def _dom(v: int) -> bool:
    return -LIM <= v <= LIM


def _fit(v: int) -> int | None:
    return v if -_I64 <= v < _I64 else None


def f1(w: int, x: int, limit: int, m: int) -> int | None:
    """At-most hinge, dimensionless and saturating: ``w * min(m, max(0, x - (limit - m)))^2 / m^2``.

    0 up to ``limit - m``, rising to ``w`` at ``limit`` and staying there: bounded by the weight, with no unit
    of the measure. One floor, at ``/ m^2``.
    """
    if not 0 <= w <= LIM or not _dom(x) or not _dom(limit) or not 1 <= m <= LIM:
        return None
    d = min(m, max(0, x - (limit - m)))
    return _fit(w * d * d // (m * m))


def f2(w: int, x: int, limit: int, m: int) -> int | None:
    """At-least hinge: F1 of the negated measure, ``w * min(m, max(0, (limit + m) - x))^2 / m^2``: ``w`` at
    and below ``limit``, 0 from ``limit + m`` on."""
    if not _dom(x) or not _dom(limit):
        return None
    return f1(w, -x, -limit, m)


def f3(w: int, x: int, limit: int, d: int) -> int | None:
    """Rule cost in Q16: ``w * max(0, x - limit) / d``."""
    if not 0 <= w <= LIM or not _dom(x) or not _dom(limit) or not 1 <= d <= LIM:
        return None
    return _fit(w * max(0, x - limit) // d)


def f8(t: int, num: int) -> int | None:
    """Cooling: ``t * num / 16``."""
    if not 0 <= t <= LIM or not 0 <= num <= 16:
        return None
    return t * num // 16


def f9(moves: Iterable[tuple[int, int]], p: int) -> int | None:
    """G1 shape of one (term, paying net), Q16 weight x mm: ``sum(h * step) * p / (1000 * 1_000_000)``.

    ``moves`` holds ``(h_q16, step)`` per counted move (``h`` from F1 / F2 at the move's cell, ``step`` the
    move's ORTH or DIAG); ``p`` is the grid pitch in nm. One floor, at the end.
    """
    if not 1 <= p <= LIM:
        return None
    acc = 0
    for h, step in moves:
        if not 0 <= h <= LIM or not 0 <= step <= LIM:
            return None
        acc += h * step
    return _fit(acc * p // 1_000_000_000)


def f10(steps: Iterable[int], p: int) -> int | None:
    """G1 in-band length of one (term, paying net, source store), nm: ``sum(step) * p / 1000``. One floor."""
    if not 1 <= p <= LIM:
        return None
    acc = 0
    for step in steps:
        if not 0 <= step <= LIM:
            return None
        acc += step
    return _fit(acc * p // 1000)


def f12(step: int, mult: int) -> int:
    """Zone search price of one move into a cell priced for the net, per zone: ``step * mult / 1000``. Not a
    key field; ``step`` is the move's ORTH or DIAG (a via landing: ORTH)."""
    return step * mult // 1000


def f13(w: int, x: int, minimum: int, l0: int) -> int | None:
    """Inside cost of one (net, partition zone) in Q16: ``w + w * x / l0`` when the length inside ``x`` (nm)
    is over ``minimum``, else 0; ``l0 == 0`` drops the length part. One floor. A body zone uses F3 instead."""
    if not 0 <= w <= LIM or x < 0 or not 0 <= minimum <= LIM or not 0 <= l0 <= LIM:
        return None
    if x <= minimum:
        return 0
    return _fit(w + (w * x // l0 if l0 > 0 else 0))


def f14(w: int, k: int, limit: int) -> int | None:
    """Cross cost of one (crossing net, zone) in Q16: ``w * max(0, k - limit)`` for ``k`` crossings outside
    the windows."""
    if not 0 <= w <= LIM or k < 0 or not 0 <= limit <= LIM:
        return None
    return _fit(w * max(0, k - limit))
