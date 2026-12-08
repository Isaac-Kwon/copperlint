"""Scoped runs, tethers and bodies in the placer (config, constraints, moves, legalise)."""

from __future__ import annotations

import numpy as np
import pytest
from assemble_helpers import fixture_board
from place_boards import synth
from placer_helpers import full_lint, poses, run

from copperlint.solver.place import BodySpec, PlaceConfig
from copperlint.solver.place.constraints import build_constraints


@pytest.mark.parametrize("mode", ["improve", "readjust", "scratch"])
def test_scope_moves_only_its_rows_synthetic(mode: str) -> None:
    static, pl, rt, facts = synth(16, 5, off_board=True)
    scope = tuple(static.footprints[i].key for i in (2, 5, 9))
    res = run(static, pl, rt, facts, mode=mode, scope=scope, seed=2)
    assert set(res.moved) <= {2, 5, 9}
    assert res.moved
    for i in range(len(static.footprints)):
        if i not in (2, 5, 9):
            assert "out_of_scope" in res.constraints.reasons[i]
            assert poses(res.placement)[i] == poses(pl)[i]


@pytest.mark.parametrize("mode", ["improve", "readjust", "scratch"])
def test_scope_moves_only_its_rows_on_a_fixture(mode: str) -> None:
    static, pl, rt, facts = fixture_board("n0183to2k/n0183to2k")
    rows = (3, 11, 20)
    scope = tuple(static.footprints[i].key for i in rows)
    res = run(static, pl, rt, facts, mode=mode, scope=scope, max_candidates=3000)
    assert set(res.moved) <= set(rows)


def test_scope_none_is_the_old_behaviour() -> None:
    static, pl, rt, facts = synth(14, 4)
    a = run(static, pl, rt, facts, seed=1)
    b = run(static, pl, rt, facts, seed=1, scope=tuple(fp.key for fp in static.footprints))
    assert poses(a.placement) == poses(b.placement)
    assert a.constraints.reasons == b.constraints.reasons
    d = PlaceConfig().as_dict()
    assert not {"scope", "tethers", "bodies"} & set(d)


def test_config_hash_follows_scope_tethers_bodies_and_ignores_order() -> None:
    base = PlaceConfig()
    t1, t2 = ("a", 1, 2, 3), ("b", 4, 5, 6)
    b1, b2 = BodySpec("x", "p", ("p", "q")), BodySpec("y", "r", ("s", "r"))
    hashes = {
        base.config_hash(),
        PlaceConfig(scope=("a",)).config_hash(),
        PlaceConfig(scope=()).config_hash(),
        PlaceConfig(tethers=(t1,)).config_hash(),
        PlaceConfig(bodies=(b1,)).config_hash(),
    }
    assert len(hashes) == 5
    assert PlaceConfig(scope=("a", "b")).config_hash() == PlaceConfig(scope=("b", "a")).config_hash()
    assert PlaceConfig(tethers=(t1, t2)).config_hash() == PlaceConfig(tethers=(t2, t1)).config_hash()
    assert (
        PlaceConfig(bodies=(b1, b2)).config_hash()
        == PlaceConfig(bodies=(b2, BodySpec("x", "p", ("q", "p")))).config_hash()
    )


def test_tether_rejects_bad_values() -> None:
    with pytest.raises(ValueError):
        PlaceConfig(tethers=(("a", 0, 0, -1),))
    with pytest.raises(ValueError):
        PlaceConfig(tethers=(("a", 0, 0, 1), ("a", 0, 0, 2)))


def test_tether_ok_and_radius_zero_pins_rotation() -> None:
    static, pl, rt, facts = synth(10, 2)
    k0, k1 = static.footprints[0].key, static.footprints[1].key
    x1, y1 = int(pl.x[1]), int(pl.y[1])
    cfg = PlaceConfig(tethers=((k0, 0, 0, 2_000_000), (k1, x1, y1, 0)))
    cons = build_constraints(static, pl, rt, {}, facts, cfg)
    assert cons.tether_ok(0, 1_000_000, 1_000_000) or int(pl.x[0]) ** 2 + int(pl.y[0]) ** 2 > 4e12
    assert cons.tether_ok(2, 123, 456)  # no tether
    assert cons.rot_sets[1] == (int(pl.rot[1]),)
    assert cons.tether_ok(1, x1, y1) and not cons.tether_ok(1, x1 + 100_000, y1)


def test_a_body_moves_rigidly_and_makes_no_group_finding() -> None:
    static, pl, rt, facts = synth(20, 6, off_board=True)
    rows = (4, 7, 12)
    keys = tuple(static.footprints[i].key for i in rows)
    body = BodySpec("b1", keys[0], keys)
    res = run(static, pl, rt, facts, mode="scratch", bodies=(body,), seed=3)
    grp = [g for g in res.groups if g.kind == "body"]
    assert len(grp) == 1 and grp[0].macro and grp[0].members == rows
    assert all(res.constraints.macro_of[r] == "b1" for r in rows)

    def rel(p: object) -> list[tuple[int, int, int]]:
        x, y, rot = p.x, p.y, p.rot  # type: ignore[attr-defined]
        return [
            (int(x[r] - x[rows[0]]), int(y[r] - y[rows[0]]), int(rot[r] - rot[rows[0]]) % 360_000)
            for r in rows
        ]

    # a rigid move keeps pairwise distances (turns keep them too) and each member's turn relative to the lead
    def d2(p: object) -> list[int]:
        x, y = p.x, p.y  # type: ignore[attr-defined]
        return [int((x[a] - x[b]) ** 2 + (y[a] - y[b]) ** 2) for a in rows for b in rows]

    assert d2(res.placement) == d2(pl)
    assert [c[2] for c in rel(res.placement)] == [c[2] for c in rel(pl)]
    assert not [
        v for v in full_lint(static, res.placement, rt, facts)["violations"] if v["rule"] == "PROX-GROUP"
    ]


def test_a_frozen_member_freezes_the_body_and_scope_does_too() -> None:
    static, pl, rt, facts = synth(12, 6)
    keys = tuple(static.footprints[i].key for i in (1, 2, 3))
    body = BodySpec("b", keys[0], keys)
    cons = build_constraints(static, pl, rt, {}, facts, PlaceConfig(bodies=(body,), held=(keys[1],)))
    assert all(cons.frozen(r) for r in (1, 2, 3))
    cons2 = build_constraints(static, pl, rt, {}, facts, PlaceConfig(bodies=(body,), scope=keys[:2]))
    assert all(cons2.frozen(r) for r in (1, 2, 3))
    assert np.all([not cons2.frozen(r) for r in ()])
