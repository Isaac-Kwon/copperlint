# ruff: noqa: E501
from __future__ import annotations

import math
import random
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.rules import ipc2221 as ipc
from copperlint.rules.base import Move, RuleContext
from copperlint.rules.builtin.hv_space import HvSpace
from copperlint.rules.registry import REGISTRY

RULE = HvSpace()


def _class(eid: str, nets: list[str], volts: float, status: str = "approved") -> dict[str, Any]:
    return {"id": eid, "nets": nets, "voltage_v": volts, "status": status, "provenance": {"by": "human"}}


def _intent(*classes: dict[str, Any]) -> dict[str, Any]:
    return {"net_classes": list(classes)}


def _facts(
    static: BoardStatic, volts: dict[str, float] | None = None, ground: tuple[str, ...] = ()
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for n in static.nets:
        row: dict[str, Any] = {
            "name": n.name,
            "kind": "ground" if n.name in ground else "signal",
            "plane_net": False,
        }
        if volts and n.name in volts:
            row["voltage_v"] = volts[n.name]
            row["kind"] = "power"
        rows.append(row)
    return {"schema": "copperlint/facts@0", "nets": rows, "components": [], "diff_pair_candidates": []}


def _board(
    gap_mm: float, copper: tuple[str, ...] = ("F.Cu", "B.Cu"), tht: bool = False, **kw: Any
) -> BoardSpec:
    """Two one-pad parts, nets HV and LV, 0.4 mm square pads whose facing edges are ``gap_mm`` apart."""
    from copperlint.core.model import PadKind

    kind = PadKind.THT if tht else PadKind.SMD
    size = (0.4, 0.4)
    return BoardSpec(
        parts=[
            PartSpec(
                "A1",
                [PadSpec("1", (0, 0), "HV", size=size, kind=kind, drill=0.2 if tht else None)],
                at=(10, 10),
            ),
            PartSpec(
                "B1",
                [PadSpec("1", (0, 0), "LV", size=size, kind=kind, drill=0.2 if tht else None)],
                at=(10.4 + gap_mm, 10),
            ),
        ],
        copper=copper,
        **kw,
    )


def _run(
    board: BoardSpec,
    volts: tuple[float, float] = (50.0, 0.0),
    *,
    params: dict[str, Any] | None = None,
    fab: dict[str, Any] | None = None,
) -> tuple[list[Any], RuleContext]:
    b = board.build()
    static, placement, routing = b
    ctx = RuleContext(RULE.id, 3.0, fab or {}, facts=_facts(static), params=params or {})
    intent = _intent(_class("HV", ["HV"], volts[0]), _class("LV", ["LV"], volts[1]))
    ctx.facts = _facts(static)
    vs = RULE.violations(static, placement, routing, intent, ctx)
    return vs, ctx


# --------------------------------------------------------------------------- the table


def test_registered_both_stages() -> None:
    assert REGISTRY.get("HV-SPACE").needs == frozenset()


@pytest.mark.parametrize(
    ("dv", "band"),
    [(0, 0), (15, 0), (15.5, 1), (16, 1), (30, 1), (30.5, 2), (500, 8), (500.5, 9)],
)
def test_band_edges_are_inclusive_upper_bounds(dv: float, band: int) -> None:
    assert ipc.band_of(ipc.B2, dv) == band


@pytest.mark.parametrize(
    ("table", "dv", "mm"),
    [
        (ipc.B2, 15, "0.1"),
        (ipc.B2, 15.5, "0.1"),
        (ipc.B2, 16, "0.1"),
        (ipc.B2, 30.5, "0.6"),
        (ipc.B2, 150, "0.6"),
        (ipc.B2, 150.5, "1.25"),
        (ipc.B2, 500, "2.5"),
        (ipc.B1, 15, "0.05"),
        (ipc.B1, 31, "0.1"),
        (ipc.B1, 101, "0.2"),
        (ipc.B1, 301, "0.25"),
        (ipc.A5, 100, "0.13"),
        (ipc.A5, 101, "0.4"),
        (ipc.A5, 500, "0.8"),
        (ipc.B4, 15, "0.05"),
        (ipc.B4, 30, "0.05"),
        (ipc.B4, 31, "0.13"),
        (ipc.B4, 300, "0.4"),
    ],
)
def test_table_values(table: ipc.SpacingTable, dv: float, mm: str) -> None:
    assert ipc.spacing_nm(table, dv) == nm(mm)


def test_above_500_adds_per_volt() -> None:
    assert ipc.spacing_nm(ipc.B2, 600) == nm("2.5") + 100 * nm("0.005")
    assert ipc.spacing_nm(ipc.B1, 600) == nm("0.25") + 100 * nm("0.0025")
    assert ipc.spacing_nm(ipc.A5, 600) == nm("0.8") + 100 * nm("0.00305")


def test_table_choice() -> None:
    assert ipc.table_for(False, "conformal") is ipc.B1
    assert ipc.table_for(True, "none") is ipc.B2
    assert ipc.table_for(True, "conformal") is ipc.A5
    assert ipc.table_for(True, "polymer") is ipc.B4


# --------------------------------------------------------------------------- the rule


@pytest.mark.parametrize(("gap", "fires"), [(0.599, True), (0.6, False), (0.601, False)])
def test_external_limit_to_the_micrometre(gap: float, fires: bool) -> None:
    vs, _ = _run(_board(gap))
    # 2 copper layers: the pads are on F.Cu only
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit) == (nm(gap), nm("0.6"), "mm")
        assert v.nets == ("HV", "LV")
        assert v.extra["table"] == "B2" and v.extra["layer"] == "F.Cu" and v.extra["delta_v"] == 50.0
        assert v.cost == pytest.approx((nm("0.6") - nm(gap)) / nm("0.6"))
        assert v.refs == ("A1", "B1")


