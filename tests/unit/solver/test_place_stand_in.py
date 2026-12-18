"""The placer and HARD-OVERLAP read a part without a courtyard the same way (stand-in courtyard)."""

from __future__ import annotations

import numpy as np
import pytest
from hard_boards import MM, Part, build, smd_pad
from place_boards import pot_board
from placer_helpers import full_lint, run

from copperlint.core.geometry import pad_box_on_board
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.legalise import Tolerance


def _hard(static, pl, rt, facts):  # noqa: ANN001, ANN202
    body = full_lint(static, pl, rt, facts)
    return [v for v in body["violations"] if v["tier"] == "HARD"]


@pytest.mark.parametrize("seed", [1, 2])
def test_stacked_pots_end_with_no_hard_and_pads_on_the_board(seed: int) -> None:
    static, pl, rt, facts = pot_board()
    assert _hard(static, pl, rt, facts)
    res = run(static, pl, rt, facts, seed=seed)
    assert _hard(static, res.placement, rt, facts) == []
    out = res.placement.outline.outer.pts
    for i, fp in enumerate(static.footprints):
        for pad in fp.pads:
            pts = pad_box_on_board(
                pad,
                int(res.placement.x[i]),
                int(res.placement.y[i]),
                int(res.placement.rot[i]),
                int(res.placement.side[i]),
            ).pts
            assert pts.min(axis=0).tolist() >= out.min(axis=0).tolist()
            assert pts.max(axis=0).tolist() <= out.max(axis=0).tolist()


def test_shapes_rel_gives_the_stand_in_box() -> None:
    static, _, _ = build([Part("A", no_courtyard=True, pads=(smd_pad("1", -MM, 0), smd_pad("2", MM, 0)))])
    top, bottom = Shapes(static).rel(0, 0, 0)
    assert top == (-MM - 200_000, -200_000, MM + 200_000, 200_000) and bottom is None


def test_margin_is_the_stand_in_threshold_for_a_mixed_pair() -> None:
    z = np.zeros(3, dtype=np.bool_)
    tole = Tolerance(
        z, z, np.array([True, True, False]), np.zeros(3, dtype=np.int64), 0.5, 50_000, 1_000_000, z,
        np.array([True, False, True]), 250_000,
    )  # fmt: skip
    assert tole.margin(0).tolist() == [50_000, 250_000, 50_000]  # stand-in THT: no through-hole allowance
    assert tole.margin(1).tolist() == [250_000, 1_000_000, 250_000]  # own index: real THT
    assert tole.margin(2).tolist() == [50_000, 250_000, 50_000]
