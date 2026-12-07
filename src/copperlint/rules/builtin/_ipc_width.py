"""Required track width for a current: the public IPC-2221 formula and a plug-in table for IPC-2152 data.

Pure, in ``Decimal`` (40 digits) so the result does not depend on the platform's libm. Lengths in nm.

IPC-2221B section 6.2: ``I = k * dT**0.44 * A**0.725`` with ``A`` the cross-section in mil2, ``dT`` the
temperature rise in degrees C, ``k`` 0.048 for external and 0.024 for internal layers.

IPC-2152 gives charts, not a closed form. ``Ipc2152Table`` holds curves ``(current, width)`` per
``(delta_t, copper thickness)`` that the owner supplies; it is empty by default, and asking it for a
combination it does not hold answers ``None`` (never a guess). Between points the width is interpolated
linearly in ``ln(current)`` and ``ln(width)``; outside the first and last point it answers ``None``.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

MIL_NM = 25_400
"""Nanometres in one mil (exact)."""
_PREC = 40
_EXP_DT = Decimal("0.44")
_EXP_A = Decimal("0.725")


def dec(value: float | int | str) -> Decimal:
    """A number as the Decimal of its shortest repr (so 0.048 is 0.048, not its binary neighbour)."""
    return Decimal(str(value))


def ipc2221_width_nm(current_a: Decimal, delta_t_c: Decimal, thickness_nm: int, k: Decimal) -> int:
    """Width in nm that carries ``current_a`` at ``delta_t_c`` with copper ``thickness_nm`` thick."""
    if current_a <= 0:
        return 0
    with localcontext() as c:
        c.prec = _PREC
        area_mil2 = (current_a / (k * delta_t_c**_EXP_DT)) ** (1 / _EXP_A)
        width = area_mil2 * MIL_NM * MIL_NM / Decimal(thickness_nm)
        return int(width.to_integral_value(ROUND_HALF_EVEN))


class Ipc2152Table:
    """Curves of IPC-2152 chart points supplied by the owner. Empty by default."""

    def __init__(self) -> None:
        self._curves: dict[tuple[Decimal, int], tuple[tuple[Decimal, Decimal], ...]] = {}

    def add_curve(self, delta_t_c: float, copper_nm: int, points: Sequence[tuple[float, int]]) -> None:
        """Add or replace the curve for ``(delta_t_c, copper_nm)``; ``points`` are ``(current_a, width_nm)``
        with strictly increasing current and positive values."""
        pts = tuple((dec(i), Decimal(w)) for i, w in sorted(points))
        if len(pts) < 2 or any(i <= 0 or w <= 0 for i, w in pts):
            raise ValueError("a curve needs at least two points with positive current and width")
        if any(a[0] >= b[0] for a, b in zip(pts, pts[1:], strict=False)):
            raise ValueError("curve currents must be strictly increasing")
        self._curves[(dec(delta_t_c), copper_nm)] = pts

    def clear(self) -> None:
        self._curves.clear()

    def __len__(self) -> int:
        return len(self._curves)

    def width_nm(self, current_a: Decimal, delta_t_c: Decimal, copper_nm: int) -> int | None:
        pts = self._curves.get((delta_t_c, copper_nm))
        if pts is None or current_a < pts[0][0] or current_a > pts[-1][0]:
            return None
        with localcontext() as c:
            c.prec = _PREC
            for (i0, w0), (i1, w1) in zip(pts, pts[1:], strict=False):
                if i0 <= current_a <= i1:
                    frac = (current_a / i0).ln() / (i1 / i0).ln()
                    width = (w0.ln() + frac * (w1 / w0).ln()).exp()
                    return int(width.to_integral_value(ROUND_HALF_EVEN))
        return None  # unreachable: the range check above covers every current


DEFAULT_TABLE = Ipc2152Table()
"""The table the registered rule reads; fill it with ``DEFAULT_TABLE.add_curve`` to use ``ipc2152_table``."""