def test_band_edge_15v_vs_15_5v_vs_16v() -> None:
    # B2 needs 0.1 mm up to 30 V; 30.5 V needs 0.6 mm
    assert _run(_board(0.2), (15.0, 0.0))[0] == []
    assert _run(_board(0.2), (15.5, 0.0))[0] == []
    assert _run(_board(0.2), (16.0, 0.0))[0] == []
    assert _run(_board(0.2), (30.0, 0.0))[0] == []
    assert len(_run(_board(0.2), (30.5, 0.0))[0]) == 1
    # an exact 15 V and 15.5 V both land in a band with 0.1 mm on the outer layers
    assert _run(_board(0.099), (15.0, 0.0))[0] != []
    assert _run(_board(0.099), (15.5, 0.0))[0] != []


def test_internal_layers_use_b1_and_external_b2() -> None:
    board = _board(0.3, copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), tht=True)
    vs, _ = _run(board)
    # through-hole pads are on every layer: 0.3 mm is below B2 (0.6) outside and above B1 (0.1) inside
    assert sorted(v.extra["layer"] for v in vs) == ["B.Cu", "F.Cu"]
    assert {v.extra["table"] for v in vs} == {"B2"}
    tight = _run(_board(0.05, copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), tht=True))[0]
    assert sorted((v.extra["layer"], v.extra["table"], v.limit) for v in tight) == [
        ("B.Cu", "B2", nm("0.6")),
        ("F.Cu", "B2", nm("0.6")),
        ("In1.Cu", "B1", nm("0.1")),
        ("In2.Cu", "B1", nm("0.1")),
    ]


def test_coating_param_switches_the_external_table() -> None:
    board = _board(0.3)
    assert len(_run(board)[0]) == 1
    assert _run(board, params={"coating": "conformal"})[0] == []
    assert _run(_board(0.1), params={"coating": "conformal"})[0][0].extra["table"] == "A5"
    (v,) = _run(_board(0.1), params={"coating": "polymer"})[0]
    assert (v.extra["table"], v.limit) == ("B4", nm("0.13"))


def test_unknown_voltage_is_not_judged_and_counted_when_a_high_net_exists() -> None:
    board = _board(0.1)
    static, placement, routing = board.build()
    ctx = RuleContext(RULE.id, 3.0, {}, facts=_facts(static))
    only_hv = _intent(_class("HV", ["HV"], 50.0))
    assert RULE.violations(static, placement, routing, only_hv, ctx) == []
    assert ctx.not_applicable_reason is not None
    assert [(u.kind, u.ids) for u in ctx.unknowns] == [("hv_space_voltage", ("LV",))]
    # no net above the first band: nothing worth counting
    ctx = RuleContext(RULE.id, 3.0, {}, facts=_facts(static))
    low = _intent(_class("HV", ["HV"], 12.0))
    RULE.violations(static, placement, routing, low, ctx)
    assert ctx.unknowns == []


