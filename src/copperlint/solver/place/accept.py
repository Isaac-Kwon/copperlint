"""Metropolis acceptance: the table of ``-ln u`` values and the temperature schedule helpers.

Only ``+ - * /`` and a table built once with ``decimal`` (correctly rounded) enter the decision path, so the
accepted moves are identical on every platform.
"""

from __future__ import annotations

import struct
from decimal import Decimal, localcontext
from hashlib import sha256

TABLE_SIZE = 1 << 16
INV_LN2 = 1.4426950408889634
"""1 / ln 2 as a literal: the temperature that accepts the median uphill step half of the time."""

_table: tuple[float, ...] | None = None


def neglog_table() -> tuple[float, ...]:
    """``NEGLOG[u] = -ln((u + 0.5) / 65536)`` as floats, built once with 40-digit decimals."""
    global _table
    if _table is None:
        out: list[float] = []
        with localcontext() as ctx:
            ctx.prec = 40
            denom = Decimal(TABLE_SIZE)
            half = Decimal("0.5")
            for u in range(TABLE_SIZE):
                out.append(float(-((Decimal(u) + half) / denom).ln()))
        _table = tuple(out)
    return _table


def table_digest() -> str:
    """sha256 of the table packed as little-endian doubles (pinned in a test)."""
    return sha256(struct.pack(f"<{TABLE_SIZE}d", *neglog_table())).hexdigest()


def accept(delta: float, temperature: float, u: int) -> bool:
    """Metropolis rule: always accept ``delta <= 0``; accept uphill ``delta`` when ``delta < T * -ln(u)``.

    ``u`` is a 16-bit integer drawn from the run's generator (``rng.next() >> 48``).
    """
    if delta <= 0.0:
        return True
    return delta < temperature * neglog_table()[u]
