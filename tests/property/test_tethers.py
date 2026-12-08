"""AS-13: after legalise and polish every tethered row is within its radius or no farther than at the start;
radius 0 keeps pose and rotation."""

from __future__ import annotations

import random

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from place_boards import synth

from copperlint.pipeline import NO_FAB, default_ruleset
from copperlint.solver.place import PlaceConfig, place

MM = 1_000_000
RULESET = default_ruleset()


@settings(max_examples=8, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    seed=st.integers(0, 50),
    n=st.integers(10, 18),
    radius_mm=st.sampled_from([0, 0, 1, 3]),
    mode=st.sampled_from(["improve", "readjust"]),
)
def test_tethered_rows_stay_in_range(seed: int, n: int, radius_mm: int, mode: str) -> None:
    static, pl, rt, facts = synth(n, seed)
    rng = random.Random(seed)
    rows = sorted(rng.sample(range(n), 4))
    tethers = []
    for r in rows:
        ax = int(pl.x[r]) + rng.choice([-2, 0, 2]) * MM  # some start outside the radius
        ay = int(pl.y[r]) + rng.choice([-2, 0, 2]) * MM
        if radius_mm == 0:  # a pinned row sits on its point
            ax, ay = int(pl.x[r]), int(pl.y[r])
        tethers.append((static.footprints[r].key, ax, ay, radius_mm * MM))
    cfg = PlaceConfig(
        mode=mode,  # type: ignore[arg-type]
        tethers=tuple(tethers),
        max_candidates=3000,
        polish_max_passes=3,
        seed=seed,
    )
    res = place(static, pl, rt, {}, NO_FAB, RULESET, facts, cfg)
    after = res.placement
    for r, (_k, ax, ay, rad) in zip(rows, tethers, strict=True):
        d2 = (int(after.x[r]) - ax) ** 2 + (int(after.y[r]) - ay) ** 2
        d2_start = (int(pl.x[r]) - ax) ** 2 + (int(pl.y[r]) - ay) ** 2
        assert d2 <= max(rad * rad, d2_start)
        if rad == 0:
            assert (int(after.x[r]), int(after.y[r]), int(after.rot[r])) == (
                int(pl.x[r]),
                int(pl.y[r]),
                int(pl.rot[r]),
            )
