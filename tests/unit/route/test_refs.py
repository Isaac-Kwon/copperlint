"""The reference-plane prices of a detour: which nets each term judges, the gap cells, the layer prices, the
judged layer pairs and their via field, and the ``REFS`` section."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest
from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect
from soft_board_builder import simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.copper import CopperModel
from copperlint.core.model import PadKind, Routing, Zone
from copperlint.intent.zone_params import ZoneParams, read_zone_params
from copperlint.rules.engine import active_rules
from copperlint.rules.registry import REGISTRY, RuleSet
from copperlint.solver.route.grid import Grid
from copperlint.solver.route.plan import RouteOptions
from copperlint.solver.route.refs import (
    REF_GAP,
    REF_LAYER,
    REF_VIA,
    REFS_TAG,
    _id_runs,
    _islands,
    _isqrt,
    _solid,
    build_refs,
)

MM = 1_000_000
GRID = Grid(0, 0, 500_000, 81, 61)
"""0..40 mm by 0..30 mm at 0.5 mm."""
LAYERS = (0, 1, 2, 3)
TRACK = (0, 3)
"""F.Cu and B.Cu take tracks; the inner layers are planes."""
CLOCK = {"id": "nc1", "status": "approved", "kind": "high_speed", "impedance_ohm": 50, "nets": ["SPI_SCLK"]}


def _parts(head: tuple[int, ...], nl: int = 4) -> dict[str, Any]:
    """The words of a ``REFS`` payload head by name."""
    at = 6
    runs = head[at + 1 : at + 1 + 2 * head[at]]
    at += 1 + 2 * head[at]
    isles = head[at + 1 : at + 1 + 3 * head[at]]
    at += 1 + 3 * head[at]
    return {
        "escape": head[5],
        "runs": runs,
        "islands": isles,
        "entry": head[at : at + nl],
        "vpair": head[at + nl : at + 2 * nl],
    }


def _board(zones: list[Zone], returns: bool = True) -> tuple[Any, Any, Any]:
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "SPI_SCLK"), PadSpec("2", (1, 0), "LED")], (5.0, 15.0)),
        PartSpec("U2", [PadSpec("1", (0, 0), "SPI_SCLK"), PadSpec("2", (1, 0), "LED")], (35.0, 15.0)),
    ]
    if returns:
        parts.append(
            PartSpec(
                "J1", [PadSpec("1", (0, 0), "GND", kind=PadKind.THT, size=(1.7, 1.7), drill=1.0)], (5.0, 5.0)
            )
        )
    spec = BoardSpec(
        parts=parts,
        zones=zones,
        copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"),
        core_mm=0.2,
        plane_nets=("GND", "+3V3", "AGND"),
        outline=rect(0, 0, 40, 30),
    )
    return spec.build()


def _zone(layer: str, net: str, x0: float, x1: float, prio: int = 0) -> Zone:
    return Zone((layer,), rect(x0, 0, x1, 30), net=net, priority=prio)


def _build(zones: list[Zone], intent: dict[str, Any] | None = None, **kw: Any):  # noqa: ANN201
    static, pl, routing = _board(zones, kw.pop("returns", True))
    extra = kw.pop("extra", ())
    it = intent if intent is not None else {"net_classes": [CLOCK]}
    model = CopperModel(static, pl, routing)
    nets = sorted(n.name for n in static.nets)
    plan = build_refs(
        static,
        pl,
        routing,
        it,
        model=model,
        grid=GRID,
        layers=LAYERS,
        track=TRACK,
        nets=nets,
        facts=simple_facts(static),
        via_cost=8000,
        returns=extra,
        **kw,
    )
    return nets, plan


def test_a_plane_on_both_sides_judges_the_layer_change_and_nothing_else() -> None:
    nets, plan = _build([_zone("In1.Cu", "GND", 0, 40), _zone("In2.Cu", "+3V3", 0, 40)])
    assert plan is not None
    bits = dict(zip(nets, plan.masks, strict=True))
    assert bits["SPI_SCLK"] == REF_VIA  # whole planes: no gap; both layers referenced: no layer price
    assert bits["LED"] == 0 and bits["GND"] == 0  # slow, and a plane net
    assert plan.via_pairs == (("F.Cu", "B.Cu"),) and plan.flat_layers == () and plan.gap_cells == 0
    # the pair, and each of its layers with the inner layers that take no track (no unpriced hop)
    words = _parts(plan.head)
    assert words["runs"] == () and words["vpair"] == (0b1110, 0b1001, 0b1001, 0b0111)
    assert words["escape"] == 500_000  # RET-PATH's escape_mm, no via radius given
    # the field is 0 within 5.08 mm of the ground THT pad and weighted distance / radius further out
    head = plan.head
    n = GRID.n
    field = np.array(head[-n:])
    near = (5 * MM) // GRID.p * GRID.nx + (5 * MM) // GRID.p
    far = (25 * MM) // GRID.p * GRID.nx + (35 * MM) // GRID.p
    assert field[near] == 0 and field[far] > 65536


def test_without_a_return_via_the_field_is_twice_the_weight() -> None:
    _, plan = _build([_zone("In1.Cu", "GND", 0, 40), _zone("In2.Cu", "+3V3", 0, 40)], returns=False)
    assert plan is not None
    assert set(plan.head[-GRID.n :]) == {2 * 65536}


def test_extra_returns_count_when_they_span_the_reference_layers() -> None:
    zones = [_zone("In1.Cu", "GND", 0, 40), _zone("In2.Cu", "+3V3", 0, 40)]
    _, plain = _build(zones, returns=False)
    _, spanning = _build(zones, returns=False, extra=(("GND", (20 * MM, 15 * MM), (0, 1, 2, 3)),))
    _, blind = _build(zones, returns=False, extra=(("GND", (20 * MM, 15 * MM), (0, 1)),))
    assert plain is not None and spanning is not None and blind is not None
    at = (15 * MM) // GRID.p * GRID.nx + (20 * MM) // GRID.p
    assert spanning.head[-GRID.n + at] == 0
    assert blind.head[-GRID.n :] == plain.head[-GRID.n :]


def test_a_split_plane_prices_the_border_and_a_missing_plane_the_layer() -> None:
    # In1 split into GND and AGND at x = 20 mm, In2 bare: F is referenced, B has no reference
    zones = [_zone("In1.Cu", "GND", 0, 20), _zone("In1.Cu", "AGND", 20, 40)]
    nets, plan = _build(zones)
    assert plan is not None
    bits = dict(zip(nets, plan.masks, strict=True))
    assert bits["SPI_SCLK"] == REF_GAP | REF_LAYER  # B shares no reference with F, but has none: no via pair
    assert plan.flat_layers == ("B.Cu",) and plan.via_pairs == ()
    assert plan.gap_cells > 0
    words = _parts(plan.head)
    runs = words["runs"]
    cells = {s + k for s, length in zip(runs[0::2], runs[1::2], strict=True) for k in range(length)}
    assert all(c < GRID.n for c in cells)  # gap cells on F only (B has no reference to have a gap in)
    columns = {c % GRID.nx for c in cells}
    assert columns <= {39, 40, 41}  # the border band at 20 mm, both sides
    assert words["entry"] == (0, 0, 0, 8000)
    # the two plane nets are two islands on F, the border band between them is in neither
    isles = words["islands"]
    ids = set(isles[2::3])
    assert ids == {1, 2}
    owned = {s + k for s, length in zip(isles[0::3], isles[1::3], strict=True) for k in range(length)}
    assert not owned & cells and all(c < GRID.n for c in owned)


def test_a_higher_priority_zone_wins_and_a_hatched_one_is_no_reference() -> None:
    overlap = [_zone("In1.Cu", "GND", 0, 40), _zone("In1.Cu", "AGND", 10, 20, prio=1)]
    _, plan = _build(overlap)
    assert plan is not None and plan.gap_cells > 0  # two borders inside the GND plane
    hatched = Zone(("In1.Cu",), rect(0, 0, 40, 30), net="GND", hatched=True)
    _, none = _build([hatched])
    assert none is None or none.gap_cells == 0  # no plane at all: no layer qualifies, so neither is priced


def test_slow_nets_and_unclassified_boards_get_no_bits() -> None:
    zones = [_zone("In1.Cu", "GND", 0, 20), _zone("In1.Cu", "AGND", 20, 40)]
    nets, plan = _build(zones, intent={})
    # SPI_SCLK is still a fast name (RET-VIA's scope and a fast rank) but RET-PATH and STACK-REF need a class
    assert plan is None or dict(zip(nets, plan.masks, strict=True))["SPI_SCLK"] & (REF_GAP | REF_LAYER) == 0


def test_a_rule_that_is_off_builds_no_term() -> None:
    zones = [_zone("In1.Cu", "GND", 0, 40), _zone("In2.Cu", "+3V3", 0, 40)]
    rs = RuleSet.from_registry(REGISTRY, (), "0.0.1")
    it = {"net_classes": [CLOCK], "priorities": {"rules": {"RET-VIA": "off"}}}
    active = {a.rule.id: a for a in active_rules(rs, it, Routing())}
    _, plan = _build(zones, intent=it, active=active)
    assert plan is None


def test_a_rule_switched_off_for_a_net_prices_nothing_of_it_for_that_net() -> None:
    """A routing entry's ``terms``: the net loses that rule's bit and keeps the others; a net the switch does
    not name keeps its bits; a note counts the nets."""
    zones = [_zone("In1.Cu", "GND", 0, 20), _zone("In1.Cu", "AGND", 20, 40)]
    nets, base = _build(zones)
    assert base is not None
    was = dict(zip(nets, base.masks, strict=True))
    assert was["SPI_SCLK"] == REF_GAP | REF_LAYER
    _, plan = _build(zones, terms_off={"RET-PATH": {"SPI_SCLK", "LED"}, "PART-AD": {"SPI_SCLK"}})
    assert plan is not None
    now = dict(zip(nets, plan.masks, strict=True))
    assert now["SPI_SCLK"] == was["SPI_SCLK"] & ~REF_GAP
    assert all(now[n] == was[n] for n in nets if n != "SPI_SCLK")
    assert [t for t in plan.notes if "terms" in t] == [
        "RET-PATH: no reference price for 1 net(s) (switched off by a routing entry's terms)"
    ]
    every = {rid: {"SPI_SCLK"} for rid in ("RET-PATH", "RET-VIA", "STACK-REF")}
    _, none = _build(zones, terms_off=every)
    assert none is None or dict(zip(nets, none.masks, strict=True))["SPI_SCLK"] == 0
    whole = [_zone("In1.Cu", "GND", 0, 40), _zone("In2.Cu", "+3V3", 0, 40)]
    nets, base = _build(whole)
    assert base is not None and dict(zip(nets, base.masks, strict=True))["SPI_SCLK"] == REF_VIA
    _, plan = _build(whole, terms_off={"RET-VIA": {"SPI_SCLK"}})
    assert plan is None or dict(zip(nets, plan.masks, strict=True))["SPI_SCLK"] == 0


def test_the_section_follows_the_call_and_is_empty_without_bits() -> None:
    nets, plan = _build([_zone("In1.Cu", "GND", 0, 40), _zone("In2.Cu", "+3V3", 0, 40)])
    assert plan is not None
    at = nets.index("SPI_SCLK")
    sec = plan.section([at])
    assert sec[0] == REFS_TAG and sec[1] == len(sec) - 2 and sec[-1] == REF_VIA
    assert plan.section([nets.index("LED")]) == []
    assert plan.summary(nets)["nets"] == {"gap": [], "layer": [], "via": ["SPI_SCLK"]}


def test_islands_are_eight_connected_components() -> None:
    solid = np.zeros((4, 6), dtype=np.bool_)
    solid[0, 0:2] = True
    solid[1, 2] = True  # touches the first run diagonally
    solid[3, 4:6] = True
    labels = _islands(solid)
    assert labels[0, 0] == labels[1, 2] == 1 and labels[3, 5] == 2 and labels[2].max() == 0
    assert _id_runs(np.array([0, 1, 1, 0, 2, 2, 2], dtype=np.int64)) == [(1, 2, 1), (4, 3, 2)]


def test_solid_cells_drop_the_border_between_two_nets() -> None:
    cover = np.zeros((3, 6), dtype=np.int32)
    cover[:, :3] = 1
    cover[:, 3:] = 2
    solid = _solid(cover)
    assert solid[:, [0, 1, 4, 5]].all() and not solid[:, [2, 3]].any()
    assert _solid(np.ones((2, 2), dtype=np.int32)).all()


def test_isqrt_is_exact() -> None:
    vals = np.array(
        [0, 1, 2, 3, 4, 15, 16, 17, (10**9) ** 2, (10**9) ** 2 - 1, (1 << 62) - 1], dtype=np.int64
    )
    got = _isqrt(vals).tolist()
    assert got == [math.isqrt(int(v)) for v in vals]


def test_detour_reference_param_and_option() -> None:
    assert ZoneParams().detour_reference == "on"
    assert read_zone_params({"detour_reference": "off"})[0].detour_reference == "off"
    zp, errors = read_zone_params({"detour_reference": True})
    assert zp == ZoneParams() and len(errors) == 1
    assert RouteOptions(detour_reference="off").detour_reference == "off"
    with pytest.raises(ValueError, match="detour reference"):
        RouteOptions(detour_reference="yes")
