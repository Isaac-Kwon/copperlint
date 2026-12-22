"""``_fanout_nets``: on a plane made of the user's own zone, a fanout via stays inside its own net's zone."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np

from copperlint.core.model import Polygon, Zone
from copperlint.solver.route import _fanout_nets
from copperlint.solver.route.plan import PlanNet
from copperlint.solver.route.planes import PlaneRow


def _zone(net: str, x0: int, x1: int, name: str = "") -> Zone:
    pts = np.array([(x0, 0), (x1, 0), (x1, 10_000_000), (x0, 10_000_000)], dtype=np.int64)
    return Zone(("In1.Cu",), Polygon(pts), net=net, name=name)


def _call(user: list[Zone]) -> list[Any]:
    row = PlaneRow("In1.Cu", "GND", "ground", source="board_zone")
    net = PlanNet("GND", "pour", 200_000, 200_000, 600_000, 300_000, 0, 0, pour_layers=("In1.Cu",))
    plan: Any = SimpleNamespace(nets=(net,), planes=SimpleNamespace(row_for_net=lambda n: row))
    model: Any = SimpleNamespace(layer_index={"In1.Cu": 1})
    return _fanout_nets(model, plan, [], [], user)


def test_a_board_zone_plane_keeps_the_via_in_its_own_zone() -> None:
    (net,) = _call([_zone("GND", 0, 20_000_000), _zone("VCC", 30_000_000, 40_000_000)])
    assert net.region is not None
    assert len(net.exclude) == 1  # the other net's zone is still kept out
    # Ring.contains: 1 inside, -1 outside; the region is the net's own zone, not the other net's
    assert net.region.contains((10_000_000, 5_000_000)) > 0
    assert net.region.contains((35_000_000, 5_000_000)) < 0


def test_two_own_zones_on_the_layer_give_no_region() -> None:
    (net,) = _call([_zone("GND", 0, 10_000_000), _zone("GND", 20_000_000, 30_000_000)])
    assert net.region is None
