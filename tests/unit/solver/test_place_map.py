"""Placement colour map: grid, predicted and exact cells, passes, bytes and refusals."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from functools import cache
from pathlib import Path

import numpy as np
import pytest
from place_map_helpers import GOLDEN, ROUTED, UNROUTED, Model, golden_cases

from copperlint.core.model import Placement, canonical_json
from copperlint.pipeline import NO_FAB, default_ruleset
from copperlint.rules.base import Move
from copperlint.rules.engine import lint
from copperlint.solver.evaluate import Evaluator
from copperlint.solver.place_map import (
    MAP_PITCHES_NM,
    STATE_EXACT,
    STATE_NONE,
    STATE_OFF,
    STATE_PREDICTED,
    MapRequest,
    PlacementMap,
    _fit,
    _grid,
    cost_u,
    map_evaluator,
    placement_map,
)

HERE = Path(__file__).resolve().parent


@cache
def case(name: str) -> Model:
    return golden_cases()[name]


@cache
def base_map(name: str) -> PlacementMap:
    return case(name).map()


def move_of(m: PlacementMap, k: int) -> Move:
    cx, cy = m.cell_centre(k)
    return Move(rows=(m.row,), x=(cx - m.origin[0],), y=(cy - m.origin[1],), rot=(m.rot,), side=(m.pose[3],))


def moved(pl: Placement, m: PlacementMap, k: int) -> Placement:
    mv = move_of(m, k)
    x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
    x[m.row], y[m.row], rot[m.row] = mv.x[0], mv.y[0], mv.rot[0]
    return Placement(x=x, y=y, rot=rot, side=pl.side, locked=pl.locked, outline=pl.outline)


# ---------------------------------------------------------------------------- 1. grid


def test_grid_anchored_on_kicad_multiples_row_major() -> None:
    m = base_map(UNROUTED)
    assert len(m.state) == m.nx * m.ny > 0
    for k in range(len(m.state)):
        cx, cy = m.cell_centre(k)
        assert cx % m.pitch_nm == 0 and cy % m.pitch_nm == 0
    assert m.cell_centre(1)[0] - m.cell_centre(0)[0] == m.pitch_nm
    assert m.cell_centre(m.nx)[1] - m.cell_centre(0)[1] == m.pitch_nm
    assert m.cell_centre(m.nx)[0] == m.cell_centre(0)[0]


def test_centre_index_rounds_nearest_ties_up_on_negatives() -> None:
    p = 500_000
    assert _grid((-250_001, 0), p, 1, None)[0] == -2  # nearest multiple is -1 -> i0 = -1 - 1
    assert _grid((-250_000, 0), p, 1, None)[0] == -1  # tie goes up: index 0
    assert _grid((250_000, 0), p, 1, None)[0] == 0  # tie goes up: index 1
    assert _grid((249_999, 0), p, 1, None)[0] == -1


def test_grid_trims_to_outline_box() -> None:
    i0, j0, nx, ny = _grid((0, 0), 500_000, 4, (0, 0, 1_000_000, 500_000))
    assert (i0, j0, nx, ny) == (0, 0, 3, 2)
    assert _grid((0, 0), 500_000, 4, (10_000_000, 0, 11_000_000, 1_000_000))[2:] == (0, 0)


def test_pitch_steps_up_then_radius_is_cut() -> None:
    pitch, g = _fit((0, 0), 250_000, 25_000_000, 100, None)
    assert pitch == 2_000_000 and g[2] * g[3] <= 100
    pitch, g = _fit((0, 0), 250_000, 4_000_000, 4_225, None)
    assert pitch == 250_000
    pitch, g = _fit((0, 0), 250_000, 8_000_000, 1_000, None)
    assert pitch == 1_000_000 and g[2] * g[3] <= 1_000
    assert pitch in MAP_PITCHES_NM


def test_pitch_raised_from_recorded() -> None:
    m = case(UNROUTED).map(pitch_nm=250_000, radius_nm=8_000_000, max_cells=500, predict_cells=0)
    assert (m.pitch_raised_from == 250_000) == (m.pitch_nm > 250_000) and m.nx * m.ny <= 500
    assert base_map(UNROUTED).pitch_raised_from is None


def test_cells_past_the_i8_bound_are_off() -> None:
    mdl = case(UNROUTED)
    ev = mdl.evaluator()
    ox = int(ev.static.origin[0])
    req = MapRequest(
        row=0, centre_nm=(ox + 2**31 - 500_000, 0), radius_nm=2_000_000, predict_cells=0, exact_cells=0
    )
    m = placement_map(ev, req, state_hash=mdl.state_hash(), outline_box=None, locked=False)
    off = [k for k, s in enumerate(m.state) if s == STATE_OFF]
    assert off and len(off) < len(m.state)
    for k in off:
        assert abs(m.cell_centre(k)[0] - ox) >= 2**31
        assert m.dc[k] == m.dm[k] == m.ds[k] == m.dh[k] == 0


def snapped(mdl: Model) -> Evaluator:
    """An evaluator whose row 0 stands on a grid point of the 0.5 mm pitch (KiCad frame)."""
    ev = mdl.evaluator()
    poses = list(ev.snapshot())
    x, y, rot, side = poses[0]
    ox, oy = int(ev.static.origin[0]), int(ev.static.origin[1])
    poses[0] = (round((ox + x) / 500_000) * 500_000 - ox, round((oy + y) / 500_000) * 500_000 - oy, rot, side)
    ev.set_poses(poses)
    return ev


def test_here_only_at_current_rotation() -> None:
    mdl = case(UNROUTED)
    ev = snapped(mdl)
    m = mdl.map(ev, predict_cells=0, exact_cells=0)
    assert m.here is not None
    x, y = m.cell_centre(m.here)
    assert (x - m.origin[0], y - m.origin[1]) == (m.pose[0], m.pose[1])
    other = 0 if m.pose[2] != 0 else 90_000
    m2 = mdl.map(ev, rot=other, predict_cells=0, exact_cells=0)
    assert m2.here is None


# ---------------------------------------------------------------------------- 2. predicted cells


@pytest.mark.parametrize("name", [UNROUTED, ROUTED])
def test_predicted_cells_equal_evaluate(name: str) -> None:
    mdl = case(name)
    ev = mdl.evaluator()
    m = mdl.map(ev)
    seen = 0
    for k, s in enumerate(m.state):
        if s not in (STATE_PREDICTED, STATE_EXACT):
            continue
        e = ev.evaluate(move_of(m, k), forbid_hard_increase=True, exact=True, shaping=True)
        assert (m.dc[k], m.dm[k]) == (e.dc, e.dm) or s == STATE_EXACT
        if s == STATE_PREDICTED:
            assert (m.ds[k], m.dh[k]) == ((0, 0) if e.rejected else (cost_u(e.dsoft), cost_u(e.dshape)))
            if (m.dc[k], m.dm[k]) > (0, 0):
                assert m.ds[k] == m.dh[k] == 0
        seen += 1
    assert seen == m.spent_predict > 0


# ---------------------------------------------------------------------------- 3. exact cells


def exact_cells(m: PlacementMap) -> list[int]:
    return [k for k, s in enumerate(m.state) if s == STATE_EXACT]


def test_exact_cells_equal_fresh_lint_unrouted() -> None:
    mdl = case(UNROUTED)
    m = base_map(UNROUTED)
    assert m.not_repriced == ()
    base = lint(
        mdl.static, mdl.placement, mdl.routing, mdl.intent, NO_FAB, default_ruleset(), facts=mdl.facts
    )["body"]["summary"]
    picks = exact_cells(m)
    assert picks
    for k in picks:
        pl = moved(mdl.placement, m, k)
        s = lint(mdl.static, pl, mdl.routing, mdl.intent, NO_FAB, default_ruleset(), facts=mdl.facts)["body"][
            "summary"
        ]
        assert m.dc[k] == s["hard"] - base["hard"]
        assert m.dm[k] == round(s["hard_magnitude"] * 1_000_000) - round(base["hard_magnitude"] * 1_000_000)
        assert m.ds[k] == cost_u(s["soft_cost"]) - cost_u(base["soft_cost"])


def test_exact_cells_equal_fresh_evaluator_routed() -> None:
    mdl = case(ROUTED)
    ev = mdl.evaluator()
    m = mdl.map(ev)
    assert m.not_repriced == tuple(sorted(ev.frozen_cost)) and m.not_repriced
    base = ev.full_score()
    for k in exact_cells(m):
        fresh = map_evaluator(
            mdl.static,
            moved(mdl.placement, m, k),
            mdl.routing,
            mdl.intent,
            NO_FAB,
            default_ruleset(),
            mdl.facts,
        ).full_score()
        assert m.dc[k] == fresh.hard_count - base.hard_count
        assert m.dm[k] == fresh.hard_magnitude - base.hard_magnitude
        assert m.ds[k] == cost_u(fresh.soft) - cost_u(base.soft)


def test_exact_cells_carry_why_sorted_and_capped() -> None:
    m = base_map(UNROUTED)
    assert sorted(c for c, _ in m.exact) == exact_cells(m)
    for _c, why in m.exact:
        assert len(why) <= 3
        assert list(why) == sorted(why, key=lambda p: (-abs(p[1]), p[0]))


# ---------------------------------------------------------------------------- 4. bytes


@pytest.mark.parametrize("name", [UNROUTED, ROUTED])
def test_same_state_same_bytes(name: str) -> None:
    assert case(name).map().to_bytes() == base_map(name).to_bytes()


@pytest.mark.parametrize("name", [UNROUTED, ROUTED])
def test_matches_committed_golden(name: str) -> None:
    assert (GOLDEN / f"{name}.json").read_bytes() == base_map(name).to_bytes() + b"\n"


def test_same_bytes_in_another_process() -> None:
    code = (
        "import sys, hashlib\n"
        f"sys.path.insert(0, {str(HERE)!r})\n"
        "from place_map_helpers import load_model\n"
        f"m = load_model({UNROUTED!r}, routed=False).map()\n"
        "print(hashlib.sha256(m.to_bytes()).hexdigest())\n"
    )
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == hashlib.sha256(base_map(UNROUTED).to_bytes()).hexdigest()


def test_canonical_json_refuses_a_float() -> None:
    with pytest.raises(TypeError):
        canonical_json({"ds": 1.5}, allow_float=False)
    assert isinstance(base_map(UNROUTED).body()["clip"], int)


# ---------------------------------------------------------------------------- 5. pass order


def d2_of(m: PlacementMap, k: int) -> int:
    px, py = m.origin[0] + m.pose[0], m.origin[1] + m.pose[1]
    p = m.pitch_nm
    ci, cj = (2 * px + p) // (2 * p), (2 * py + p) // (2 * p)
    j, i = divmod(k, m.nx)
    return (m.i0 + i - ci) ** 2 + (m.j0 + j - cj) ** 2


def test_zero_budget_computes_nothing() -> None:
    m = case(UNROUTED).map(predict_cells=0)
    assert set(m.state) <= {STATE_NONE, STATE_OFF}
    assert m.spent_predict == m.spent_exact == 0 and m.exact == () and m.clip == 0


def test_partial_budget_covers_the_nearest_cells_first() -> None:
    m = case(UNROUTED).map(predict_cells=20, exact_cells=0)
    done = [k for k, s in enumerate(m.state) if s == STATE_PREDICTED]
    todo = [k for k, s in enumerate(m.state) if s == STATE_NONE]
    assert len(done) == m.spent_predict == 20
    assert max(d2_of(m, k) for k in done) <= min(d2_of(m, k) for k in todo)


def test_exact_picks_are_the_first_of_the_sort_key() -> None:
    mdl = case(UNROUTED)
    pred = mdl.map(exact_cells=0)
    assert pred.spent_exact == 0
    cands = sorted(
        (pred.dc[k], pred.dm[k], pred.ds[k], pred.dh[k], d2_of(pred, k), *divmod(k, pred.nx), k)
        for k, s in enumerate(pred.state)
        if s == STATE_PREDICTED and (pred.dc[k], pred.dm[k]) <= (0, 0)
    )
    full = mdl.map(exact_cells=3)
    assert full.spent_exact == 3
    assert set(exact_cells(full)) == {c[-1] for c in cands[:3]}


# ---------------------------------------------------------------------------- 7. drift and colour mask


@pytest.mark.parametrize("name", [UNROUTED, ROUTED])
def test_no_hard_drift(name: str) -> None:
    assert base_map(name).hard_drift == 0


def test_hard_up_cells_are_masked_and_leave_the_clip() -> None:
    from copperlint.solver.place_map import p95_clip

    m = base_map(UNROUTED)
    live = [
        abs(m.ds[k])
        for k, s in enumerate(m.state)
        if s in (STATE_PREDICTED, STATE_EXACT) and (m.dc[k], m.dm[k]) == (0, 0) and m.ds[k] != 0
    ]
    assert m.clip == p95_clip(live)
    for k, s in enumerate(m.state):
        if s in (STATE_PREDICTED, STATE_EXACT) and (m.dc[k], m.dm[k]) > (0, 0):
            assert m.colour[k] == -1
        if k in m.hard_down:
            assert m.colour[k] == 0 and (m.dc[k], m.dm[k]) < (0, 0)


# ---------------------------------------------------------------------------- 8. refusals


def test_locked_part_is_refused() -> None:
    mdl = case(UNROUTED)
    with pytest.raises(ValueError, match="locked"):
        placement_map(mdl.evaluator(), MapRequest(row=0), state_hash="x", outline_box=None, locked=True)


def test_evaluator_with_other_options_is_refused() -> None:
    mdl = case(UNROUTED)
    plain = Evaluator(
        mdl.static, mdl.placement, mdl.routing, mdl.intent, NO_FAB, default_ruleset(), mdl.facts
    )
    with pytest.raises(ValueError, match="loop_only"):
        placement_map(plain, MapRequest(row=0), state_hash="x", outline_box=None, locked=False)


def test_bad_requests_are_refused() -> None:
    mdl = case(UNROUTED)
    ev = mdl.evaluator()
    for req in (
        MapRequest(row=0, pitch_nm=300_000),
        MapRequest(row=0, radius_nm=500_000),
        MapRequest(row=0, exact_cells=33),
        MapRequest(row=0, rot=45_000),
    ):
        with pytest.raises(ValueError):
            placement_map(ev, req, state_hash="x", outline_box=None, locked=False)
    # a row outside the board is refused before its locked flag is read (no IndexError, no other part's flag)
    for row in (ev.n, 10_000, -1, -ev.n):
        with pytest.raises(ValueError, match="out of range"):
            placement_map(ev, MapRequest(row=row), state_hash="x", outline_box=None, locked=False)


def test_evaluator_is_unchanged_by_a_map() -> None:
    mdl = case(UNROUTED)
    ev = mdl.evaluator()
    key, poses, placement = ev.key(), ev.snapshot(), canonical_json(ev.placement)
    mdl.map(ev)
    assert ev.key() == key and ev.snapshot() == poses and canonical_json(ev.placement) == placement
    assert np.array_equal(ev.placement.x, mdl.placement.x)
