"""Body candidates (AS-18)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
from assemble_helpers import FAB, RULESET, ic_cluster
from hard_boards import MM, rect

from copperlint.core.model import Polygon
from copperlint.solver.assemble.body import (
    BodyRequest,
    ChildBody,
    Region,
    _region_test,  # pyright: ignore[reportPrivateUsage]
    _settle_fences,  # pyright: ignore[reportPrivateUsage]
    body_candidates,
    make_rel,
)
from copperlint.solver.place.fence import FenceSpec
from copperlint.solver.place.geom import Shapes, outline_box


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
    """A region holds the members' courtyards (not only the lead's origin), also after the settle; a region
    smaller than the body gives no candidate at all."""
    static, pl, rt, facts, child = _setup()
    region = Region(rect(5 * MM, 5 * MM, 30 * MM, 30 * MM))
    cands = _run(static, pl, rt, facts, child, region=region)
    assert cands
    shapes = Shapes(static)
    for c in cands:
        for r in child.rows:
            x, y, rot = c.poses[r]
            b = shapes.both(r, x, y, rot, int(pl.side[r]))
            assert b is not None
            assert 5 * MM <= b[0] and 5 * MM <= b[1] and b[2] <= 30 * MM and b[3] <= 30 * MM
    assert _run(static, pl, rt, facts, child, region=Region(rect(5 * MM, 5 * MM, 15 * MM, 15 * MM))) == ()


def test_a_region_of_some_members_holds_only_those() -> None:
    static, pl, rt, facts, child = _setup()
    one = child.rows[1]
    reg = Region(rect(30 * MM, 30 * MM, 48 * MM, 48 * MM), "r", frozenset({one}))
    cands = _run(static, pl, rt, facts, child, regions=(reg,))
    assert cands
    shapes = Shapes(static)
    for c in cands:
        x, y, rot = c.poses[one]
        b = shapes.both(one, x, y, rot, int(pl.side[one]))
        assert b is not None and 30 * MM <= b[0] and 30 * MM <= b[1] and b[2] <= 48 * MM and b[3] <= 48 * MM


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


def _apart(static, pl):  # type: ignore[no-untyped-def]
    """Two members of a body 20 mm apart on a diagonal: A at (10, 10) mm, B at (30, 30) mm, rotation 0."""
    _s, _p, _r, _f, child = _setup()
    a, b = child.rows[:2]
    xs, ys, rots = pl.x.copy(), pl.y.copy(), pl.rot.copy()
    xs[a], ys[a], xs[b], ys[b] = 10 * MM, 10 * MM, 30 * MM, 30 * MM
    rots[a] = rots[b] = 0
    pl2 = replace(pl, x=xs, y=ys, rot=rots)
    body = ChildBody("ab", a, (a, b), make_rel(pl2, a, (a, b)), {a: 0, b: 0})
    return pl2, body, a, b


def test_an_l_shaped_region_is_tested_member_by_member() -> None:
    """The union box of two members in the two arms of an L crosses the notch; each member is inside, so the
    body fits. Moved so that one member sits in the notch, it does not."""
    static, pl, _rt, _facts, _child = _setup()
    pl2, body, a, b = _apart(static, pl)
    ell = Polygon(np.array([(5, 5), (15, 5), (15, 25), (35, 25), (35, 35), (5, 35)], dtype=np.int64) * MM)
    req = BodyRequest(body, None, (), regions=(Region(ell, "l"),))
    sides = {r: int(pl2.side[r]) for r in body.rows}
    fits = _region_test(Shapes(static), sides, body, req, [0], outline_box(pl2.outline))
    assert fits((10 * MM, 10 * MM, 0))
    assert not fits((10 * MM, -10 * MM, 0))  # B at (30, 10): in the notch
    box = Region(rect(5 * MM, 5 * MM, 35 * MM, 35 * MM), "box")  # a rectangle: the union box decides
    fits_box = _region_test(
        Shapes(static), sides, body, replace(req, regions=(box,)), [0], outline_box(pl2.outline)
    )
    assert fits_box((10 * MM, 10 * MM, 0)) and not fits_box((10 * MM, 30 * MM, 0))


def test_an_edge_member_counts_with_what_lies_on_the_board() -> None:
    """B straddles the bottom board edge: a region ending at that edge holds it only as an edge member."""
    static, pl, _rt, _facts, _child = _setup()
    pl2, body, a, b = _apart(static, pl)
    ob = outline_box(pl2.outline)
    region = Region(rect(ob[0], ob[1], ob[2], ob[3]), "board")
    sides = {r: int(pl2.side[r]) for r in body.rows}
    frame = (10 * MM, ob[3] - 20 * MM, 0)  # B's origin on the bottom edge
    plain = _region_test(Shapes(static), sides, body, BodyRequest(body, None, (), regions=(region,)), [0], ob)
    edge_req = BodyRequest(body, None, (), regions=(region,), edge_rows=(b,))
    edge = _region_test(Shapes(static), sides, body, edge_req, [0], ob)
    assert edge(frame) and not plain(frame)


def test_a_tight_region_off_the_lattice_is_found_at_its_corners() -> None:
    """A region only a little larger than the body, off any lattice point: the sites flush with its corners
    (and its centre) still find it."""
    static, pl, rt, facts, child = _setup()
    shapes = Shapes(static)
    sides = {r: int(pl.side[r]) for r in child.rows}
    lead = (int(pl.x[child.lead_row]), int(pl.y[child.lead_row]), int(pl.rot[child.lead_row]))
    from copperlint.solver.assemble.body import body_box, rigid_poses

    b = body_box(shapes, sides, rigid_poses((0, 0, lead[2]), child.rel))
    w, h = b[2] - b[0], b[3] - b[1]
    x0, y0 = 17 * MM + 123_457, 21 * MM + 98_765
    region = Region(rect(x0, y0, x0 + w + 150_000, y0 + h + 150_000))
    cands = _run(static, pl, rt, facts, child, region=region)
    assert cands
    for c in cands:
        for r in child.rows:
            x, y, rot = c.poses[r]
            bb = shapes.both(r, x, y, rot, int(pl.side[r]))
            assert bb is not None and x0 <= bb[0] and y0 <= bb[1]


def test_the_settle_fences_members_and_the_other_parts_of_the_fences() -> None:
    """Each member is fenced in its region, and the request's other fences still hold the parts an eviction
    may move (a member is fenced once, in its own region)."""
    static, _pl, _rt, _facts, child = _setup()
    a, b = child.rows[:2]
    fps = static.footprints
    other = next(i for i in range(len(fps)) if i not in child.rows)
    reg = Region(rect(0, 0, 10 * MM, 10 * MM), "own", frozenset({a}))
    far = FenceSpec("far", ((0, 0), (5, 0), (5, 5)), (fps[b].key, fps[other].key, fps[a].key))
    req = BodyRequest(child, None, (), regions=(reg,), fences=(far,))
    out = _settle_fences(static, req, child.rows)
    by = {f.id: f.members for f in out}
    assert by["00:own"] == (fps[a].key,)
    assert set(by["far"]) == {fps[b].key, fps[other].key}
