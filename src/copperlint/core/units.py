"""Integer units and their conversions.

Inside copperlint every length is an ``int`` in nanometres (``Nm``), every area an ``int`` in square
nanometres (``Nm2``) and every angle an ``int`` in millidegrees (``MilliDeg``). Millimetres and degrees
appear only at I/O boundaries (file readers, reports, the agent interface).

Rounding rule, used everywhere a value becomes an integer: round half to even on the exact decimal or
rational value. Floats given in mm or degrees are first read as their shortest round-trip decimal
(``repr``), so ``0.1`` mm is exactly ``100_000`` nm.

Coordinate bound: a coordinate is valid when ``-COORD_LIMIT_NM < v < COORD_LIMIT_NM`` (``|v| <= 2**31 - 1``,
the int32 range KiCad itself uses, made symmetric so that negation and mirroring stay in range). The product
of two coordinates then fits int64. Products of coordinate *differences* need the tighter
``KERNEL_LIMIT_NM`` (see ``check_kernel_extent``) before they are computed in numpy int64.
"""

from __future__ import annotations

import math
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import TypeAlias

import numpy as np
from numpy.typing import ArrayLike, NDArray

Nm: TypeAlias = int
"""Length in nanometres."""
Nm2: TypeAlias = int
"""Area in square nanometres."""
MilliDeg: TypeAlias = int
"""Angle in millidegrees; normalised angles lie in ``[0, FULL_TURN_MDEG)``."""

NM_PER_MM: int = 1_000_000
NM2_PER_MM2: int = NM_PER_MM * NM_PER_MM
MDEG_PER_DEG: int = 1_000
FULL_TURN_MDEG: MilliDeg = 360_000
QUARTER_TURN_MDEG: MilliDeg = 90_000

COORD_LIMIT_NM: int = 2**31
"""Exclusive bound on ``|coordinate|`` in nm (about 2.1 m)."""

KERNEL_LIMIT_NM: int = 2**30
"""Exclusive bound on ``|coordinate|`` (board-local) for int64 numpy kernels. Differences then stay below
2**31, products of differences below 2**62 and a 2x2 cross product below 2**63."""

REPORT_LENGTH_DECIMALS: int = 6
"""Lengths in mm are exact at 6 decimals (1 nm)."""
REPORT_AREA_DECIMALS: int = 6
"""Areas in mm2 are rounded half to even to 6 decimals (1 um2)."""
REPORT_ANGLE_DECIMALS: int = 3
"""Angles in degrees are exact at 3 decimals (1 millidegree)."""
REPORT_COST_DECIMALS: int = 6
"""Dimensionless costs are rounded half to even to 6 decimals after summation."""

_NM_PER_MM_DEC = Decimal(NM_PER_MM)
_MDEG_PER_DEG_DEC = Decimal(MDEG_PER_DEG)


class CoordinateBoundError(ValueError):
    """A coordinate lies outside the supported range."""


def _to_decimal(value: str | int | float | Decimal) -> Decimal:
    if isinstance(value, bool):
        raise TypeError("bool is not a quantity")
    if isinstance(value, Decimal):
        d = value
    elif isinstance(value, int):
        d = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite quantity: {value!r}")
        d = Decimal(repr(value))
    elif isinstance(value, str):
        try:
            d = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"not a decimal number: {value!r}") from exc
    else:
        raise TypeError(f"unsupported quantity type: {type(value).__name__}")
    if not d.is_finite():
        raise ValueError(f"non-finite quantity: {value!r}")
    return d


def _round_half_even(d: Decimal) -> int:
    return int(d.to_integral_value(rounding=ROUND_HALF_EVEN))


def div_round(num: int, den: int) -> int:
    """Integer division rounded half to even (exact; works for negative ``num``). ``den`` must be > 0."""
    if den <= 0:
        raise ValueError("den must be positive")
    q, r = divmod(num, den)  # floor division: 0 <= r < den
    twice = 2 * r
    if twice > den or (twice == den and q & 1):
        q += 1
    return q


