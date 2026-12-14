"""The LG-8 perturbations of the pattern test board: each one changes exactly the poses it names."""

from __future__ import annotations

import pytest
from pattern_board_builder import PartSpec, parts

from copperlint.tools.defects_patterns import NAMED, NM_PER_MM, PERTURBATIONS, ROLES, Pose, perturb


def _poses(board: list[PartSpec]) -> dict[str, Pose]:
    return {p.name: (round(p.x * NM_PER_MM), round(p.y * NM_PER_MM), round(p.rot * 1000)) for p in board}


@pytest.fixture
def base() -> dict[str, Pose]:
    return _poses(parts(sheets=True, placement="ideal"))


def _changed(before: dict[str, Pose], after: dict[str, Pose]) -> set[str]:
    return {name for name in before if before[name] != after[name]}


def test_registry_lists_p1_to_p8() -> None:
    assert PERTURBATIONS == tuple(f"P{i}" for i in range(1, 9))
    assert set(NAMED) == set(PERTURBATIONS)


@pytest.mark.parametrize("kind", PERTURBATIONS)
def test_changes_exactly_the_named_poses(base: dict[str, Pose], kind: str) -> None:
    after = perturb(base, kind)
    assert set(after) == set(base)
    assert _changed(base, after) == set(NAMED[kind])


@pytest.mark.parametrize("kind", PERTURBATIONS)
def test_input_is_not_mutated(base: dict[str, Pose], kind: str) -> None:
    snapshot = dict(base)
    perturb(base, kind)
    assert base == snapshot


def test_unknown_kind_is_rejected(base: dict[str, Pose]) -> None:
    with pytest.raises(ValueError, match="P9"):
        perturb(base, "P9")


def test_p1_moves_one_member_half_mm_in_x(base: dict[str, Pose]) -> None:
    x, y, rot = base["CH3/C1"]
    assert perturb(base, "P1")["CH3/C1"] == (x + 500_000, y, rot)


def test_p2_shifts_channel_three_rigidly_in_x(base: dict[str, Pose]) -> None:
    after = perturb(base, "P2")
    for role in ROLES:
        x, y, rot = base[f"CH3/{role}"]
        assert after[f"CH3/{role}"] == (x + 300_000, y, rot)


def test_p3_swaps_channels_three_and_six_rigidly(base: dict[str, Pose]) -> None:
    after = perturb(base, "P3")
    delta = base["CH6/U"][1] - base["CH3/U"][1]
    assert after["CH3/U"][1] == base["CH6/U"][1]
    assert after["CH6/U"][1] == base["CH3/U"][1]
    for role in ROLES:
        x3, y3, r3 = base[f"CH3/{role}"]
        x6, y6, r6 = base[f"CH6/{role}"]
        assert after[f"CH3/{role}"] == (x3, y3 + delta, r3)
        assert after[f"CH6/{role}"] == (x6, y6 - delta, r6)


def test_p4_puts_channel_three_c1_inside_channel_four_box(base: dict[str, Pose]) -> None:
    board = {p.name: p for p in parts(sheets=True, placement="ideal")}
    ch4 = [board[f"CH4/{role}"] for role in ROLES]
    left = min(p.x - p.half[0] for p in ch4)
    right = max(p.x + p.half[0] for p in ch4)
    bottom = min(p.y - p.half[1] for p in ch4)
    top = max(p.y + p.half[1] for p in ch4)
    x_nm, y_nm, _ = perturb(base, "P4")["CH3/C1"]
    assert left <= x_nm / NM_PER_MM <= right
    assert bottom <= y_nm / NM_PER_MM <= top
    assert board["CH3/C1"].y < bottom  # it started outside channel four's box


def test_p5_swaps_bank_resistors_two_and_five(base: dict[str, Pose]) -> None:
    after = perturb(base, "P5")
    assert after["RB2"] == base["RB5"]
    assert after["RB5"] == base["RB2"]


def test_p6_moves_j4_half_mm_along_the_edge(base: dict[str, Pose]) -> None:
    x, y, rot = base["J4"]
    assert perturb(base, "P6")["J4"] == (x, y + 500_000, rot)


def test_p7_puts_r1_one_mm_west_of_j1(base: dict[str, Pose]) -> None:
    j1_x = base["J1"][0]
    _, y, rot = base["CH1/R"]
    after = perturb(base, "P7")["CH1/R"]
    assert after == (j1_x - 1_000_000, y, rot)
    assert after[0] < j1_x


def test_p8_shifts_mirror_leg_b_three_tenths_mm_in_y(base: dict[str, Pose]) -> None:
    after = perturb(base, "P8")
    for name in ("B/U", "B/RIN", "B/RFB", "B/CFB"):
        x, y, rot = base[name]
        assert after[name] == (x, y + 300_000, rot)
    for name in ("A/U", "A/RIN", "A/RFB", "A/CFB"):
        assert after[name] == base[name]