def test_unapproved_class_voltage_is_ignored() -> None:
    board = _board(0.1)
    static, placement, routing = board.build()
    ctx = RuleContext(RULE.id, 3.0, {}, facts=_facts(static, {"LV": 0.0}))
    intent = _intent(_class("HV", ["HV"], 50.0, status="proposed"))
    assert RULE.violations(static, placement, routing, intent, ctx) == []


def test_facts_voltage_and_ground_and_class_precedence() -> None:
    board = _board(0.1)
    static, placement, routing = board.build()
    facts = _facts(static, {"HV": 50.0}, ground=("LV",))
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts)
    (v,) = RULE.violations(static, placement, routing, {}, ctx)
    assert v.extra["delta_v"] == 50.0
    # an approved class voltage replaces the facts voltage
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts)
    assert RULE.violations(static, placement, routing, _intent(_class("HV", ["HV"], 5.0)), ctx) == []


def test_pair_at_or_below_fab_minimum_is_not_a_finding() -> None:
    fab = {"values": {"min_clearance": {"hard_min": 0.6, "unit": "mm"}}}
    assert _run(_board(0.1), fab=fab)[0] == []
    fab = {"values": {"min_clearance": {"hard_min": 0.59, "unit": "mm"}}}
    assert len(_run(_board(0.1), fab=fab)[0]) == 1


def test_two_pads_of_one_footprint_are_not_compared() -> None:
    board = BoardSpec(
        parts=[
            PartSpec(
                "A1",
                [PadSpec("1", (0, 0), "HV", size=(0.4, 0.4)), PadSpec("2", (0.6, 0), "LV", size=(0.4, 0.4))],
                at=(10, 10),
            )
        ]
    )
    assert _run(board)[0] == []


def test_routed_copper_is_measured_too() -> None:
    board = _board(5.0)
    assert _run(board)[0] == []  # pads only: 5 mm apart
    board.tracks.append(trk(9, 10.5, 11, 10.5, w=0.2, net="LV"))
    # the LV track's edge is 0.2 mm above the HV pad's top edge
    (v,) = _run(board)[0]
    assert (v.measured, v.limit) == (nm("0.2"), nm("0.6"))


def test_determinism() -> None:
    board = _board(0.3, copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), tht=True)
    first = _run(board)[0]
    second = _run(board)[0]
    assert first == second and [v.discriminator for v in first] == [v.discriminator for v in second]


# --------------------------------------------------------------------------- placement deltas


def _score(static: BoardStatic, placement: Placement, routing: Routing, intent: dict[str, Any]) -> float:
    ctx = RuleContext(RULE.id, 3.0, {}, facts=_facts(static))
    vs = RULE.violations(static, placement, routing, intent, ctx)
    return 3.0 * math.fsum(v.cost or 0.0 for v in vs)


def test_delta_cost_equals_full_recompute_difference() -> None:
    board = BoardSpec(
        parts=[
            PartSpec("A1", [PadSpec("1", (0, 0), "HV", size=(0.4, 0.4))], at=(10, 10)),
            PartSpec("B1", [PadSpec("1", (0, 0), "LV", size=(0.4, 0.4))], at=(11.5, 10)),
            PartSpec("C1", [PadSpec("1", (0, 0), "MV", size=(0.4, 0.4))], at=(10, 12.0)),
        ]
    )
    static, placement, routing = board.build()
    intent = _intent(_class("HV", ["HV"], 50.0), _class("LV", ["LV"], 0.0), _class("MV", ["MV"], 20.0))
    ctx = RuleContext(RULE.id, 3.0, {}, facts=_facts(static))
    state = RULE.prepare(static, placement, routing, intent, ctx)
    base = _score(static, placement, routing, intent)
    row_b = next(i for i, f in enumerate(static.footprints) if f.ref == "B1")
    row_c = next(i for i, f in enumerate(static.footprints) if f.ref == "C1")
    for dx, dy in [(-0.8, 0.0), (0.3, 0.0), (0.0, 1.0), (-1.2, 1.9)]:
        for rows in ((row_b,), (row_b, row_c)):
            x = tuple(int(placement.x[r]) + nm(dx) for r in rows)
            y = tuple(int(placement.y[r]) + nm(dy) for r in rows)
            move = Move(
                rows,
                x,
                y,
                tuple(int(placement.rot[r]) for r in rows),
                tuple(int(placement.side[r]) for r in rows),
            )
            px, py = placement.x.copy(), placement.y.copy()
            for k, r in enumerate(rows):
                px[r], py[r] = x[k], y[k]
            moved = Placement(px, py, placement.rot, placement.side, placement.locked, placement.outline)
            want = _score(static, moved, routing, intent) - base
            got = RULE.delta_cost(state, move)
            assert got.hard_count == 0 and got.soft == pytest.approx(want, abs=1e-9)
    # apply keeps the state in step with a full evaluation
    px = placement.x.copy()
    px[row_b] = nm(10.9)
    first = Placement(px, placement.y, placement.rot, placement.side, placement.locked, placement.outline)
    nxt = RULE.apply(state, Move((row_b,), (nm(10.9),), (nm(10),), (0,), (0,)))
    px2 = px.copy()
    px2[row_b] = nm(12)
    second = Placement(px2, placement.y, placement.rot, placement.side, placement.locked, placement.outline)
    got = RULE.delta_cost(nxt, Move((row_b,), (nm(12),), (nm(10),), (0,), (0,)))
    want = _score(static, second, routing, intent) - _score(static, first, routing, intent)
    assert got.soft == pytest.approx(want, abs=1e-9)


