"""Angles, rotation, footprint-to-board transforms."""

import hashlib
import math

import numpy as np
import pytest

from copperlint.core import geometry as g
from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    StackUp,
)
from copperlint.core.units import QUARTER_TURN_MDEG, check_coords

Q = 1 << 30


def test_sincos_exact_at_quarter_turns() -> None:
    assert g.sincos_q30(0) == (0, Q)
    assert g.sincos_q30(90_000) == (Q, 0)
    assert g.sincos_q30(180_000) == (0, -Q)
    assert g.sincos_q30(270_000) == (-Q, 0)
    assert g.sincos_q30(360_000) == (0, Q)
    assert g.sincos_q30(-90_000) == (-Q, 0)


def test_sincos_known_values() -> None:
    s, c = g.sincos_q30(30_000)
    assert s == Q // 2
    assert c == round(math.cos(math.pi / 6) * Q)
    s, c = g.sincos_q30(45_000)
    assert s == c == round(math.sqrt(0.5) * Q)


def test_sincos_matches_libm_within_one_unit() -> None:
    for a in range(0, 360_000, 997):
        s, c = g.sincos_q30(a)
        assert abs(s - math.sin(math.radians(a / 1000)) * Q) < 1.01
        assert abs(c - math.cos(math.radians(a / 1000)) * Q) < 1.01


def test_sincos_table_golden_digest() -> None:
    h = hashlib.sha256()
    for a in range(0, 360_000, 500):
        s, c = g.sincos_q30(a)
        h.update(f"{a},{s},{c}\n".encode("ascii"))
    assert h.hexdigest() == GOLDEN_TABLE_SHA256


GOLDEN_TABLE_SHA256 = "b8d443d2e5f814c4a94d14f5f9bf37385e5a3a7bbe04de70f8f0088253ed3f01"


@pytest.mark.parametrize("k", range(4))
def test_rotate_exact_at_quarter_turns(k: int) -> None:
    p = (1_234_567, -7_654_321)
    out = g.rotate(p, k * QUARTER_TURN_MDEG)
    u, v = p
    expect = [(u, v), (v, -u), (-u, -v), (-v, u)][k]
    assert out == expect


def test_rotate_sign_convention() -> None:
    # y down, R(90)(1, 0) = (0, -1): counter-clockwise on screen
    assert g.rotate((1000, 0), 90_000) == (0, -1000)


def test_rotate_30_degrees_one_nm() -> None:
    assert g.rotate((1_000_000, 0), 30_000) == (866_025, -500_000)


def test_to_board_matches_scalar_and_orders_mirror_first() -> None:
    pts = np.array([[1_000_000, 2_000_000], [-3, 7]], dtype=np.int64)
    top = g.to_board(pts, 10, 20, 90_000, 0)
    assert top.tolist() == [[2_000_000 + 10, -1_000_000 + 20], [7 + 10, 3 + 20]]
    bot = g.to_board(pts, 10, 20, 90_000, 1)
    # mirror (x, -y) = (1e6, -2e6) then R(90): (v, -u) = (-2e6, -1e6)
    assert bot[0].tolist() == [-2_000_000 + 10, -1_000_000 + 20]
    for row, p in zip(bot.tolist(), pts.tolist(), strict=True):
        assert tuple(row) == g.point_to_board((p[0], p[1]), 10, 20, 90_000, 1)


def test_to_board_empty_and_bad_shape() -> None:
    assert g.to_board(np.empty((0, 2), dtype=np.int64), 0, 0, 0, 0).shape == (0, 2)
    with pytest.raises(ValueError):
        g.to_board(np.zeros((3, 3), dtype=np.int64), 0, 0, 0, 0)


def test_to_board_rejects_out_of_bound() -> None:
    with pytest.raises(ValueError):
        g.to_board(np.array([[2**31, 0]], dtype=np.int64), 0, 0, 0, 0)


@pytest.mark.parametrize(
    ("pad_a", "rot", "side", "expect"),
    [
        (10_000, 20_000, 0, 30_000),
        (10_000, 20_000, 1, 10_000),
        (30_000, 20_000, 1, 350_000),
        (350_000, 20_000, 0, 10_000),
    ],
)
def test_pad_abs_angle(pad_a: int, rot: int, side: int, expect: int) -> None:
    assert g.pad_abs_angle(pad_a, rot, side) == expect


def _fp(mount: list[Polygon], opp: list[Polygon] | None = None) -> Footprint:
    pad = Pad("1", PadKind.SMD, PadShape.RECT, (1_000_000, 0), 0, (400_000, 200_000), ("F.Cu",))
    return Footprint("R1", "u1", "lib:R", (pad,), tuple(mount), tuple(opp or ()))


def _static(fp: Footprint) -> BoardStatic:
    return BoardStatic((fp,), (), StackUp((), 1_600_000))


def _placement(x: int, y: int, rot: int, side: int) -> Placement:
    sq = Polygon(np.array([[0, 0], [10, 0], [10, 10], [0, 10]], dtype=np.int64))
    return Placement(
        np.array([x]),
        np.array([y]),
        np.array([rot]),
        np.array([side], dtype=np.int8),
        np.array([False]),
        Outline(sq),
    )


def test_courtyards_top_and_bottom_sides() -> None:
    mount = Polygon(
        np.array([[0, 0], [2_000_000, 0], [2_000_000, 1_000_000], [0, 1_000_000]], dtype=np.int64)
    )
    opp = Polygon(np.array([[0, 0], [100, 0], [100, 100], [0, 100]], dtype=np.int64))
    st = _static(_fp([mount], [opp]))
    top, bot = g.courtyards_on_board(st, _placement(5, 6, 0, 0), 0)
    assert top[0].pts.tolist() == (mount.pts + [5, 6]).tolist()
    assert bot[0].pts.tolist() == (opp.pts + [5, 6]).tolist()
    top, bot = g.courtyards_on_board(st, _placement(5, 6, 0, 1), 0)
    assert top[0].pts.tolist() == (opp.pts * [1, -1] + [5, 6]).tolist()
    assert bot[0].pts.tolist() == (mount.pts * [1, -1] + [5, 6]).tolist()


def test_pad_center_and_box() -> None:
    fp = _fp([])
    pad = fp.pads[0]
    assert g.pad_center_on_board(pad, 0, 0, 90_000, 0) == (0, -1_000_000)
    assert g.pad_center_on_board(pad, 0, 0, 0, 1) == (1_000_000, 0)
    box = g.pad_box_on_board(pad, 0, 0, 90_000, 0)
    xs, ys = box.pts[:, 0], box.pts[:, 1]
    assert (xs.min(), xs.max()) == (-100_000, 100_000)
    assert (ys.min(), ys.max()) == (-1_200_000, -800_000)


def test_repeated_quarter_rotation_is_exact() -> None:
    p = (123_456_789, -987_654_321)
    q = p
    for _ in range(1000):
        q = g.rotate(q, 90_000)
    assert q == p  # 1000 = 250 full turns


def test_results_are_plain_ints() -> None:
    s, c = g.sincos_q30(12_345)
    assert type(s) is int and type(c) is int
    assert all(type(v) is int for v in g.rotate((5, 6), 12_345))
    assert check_coords(g.to_board(np.array([[5, 6]], dtype=np.int64), 0, 0, 12_345, 0)).dtype == np.int64
