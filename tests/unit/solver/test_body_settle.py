"""Body settles on one shared objective: the same HARD verdict as a full placer run per site, and the HARD
rules the placer loop leaves out (VIA-IN-PAD) still count against a candidate."""

from __future__ import annotations

import random
from dataclasses import replace

import pytest
from assemble_helpers import FAB, RULESET, fixture_board, ic_cluster
from place_boards import synth

from copperlint.core.geometry import pad_center_on_board
from copperlint.core.model import Placement, Routing, Via
from copperlint.pipeline import load_intent
from copperlint.rules.engine import lint
from copperlint.solver.assemble import policy
from copperlint.solver.assemble.body import (
    BodyRequest,
    ChildBody,
    Settler,
    _in_the_way,  # pyright: ignore[reportPrivateUsage]
    _routed_hard,  # pyright: ignore[reportPrivateUsage]
    body_candidates,
    candidate_local,
    make_rel,
    rigid_poses,
)
from copperlint.solver.assemble.subboard import local_lint
from copperlint.solver.place import PlaceConfig, place
from copperlint.solver.place.geom import Shapes, outline_box
from copperlint.solver.place.objective import Objective

INTENT = load_intent(None)


def _with_poses(pl: Placement, poses: dict[int, tuple[int, int, int]]) -> Placement:
    x, y, rot = pl.x.copy(), pl.y.copy(), pl.rot.copy()
    for r, p in poses.items():
        x[r], y[r], rot[r] = p
    return replace(pl, x=x, y=y, rot=rot)


def _vid(v: object) -> tuple[str, tuple[str, ...], str]:
    return (v.rule, tuple(v.ids), v.discriminator)  # type: ignore[attr-defined]


def _full_settle(static, pl, rt, facts, poses, rows, cfg):  # type: ignore[no-untyped-def]
    """The settle as it was: a placer run with its own objective on the board with ``poses`` applied, then
    a fresh objective of the result for the key and the HARD findings that are new against the start (the
    loop's HARD rules and the ones it leaves out for needing routing)."""
    start = Objective.create(static, pl, rt, INTENT, FAB, RULESET, facts, PlaceConfig(drift_check="off"))
    before = {_vid(v) for v in [*start.hard_violations(), *_routed_hard(start)]}
    res = place(static, _with_poses(pl, poses), rt, INTENT, FAB, RULESET, facts, cfg)
    fin = Objective.create(
        static, res.placement, rt, INTENT, FAB, RULESET, facts, PlaceConfig(drift_check="off")
    )
    hard = [*fin.hard_violations(), *_routed_hard(fin)]
    new = sum(1 for v in hard if _vid(v) not in before)
    key = (len(hard), sum(v.magnitude or 0 for v in hard), fin.key()[2])
    out = {r: (int(res.placement.x[r]), int(res.placement.y[r]), int(res.placement.rot[r])) for r in rows}
    return out, key, new, fin


BOARDS = [
    "i2c-moisture-sensor/i2c-moist-sensor",
    "n0183to2k/n0183to2k",
    "hasp-switchplate/HASwitchPlate",
    None,
]


@pytest.mark.parametrize("name", BOARDS)
@pytest.mark.parametrize("seed", [1, 2])
def test_scoped_settle_gives_the_full_settles_hard_verdict(name: str | None, seed: int) -> None:
    static, pl, rt, facts = synth(30, 7 + seed) if name is None else fixture_board(name)
    rng = random.Random(seed)
    shapes = Shapes(static)
    movable = [i for i in range(pl.n) if not bool(pl.locked[i]) and static.footprints[i].pads]
    obj = Objective.create(static, pl, rt, INTENT, FAB, RULESET, facts, PlaceConfig(drift_check="off"))
    settler = Settler(obj, rt, INTENT, FAB, RULESET, facts)
    x0, y0, x1, y1 = outline_box(pl.outline)
    for k in range(3):  # several settles on one objective: each starts from the restored start
        lead = rng.choice(movable)
        near = sorted(
            movable,
            key=lambda r: (int(pl.x[r]) - int(pl.x[lead])) ** 2 + (int(pl.y[r]) - int(pl.y[lead])) ** 2,
        )
        rows = tuple(sorted(near[: rng.randint(2, 4)]))
        rel = make_rel(pl, lead, rows)
        frame = (rng.randint(x0, x1), rng.randint(y0, y1), rng.choice((0, 90_000, 180_000, 270_000)))
        poses = rigid_poses(frame, rel)
        extra = _in_the_way(shapes, pl, poses, set(rows)) if k % 2 else []
        keys = [static.footprints[r].key for r in rows]
        cfg = PlaceConfig(
            mode="improve",
            seed=seed,
            scope=tuple(keys) + tuple(static.footprints[r].key for r in extra),
            tethers=tuple((static.footprints[r].key, poses[r][0], poses[r][1], 1_000_000) for r in rows),
            max_candidates=1500,
            polish_max_passes=6,
            polish_soft_fixes=bool(k % 2),
            drift_check="off",
        )
        st = settler.settle(poses, (*rows, *extra), cfg, keys)
        want_poses, want_key, want_new, fin = _full_settle(static, pl, rt, facts, poses, (*rows, *extra), cfg)
        assert st.new_hard == want_new
        assert st.key_after[:2] == want_key[:2]
        assert st.key_after[2] == pytest.approx(want_key[2], rel=1e-9, abs=1e-9)
        assert st.poses == want_poses
        local = st.local_of()
        assert local[:2] == local_lint(fin, keys)[0][:2]
        assert local[2] == pytest.approx(local_lint(fin, keys)[0][2], rel=1e-9, abs=1e-9)
        assert obj.snapshot() == settler.start_poses  # moved back
    obj.check_drift("after the settles")  # the running key still equals a full evaluation


