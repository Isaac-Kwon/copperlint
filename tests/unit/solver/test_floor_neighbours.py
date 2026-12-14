"""Where a floor step looks for a body: beside the parts on the board it is tied to, else nearest them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from assemble_helpers import FAB, RULESET, ic_cluster
from hard_boards import MM

from copperlint import assembling
from copperlint.solver.assemble.body import (
    BodyRequest,
    ChildBody,
    _centroid,
    _sites,
    body_box,
    make_rel,
    rigid_poses,
)
from copperlint.solver.place import PlaceConfig
from copperlint.solver.place.geom import Shapes
from copperlint.solver.place.objective import Objective


def _fp(key: str, *nets: str) -> Any:
    return SimpleNamespace(key=key, pads=[SimpleNamespace(net=n) for n in nets])


def _near(monkeypatch: pytest.MonkeyPatch, pinned: set[int]) -> tuple[int, ...]:
    fps = [
        _fp("body", "SIG", "LOCAL", "GND", "WIDE", "PLANE"),
        _fp("rail", "LOCAL"),
        _fp("signal", "SIG"),
        _fp("ground", "GND"),
        _fp("wide", "WIDE"),
        _fp("plane", "PLANE"),
        _fp("own", "OTHER"),
        _fp("unplaced", "SIG"),
    ]
    fps += [_fp(f"load{i}", "WIDE") for i in range(assembling.LOCAL_RAIL_MAX - 1)]
    nets = [
        {"name": "SIG", "kind": "signal", "plane_net": False},
        {"name": "LOCAL", "kind": "power", "plane_net": False},
        {"name": "GND", "kind": "ground", "plane_net": False},
        {"name": "WIDE", "kind": "power", "plane_net": False},
        {"name": "PLANE", "kind": "power", "plane_net": True},
    ]
    root = SimpleNamespace(rows=(0, 6), children=(), status="staged")
    done = SimpleNamespace(rows=(1, 2, 3, 4, 5), children=(), status="placed")
    later = SimpleNamespace(rows=(7,), children=(), status="todo")
    plan = SimpleNamespace(clusters=[root, done, later], cluster=lambda _: None)
    snap = SimpleNamespace(static=SimpleNamespace(footprints=fps), facts={"nets": nets})
    monkeypatch.setattr(assembling, "_pinned_rows", lambda _: pinned)
    ctx: Any = SimpleNamespace(snap=snap, plan=plan)
    return assembling.Assembler._near_rows(None, ctx, root, (0,))  # type: ignore[arg-type]


def test_signal_ties_come_before_local_rail_ties(monkeypatch: pytest.MonkeyPatch) -> None:
    # ground, a plane and a rail on more parts than the limit tie nothing; a part not placed yet is no site
    assert _near(monkeypatch, set()) == (2, 1)


def test_pinned_parts_of_the_own_cluster_are_always_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _near(monkeypatch, {6}) == (6, 2, 1)
    assert _near(monkeypatch, {7}) == (2, 7, 1)  # a pinned part elsewhere counts by what it shares


def test_without_a_tie_the_lattice_starts_beside_the_parts_on_the_board() -> None:
    (static, pl, rt, facts), rows, ic = ic_cluster(n_caps=3)
    members = tuple(r for r in rows if r != ic)[:2]
    body = ChildBody("b", members[0], members, make_rel(pl, members[0], members), {r: 0 for r in members})
    x = pl.x.copy()
    x[[r for r in range(pl.n) if r not in members]] = 40 * MM
    y = np.full_like(pl.y, 30 * MM)
    pl = type(pl)(x, y, pl.rot, pl.side, pl.locked, pl.outline)
    obj = Objective.create(static, pl, rt, {}, FAB, RULESET, facts, PlaceConfig())
    shapes = Shapes(static)
    req = BodyRequest(body, None, (), sites_max=80)
    centre = _centroid(static, pl, facts, set(members))
    assert abs(centre[0] - 40 * MM) < 2 * MM
    far: list[int] = []
    for (fx, fy, rot), _near_key in _sites(obj, shapes, FAB, req, static, pl, facts):
        sides = {r: int(pl.side[r]) for r in members}
        rel = {r: body.rel[r] for r in members}
        b = body_box(shapes, sides, rigid_poses((fx, fy, rot), rel))
        far.append(((b[0] + b[2]) // 2 - centre[0]) ** 2 + ((b[1] + b[3]) // 2 - centre[1]) ** 2)
    assert far and far == sorted(far)
