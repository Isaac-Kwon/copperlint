"""The wall-clock cap reaches the site search, and a part parked far from the board still finds a site."""

from __future__ import annotations

import numpy as np
from hard_boards import MM, Part, build, rect, smd_pad
from place_boards import synth
from placer_helpers import FAB, RULESET, run

from copperlint.core.model import Outline, Placement
from copperlint.solver.legalise import STOP_POLL, search_site
from copperlint.solver.place import PlaceConfig, place
from copperlint.solver.place.geom import outline_box
from copperlint.solver.place.objective import Objective


def _ticking(step: float) -> tuple[list[int], object]:
    calls = [0]

    def clock() -> float:
        calls[0] += 1
        return calls[0] * step

    return calls, clock


def test_a_search_with_no_candidate_still_polls_stop() -> None:
    static, pl, rt = build(
        [Part("A", pads=(smd_pad("1", 0, 0, MM, MM),))], Outline(rect(0, 0, 10 * MM, 10 * MM))
    )
    cfg = PlaceConfig()
    obj = Objective.create(static, pl, rt, {}, FAB, RULESET, {}, cfg)
    polls = [0]

    def stop() -> bool:
        polls[0] += 1
        return polls[0] >= 3

    site = search_site(
        obj, 0, centre=(0, 0), rots=[0], spacing=1000, rings=10_000, prefilter=lambda *_: False,
        max_checks=10, stop=stop,
    )  # fmt: skip
    assert site.status == "spent" and polls[0] == 3 and site.checks == 0
    assert STOP_POLL > 1


def test_a_run_past_its_cap_stops_in_the_legaliser_without_a_drift_check() -> None:
    static, pl, rt, facts = synth(60, 3, off_board=True)
    calls, clock = _ticking(1.0)
    cfg = PlaceConfig(mode="scratch", time_cap_s=5.0, max_candidates=2_000_000, polish_max_passes=3)
    res = place(static, pl, rt, {}, FAB, RULESET, facts, cfg, clock=clock)  # type: ignore[arg-type]
    assert res.recorder.time_capped and not res.deterministic
    assert calls[0] < 5_000  # polls stop at the cap; it does not run the candidate budget out


def test_started_moves_the_cap_back() -> None:
    static, pl, rt, facts = synth(20, 4, off_board=True)
    _, clock = _ticking(0.001)
    cfg = PlaceConfig(mode="scratch", time_cap_s=1.0, max_candidates=2_000_000, polish_max_passes=3)
    res = place(static, pl, rt, {}, FAB, RULESET, facts, cfg, clock=clock, started=-1000.0)  # type: ignore[arg-type]
    assert res.recorder.time_capped


def test_a_part_parked_far_from_the_board_is_placed() -> None:
    static, pl, rt, facts = synth(12, 5, off_board=True)
    far = Placement(x=pl.x + 800 * MM, y=pl.y, rot=pl.rot, side=pl.side, locked=pl.locked, outline=pl.outline)
    res = run(static, far, rt, facts, mode="improve", legalise_max_candidates=300)
    assert res.unplaceable == []
    assert res.key_after[0] < res.key_before[0]
    ob = outline_box(pl.outline)
    on = (res.placement.x >= ob[0]) & (res.placement.x <= ob[2])
    assert bool(np.all(on))


def test_a_run_without_a_clock_is_deterministic_per_seed() -> None:
    static, pl, rt, facts = synth(20, 6)
    a = run(static, pl, rt, facts, mode="scratch", seed=2)
    b = run(static, pl, rt, facts, mode="scratch", seed=2)
    assert a.placement.x.tolist() == b.placement.x.tolist()
    assert a.deterministic and b.deterministic