def _via_on_pad(static, pl, rows, poses):  # type: ignore[no-untyped-def]
    """A through via on the centre of a member's SMD pad at ``poses``, on the pad's net, that the full lint
    reports as VIA-IN-PAD; ``None`` when no pad gives one."""
    for r in rows:
        x, y, rot = poses[r]
        for pad in static.footprints[r].pads:
            if pad.net is None:
                continue
            at = pad_center_on_board(pad, x, y, rot, int(pl.side[r]))
            via = Via((int(at[0]), int(at[1])), 450_000, 200_000, ("F.Cu", "B.Cu"), net=pad.net)
            rt = Routing(vias=(via,))
            body = lint(static, _with_poses(pl, poses), rt, INTENT, FAB, RULESET)["body"]
            if body["summary"]["by_rule"].get("VIA-IN-PAD", {}).get("count", 0):
                return rt
    return None


def test_a_candidate_that_puts_a_pad_on_a_via_is_not_chosen() -> None:
    (static, pl, rt0, facts), rows, ic = ic_cluster(n_caps=3)
    body_rows = tuple(r for r in rows if r != ic)[:3]
    lead = body_rows[0]
    child = ChildBody("b", lead, body_rows, make_rel(pl, lead, body_rows), {r: 300_000 for r in body_rows})
    req = BodyRequest(child, None, (), k=3, sites_max=60, settle_budget=400)
    clean = body_candidates(static, pl, rt0, INTENT, FAB, RULESET, facts, req)
    first = clean[0]
    assert policy.decide(_view(clean)).candidate == 0  # without the via the best site is taken
    rt = _via_on_pad(static, pl, body_rows, first.poses)
    assert rt is not None
    start = lint(static, pl, rt, INTENT, FAB, RULESET)["body"]["summary"]
    assert "VIA-IN-PAD" not in start["by_rule"] or start["by_rule"]["VIA-IN-PAD"]["count"] == 0
    cands = body_candidates(static, pl, rt, INTENT, FAB, RULESET, facts, req)
    for c in cands:
        hits = lint(static, _with_poses(pl, dict(c.poses)), rt, INTENT, FAB, RULESET)["body"]["summary"]
        on_via = hits["by_rule"].get("VIA-IN-PAD", {}).get("count", 0)
        if on_via:  # the routed HARD rule counts against the candidate
            assert c.new_hard >= on_via  # (its key may still fall: the settle can clear other findings)
    dec = policy.decide(_view(cands))
    assert dec.action == "choose" and dec.candidate is not None
    chosen = cands[dec.candidate]
    after = lint(static, _with_poses(pl, dict(chosen.poses)), rt, INTENT, FAB, RULESET)["body"]["summary"]
    assert after["by_rule"].get("VIA-IN-PAD", {}).get("count", 0) == 0
    assert after["hard"] <= start["hard"]  # the HARD gate would keep the step
    assert candidate_local(chosen)[0] == 0


def _view(cands):  # type: ignore[no-untyped-def]
    return {
        "phase": "floor",
        "attempts": 0,
        "candidates": [{"index": c.index, "new_hard": c.new_hard, "d_hard": int(c.delta[0])} for c in cands],
    }