def test_delta_is_zero_on_a_routed_board() -> None:
    board = _board(0.3)
    board.tracks.append(trk(0, 0, 1, 0, net="LV"))
    static, placement, routing = board.build()
    intent = _intent(_class("HV", ["HV"], 50.0), _class("LV", ["LV"], 0.0))
    state = RULE.prepare(
        static, placement, routing, intent, RuleContext(RULE.id, 3.0, {}, facts=_facts(static))
    )
    move = Move((0,), (nm(20),), (nm(10),), (0,), (0,))
    assert RULE.delta_cost(state, move).soft == 0.0


@given(seed=st.integers(0, 2**31 - 1))
def test_random_moves_with_side_flips_match_a_full_recompute(seed: int) -> None:
    """A1 has pads on both nets of the HV/LV pair; SMD pads change layer with the side."""

    def pad(num: str, x: float, net: str) -> PadSpec:
        return PadSpec(num, (x, 0), net, size=(0.4, 0.4))

    board = BoardSpec(
        parts=[
            PartSpec("A1", [pad("1", 0, "HV"), pad("2", 0.7, "LV")], at=(10, 10)),
            PartSpec("B1", [pad("1", 0, "LV")], at=(11.5, 10)),
            PartSpec("C1", [pad("1", 0, "HV")], at=(10, 10.7)),
            PartSpec("D1", [pad("1", 0, "MV")], at=(11, 10.7)),
        ]
    )
    static, placement, routing = board.build()
    intent = _intent(_class("HV", ["HV"], 50.0), _class("LV", ["LV"], 0.0), _class("MV", ["MV"], 20.0))
    ctx = RuleContext(RULE.id, 3.0, {}, facts=_facts(static))
    state = RULE.prepare(static, placement, routing, intent, ctx)
    score = _score(static, placement, routing, intent)
    rng = random.Random(seed)
    two_net = next(i for i, f in enumerate(static.footprints) if f.ref == "A1")
    for step in range(12):
        rows = tuple(sorted(rng.sample(range(placement.n), rng.choice((1, 1, 2)))))
        if step == 0:
            rows = (two_net,)
        x = tuple(nm(10) + rng.randint(-1_500_000, 1_500_000) for _ in rows)
        y = tuple(nm(10) + rng.randint(-1_500_000, 1_500_000) for _ in rows)
        rot = tuple(rng.choice((0, 90_000, 180_000, 270_000)) for _ in rows)
        side = tuple(rng.randrange(2) for _ in rows)
        if step == 0:
            side = (1 - int(placement.side[two_net]),)
        move = Move(rows, x, y, rot, side)
        px, py = placement.x.copy(), placement.y.copy()
        pr, ps = placement.rot.copy(), placement.side.copy()
        for k, r in enumerate(rows):
            px[r], py[r], pr[r], ps[r] = x[k], y[k], rot[k], side[k]
        placement = Placement(px, py, pr, ps, placement.locked, placement.outline)
        after = _score(static, placement, routing, intent)
        assert RULE.delta_cost(state, move).soft == pytest.approx(after - score, abs=1e-9)
        state, score = RULE.apply(state, move), after