def mm_to_nm(mm: str | int | float | Decimal) -> Nm:
    """Millimetres to nanometres, round half to even. Accepts file strings such as ``"12.7"``."""
    return _round_half_even(_to_decimal(mm) * _NM_PER_MM_DEC)


def nm_to_mm(nm: Nm) -> float:
    """Nanometres to millimetres: one correctly rounded division; ``repr`` gives at most 6 decimals."""
    return _check_int(nm) / NM_PER_MM


def nm2_to_mm2(area: Nm2) -> float:
    """Square nanometres to square millimetres, rounded half to even to 6 decimals (1 um2)."""
    return div_round(_check_int(area), NM2_PER_MM2 // 10**REPORT_AREA_DECIMALS) / 10**REPORT_AREA_DECIMALS


def normalize_mdeg(angle: MilliDeg) -> MilliDeg:
    """Angle into ``[0, FULL_TURN_MDEG)``."""
    return _check_int(angle) % FULL_TURN_MDEG


def deg_to_mdeg(deg: str | int | float | Decimal) -> MilliDeg:
    """Degrees to normalised millidegrees, round half to even. ``-90`` gives ``270_000``."""
    return normalize_mdeg(_round_half_even(_to_decimal(deg) * _MDEG_PER_DEG_DEC))


def mdeg_to_deg(angle: MilliDeg) -> float:
    """Millidegrees to degrees (exact at 3 decimals). Does not normalise."""
    return _check_int(angle) / MDEG_PER_DEG


def round_cost(value: float) -> float:
    """Round a dimensionless cost half to even to ``REPORT_COST_DECIMALS`` (on the exact binary value).

    Use only once, on the final ``math.fsum`` of unrounded terms. ``-0.0`` becomes ``0.0``.
    """
    if not math.isfinite(value):
        raise ValueError(f"non-finite cost: {value!r}")
    r = round(value, REPORT_COST_DECIMALS)
    return 0.0 if r == 0 else r


def _check_int(v: object) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, np.integer)):
        raise TypeError(f"expected an integer, got {type(v).__name__}")
    return int(v)


def coord(v: int) -> Nm:
    """Checked coordinate constructor: returns ``v`` as ``int`` or raises ``CoordinateBoundError``."""
    iv = _check_int(v)
    if not -COORD_LIMIT_NM < iv < COORD_LIMIT_NM:
        raise CoordinateBoundError(f"coordinate {iv} nm outside +/-(2**31 - 1)")
    return iv


def coord_mm(mm: str | int | float | Decimal) -> Nm:
    """``coord(mm_to_nm(mm))``."""
    return coord(mm_to_nm(mm))


def check_coords(values: ArrayLike, limit: int = COORD_LIMIT_NM) -> NDArray[np.int64]:
    """Vectorised checked constructor: returns an int64 array or raises ``CoordinateBoundError``.

    Floats are rejected even when integral, so that a float never enters the model unnoticed.
    """
    arr = np.asarray(values)
    if arr.dtype == np.bool_ or not np.issubdtype(arr.dtype, np.integer):
        if arr.size == 0:
            return np.zeros(arr.shape, dtype=np.int64)
        raise TypeError(f"expected an integer array, got dtype {arr.dtype}")
    if arr.dtype == np.uint64 and arr.size and int(arr.max()) >= limit:
        raise CoordinateBoundError(f"coordinate outside +/-({limit} - 1)")
    out = arr.astype(np.int64, copy=False)
    if out.size and (int(out.min()) <= -limit or int(out.max()) >= limit):
        raise CoordinateBoundError(f"coordinate outside +/-({limit} - 1)")
    return out


def check_kernel_extent(values: ArrayLike) -> NDArray[np.int64]:
    """``check_coords`` with ``KERNEL_LIMIT_NM``; call once per board before int64 numpy kernels."""
    return check_coords(values, KERNEL_LIMIT_NM)
