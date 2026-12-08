"""Body candidates (AS-18)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
from assemble_helpers import FAB, RULESET, ic_cluster
from hard_boards import MM, rect

from copperlint.core.geometry import point_in
from copperlint.solver.assemble.body import BodyRequest, ChildBody, Region, body_candidates, make_rel


def _setup():  # type: ignore[no-untyped-def]
    (static, pl, rt, facts), rows, ic = ic_cluster(n_caps=3)
    body_rows = tuple(r for r in rows if r != ic)[:3]
    lead = body_rows[0]
    child = ChildBody("b", lead, body_rows, make_rel(pl, lead, body_rows), {r: 300_000 for r in body_rows})
    return static, pl, rt, facts, child


def _run(static, pl, rt, facts, child, **kw):  # type: ignore[no-untyped-def]
    req = BodyRequest(
        child,
        kw.pop("region", None),
        kw.pop("near", ()),
        k=kw.pop("k", 3),
        sites_max=60,
        settle_budget=400,
        **kw,
    )
    return body_candidates(static, pl, rt, {}, FAB, RULESET, facts, req)


def test_k_distinct_frames_sorted_by_key() -> None:
    static, pl, rt, facts, child = _setup()
    cands = _run(static, pl, rt, facts, child)
    assert 1 <= len(cands) <= 3
    assert len({c.frame for c in cands}) == len(cands)
    keys = [(c.key_after, c.new_hard, c.frame) for c in cands]
    assert keys == sorted(keys)
    assert [c.index for c in cands] == list(range(len(cands)))


def test_inside_the_region() -> None:
    static, pl, rt, facts, child = _setup()
    region = Region(rect(5 * MM, 5 * MM, 20 * MM, 20 * MM))
    cands = _run(static, pl, rt, facts, child, region=region)
    assert cands
    for c in cands:
        # the lattice and abutting sites start inside; settle may nudge by less than the slack
        assert point_in((c.frame[0], c.frame[1]), region.polygon) >= -1 or c.out_of_slack == 0


def test_pinned_body_has_one_candidate() -> None:
    static, pl, rt, facts, child = _setup()
    locked = np.zeros(pl.n, dtype=np.bool_)
    locked[child.lead_row] = True
    cands = _run(static, replace(pl, locked=locked), rt, facts, child)
    assert len(cands) == 1
    assert cands[0].frame[:2] == (int(pl.x[child.lead_row]), int(pl.y[child.lead_row]))


def test_retry_shifts_the_lattice_and_runs_are_deterministic() -> None:
    static, pl, rt, facts, child = _setup()
    a0 = _run(static, pl, rt, facts, child, attempt=0, k=4)
    a0b = _run(static, pl, rt, facts, child, attempt=0, k=4)
    a1 = _run(static, pl, rt, facts, child, attempt=1, k=4)
    assert [c.frame for c in a0] == [c.frame for c in a0b]
    assert {c.frame for c in a0} != {c.frame for c in a1}
