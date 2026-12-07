from decimal import Decimal
from fractions import Fraction

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from copperlint.core import units as u


@pytest.mark.parametrize(
    ("mm", "nm"),
    [
        ("12.7", 12_700_000),
        (0.1, 100_000),
        (-0.1, -100_000),
        (1, 1_000_000),
        (Decimal("0.0000005"), 0),  # half to even: 0.5 nm -> 0
        ("0.0000015", 2),  # 1.5 nm -> 2
        ("0.0000025", 2),  # 2.5 nm -> 2
        ("-0.0000025", -2),
        ("-0.0000015", -2),
        (" 3.5 ", 3_500_000),
    ],
)
def test_mm_to_nm(mm: object, nm: int) -> None:
    assert u.mm_to_nm(mm) == nm  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "abc", "inf", True, None, [1]])
def test_mm_to_nm_rejects(bad: object) -> None:
    with pytest.raises((ValueError, TypeError)):
        u.mm_to_nm(bad)  # type: ignore[arg-type]


def test_nm_to_mm_exact_repr() -> None:
    assert repr(u.nm_to_mm(1_234_567)) == "1.234567"
    assert u.nm_to_mm(-5) == -0.000005
    with pytest.raises(TypeError):
        u.nm_to_mm(1.0)  # type: ignore[arg-type]


@given(st.integers(min_value=-(2**31) + 1, max_value=2**31 - 1))
def test_mm_nm_round_trip(nm: int) -> None:
    assert u.mm_to_nm(u.nm_to_mm(nm)) == nm


@given(st.integers(min_value=-(10**15), max_value=10**15), st.integers(min_value=1, max_value=10**9))
def test_div_round_half_even(num: int, den: int) -> None:
    exact = Fraction(num, den)
    assert u.div_round(num, den) == round(exact)  # Fraction rounds half to even


def test_div_round_rejects_bad_den() -> None:
    with pytest.raises(ValueError):
        u.div_round(1, 0)


def test_nm2_to_mm2() -> None:
    assert u.nm2_to_mm2(10**12) == 1.0
    assert u.nm2_to_mm2(1_500_000) == 0.000002  # 1.5 um2 -> 2 um2
    assert u.nm2_to_mm2(2_500_000) == 0.000002  # 2.5 um2 -> 2 um2
    assert u.nm2_to_mm2(42_500_000_000) == 0.0425


@pytest.mark.parametrize(
    ("deg", "mdeg"),
    [
        (0, 0),
        (90, 90_000),
        ("-90", 270_000),
        (360, 0),
        (720.5, 500),
        ("12.3455", 12_346),
        ("12.3445", 12_344),
    ],
)
def test_deg_to_mdeg(deg: object, mdeg: int) -> None:
    assert u.deg_to_mdeg(deg) == mdeg  # type: ignore[arg-type]


def test_mdeg_to_deg_and_normalize() -> None:
    assert u.mdeg_to_deg(12_345) == 12.345
    assert u.normalize_mdeg(-1) == 359_999
    assert u.normalize_mdeg(360_000) == 0


def test_round_cost() -> None:
    assert u.round_cost(1.23456749) == 1.234567
    assert u.round_cost(-0.0000001) == 0.0
    assert repr(u.round_cost(-0.0000001)) == "0.0"
    with pytest.raises(ValueError):
        u.round_cost(float("nan"))


def test_coord_bounds() -> None:
    lim = 2**31
    assert u.coord(lim - 1) == lim - 1
    assert u.coord(-(lim - 1)) == -(lim - 1)
    assert u.coord(np.int64(5)) == 5  # type: ignore[arg-type]
    for bad in (lim, -lim, 2**40):
        with pytest.raises(u.CoordinateBoundError):
            u.coord(bad)
    with pytest.raises(TypeError):
        u.coord(1.0)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        u.coord(True)
    with pytest.raises(u.CoordinateBoundError):
        u.coord_mm("2147.483648")  # 2**31 nm
    assert u.coord_mm("2147.483647") == lim - 1


@given(st.integers())
def test_coord_property(v: int) -> None:
    if -(2**31) < v < 2**31:
        assert u.coord(v) == v
        assert u.coord(-v) == -v  # symmetric range: mirroring stays legal
    else:
        with pytest.raises(u.CoordinateBoundError):
            u.coord(v)


def test_check_coords_arrays() -> None:
    out = u.check_coords([1, -2, 3])
    assert out.dtype == np.int64
    with pytest.raises(u.CoordinateBoundError):
        u.check_coords(np.array([0, 2**31], dtype=np.int64))
    with pytest.raises(u.CoordinateBoundError):
        u.check_coords(np.array([2**63], dtype=np.uint64))
    with pytest.raises(TypeError):
        u.check_coords(np.array([1.0]))
    with pytest.raises(TypeError):
        u.check_coords(np.array([True]))
    assert u.check_coords([]).shape == (0,)
    u.check_kernel_extent([2**30 - 1])
    with pytest.raises(u.CoordinateBoundError):
        u.check_kernel_extent([2**30])


_K = st.integers(min_value=-(2**30) + 1, max_value=2**30 - 1)


@given(st.lists(_K, min_size=6, max_size=6))
def test_kernel_extent_cross_product_fits_int64(v: list[int]) -> None:
    # Within KERNEL_LIMIT_NM the cross product of two edge vectors fits int64 exactly.
    x0, y0, x1, y1, x2, y2 = (int(t) for t in u.check_kernel_extent(v))
    a = np.array([x1 - x0, y1 - y0, x2 - x0, y2 - y0], dtype=np.int64)
    cross = a[0] * a[3] - a[1] * a[2]
    assert int(cross) == (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
