from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.copper import CopperModel
from copperlint.core.model import Track
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import Move, RuleContext, Violation
from copperlint.rules.builtin.stub import Stub
from copperlint.rules.registry import REGISTRY

RULE = Stub()
ROOT = Path(__file__).resolve().parents[4]
Xf = Callable[[float, float], tuple[float, float]]


def ident(x: float, y: float) -> tuple[float, float]:
    return (x, y)


def t(
    x0: float, y0: float, x1: float, y1: float, net: str = "CLK", layer: str = "F.Cu", f: Xf = ident
) -> Track:
    (a, b), (c, d) = f(x0, y0), f(x1, y1)
    return trk(a, b, c, d, layer=layer, net=net)


def clk(
    extra: list[tuple[float, float, float, float]] | None = None,
    *,
    f: Xf = ident,
    parts: list[tuple[str, float, float]] | None = None,
    name: str = "CLK",
) -> BoardSpec:
    """J1 at the origin, U1 20 mm to the right, one net, a 20 mm trunk; ``parts`` are extra one-pad parts."""

    def part(ref: str, x: float, y: float) -> PartSpec:
        return PartSpec(ref, [PadSpec("1", (0, 0), name, size=(0.3, 0.3))], at=f(x, y))

    spec = BoardSpec(
        parts=[part("J1", 0, 0), part("U1", 20, 0), *(part(r, x, y) for r, x, y in (parts or []))],
        tracks=[t(0, 0, 20, 0, name, f=f)] + [t(*s, name, f=f) for s in (extra or [])],
    )
    return spec


def stubs(vs: list[Violation]) -> list[tuple[str, int]]:
    return sorted((str(v.extra["kind"]), v.measured) for v in vs)


def test_registered_with_routed_needs() -> None:
    assert REGISTRY.get("STUB").needs == frozenset({"tracks"})


@pytest.mark.parametrize(("length", "fires"), [(2.499, False), (2.5, False), (2.501, True)])
def test_dead_end_branch_limit_is_strict(length: float, fires: bool) -> None:
    vs, _ = run(RULE, clk([(10, 0, 10, length)]).build())
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit) == (nm(length), nm(2.5), "mm")
        assert v.extra["kind"] == "dead_end" and v.nets == ("CLK",) and v.at == (nm(10), 0)
        assert v.cost == pytest.approx((nm(length) - nm(2.5)) / nm(2.5))


def test_branch_to_a_pad_is_a_stub_and_a_pad_on_the_trunk_is_not() -> None:
    far, _ = run(RULE, clk([(10, 0, 10, 6)], parts=[("R1", 10, 6)]).build())
    (v,) = far
    assert v.extra["kind"] == "branch" and v.measured == nm(6) and v.pins == ("R1.1",)
    assert v.discriminator.startswith("CLK|branch|R1.1|")
    fly, _ = run(RULE, clk(parts=[("R1", 10, 0)]).build())
    assert fly == []


def test_branch_within_pad_exemption_is_not_a_stub() -> None:
    spec = clk([(10, 0, 10, 0.4)])
    assert run(RULE, spec.build(), params={"max_branch_mm": 0.1})[0] == []
    assert len(run(RULE, spec.build(), params={"max_branch_mm": 0.1, "pad_exempt_mm": 0.1})[0]) == 1


def test_second_route_is_a_loop() -> None:
    spec = clk([(5, 0, 5, 1), (5, 1, 15, 1), (15, 1, 15, 0)])
    vs, _ = run(RULE, spec.build(), params={"report_loops": 1})
    (v,) = vs
    assert (v.extra["kind"], v.measured, v.limit, v.unit, v.cost) == ("loop", 1, 0, "count", 1.0)


def via_board(core: float) -> BoardSpec:
    return BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), "CLK", size=(0.3, 0.3))], at=(0, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "CLK", size=(0.3, 0.3))], at=(20, 0)),
        ],
        tracks=[t(0, 0, 5, 0), t(5, 0, 15, 0, layer="In1.Cu"), t(15, 0, 20, 0)],
        vias=[via(5, 0, "CLK"), via(15, 0, "CLK")],
        copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"),
        core_mm=core,
    )


def test_via_stub_is_the_barrel_below_the_deepest_used_layer() -> None:
    spec = via_board(0.6)
    static, pl, r = spec.build()
    m = CopperModel(static, pl, r)
    expect = m.z[3] - m.z[1]
    assert expect == nm(1.27)
    vs, ctx = run(RULE, (static, pl, r))
    assert [(v.extra["kind"], v.measured, v.limit) for v in vs] == [("via", expect, nm(1.0))] * 2
    assert {v.at for v in vs} == {(nm(5), 0), (nm(15), 0)} and ctx.unknowns == []
    quiet, _ = run(RULE, via_board(0.45).build())
    assert quiet == []  # 2 x (0.45 + 0.035) = 0.97 mm


def test_through_via_between_outer_layers_has_no_stub_and_missing_stackup_is_unknown() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("J1", [PadSpec("1", (0, 0), "CLK", size=(0.3, 0.3))], at=(0, 0)),
            PartSpec("U1", [PadSpec("1", (0, 0), "CLK", size=(0.3, 0.3), layers=("B.Cu",))], at=(20, 0)),
        ],
        tracks=[t(0, 0, 10, 0), t(10, 0, 20, 0, layer="B.Cu")],
        vias=[via(10, 0, "CLK")],
    )
    vs, ctx = run(RULE, spec.build())
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["STUB:stackup_default"]


def test_scope_by_name_intent_class_and_facts() -> None:
    plain = clk([(10, 0, 10, 4)], name="SIG")
    vs, ctx = run(RULE, plain.build())
    assert vs == [] and ctx.not_applicable_reason is not None
    intent = {
        "net_classes": [
            {"id": "C1", "nets": ["SIG"], "kind": "clock", "status": "approved", "provenance": {}},
        ]
    }
    assert len(run(RULE, plain.build(), intent=intent)[0]) == 1
    intent["net_classes"][0]["status"] = "proposed"
    assert run(RULE, plain.build(), intent=intent)[1].not_applicable_reason is not None
    b = plain.build()
    facts = facts_of(b[0], candidates=[("SIG", "SIG_N")])
    assert len(run(RULE, b, facts=facts)[0]) == 1
    plane = facts_of(b[0], kinds={"SIG": "power"})
    assert (
        run(
            RULE,
            b,
            facts=plane,
            intent={**intent, "net_classes": [{**intent["net_classes"][0], "status": "approved"}]},
        )[0]
        == []
    )


def test_unrouted_scope_net_is_unknown() -> None:
    spec = clk()
    spec.tracks = [t(0, 0, 10, 0)]
    vs, ctx = run(RULE, spec.build())
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["STUB:unrouted"]


def test_instance_counts_are_routed_scope_nets() -> None:
    b = clk([(10, 0, 10, 4)]).build()
    vs, ctx = run(RULE, b)
    assert RULE.instance_counts(*b, {}, ctx, vs) == (1, 1)
    b = clk().build()
    vs, ctx = run(RULE, b)
    assert RULE.instance_counts(*b, {}, ctx, vs) == (1, 0)


# --------------------------------------------------------------------------- metamorphic


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.ids, v.discriminator, v.measured, v.limit, v.cost) for v in vs)


def with_branch(f: Xf = ident) -> BoardSpec:
    return clk([(10, 0, 10, 4)], f=f)


def test_translation_rotation_mirror_and_reversal_change_nothing() -> None:
    base = key(run(RULE, with_branch().build())[0])
    assert len(base) == 1

    def shifted(x: float, y: float) -> tuple[float, float]:
        return (x + 1.234567, y - 7.654321)

    def turned(x: float, y: float) -> tuple[float, float]:
        return (-y, x)

    def mirrored(x: float, y: float) -> tuple[float, float]:
        return (20 - x, y)  # driver and far end swap places

    for f in (shifted, turned, mirrored):
        got = key(run(RULE, with_branch(f).build())[0])
        assert [g[2:] for g in got] == [b[2:] for b in base]


def test_split_track_file_order_and_unrelated_copper_change_nothing() -> None:
    base = key(run(RULE, with_branch().build())[0])
    spec = with_branch()
    trunk = spec.tracks[0]
    mid = (trunk.start[0] + trunk.end[0]) // 2
    spec.tracks[0] = Track(trunk.start, (mid, 0), trunk.width, trunk.layer, trunk.net)
    spec.tracks.append(Track((mid, 0), trunk.end, trunk.width, trunk.layer, trunk.net))
    spec.tracks.reverse()
    spec.tracks.append(trk(100, 100, 130, 100, net="OTHER"))
    spec.parts.append(
        PartSpec("R9", [PadSpec("1", (0, 0), "OTHER"), PadSpec("2", (30, 0), "OTHER")], at=(100, 100))
    )
    assert [g[2:] for g in key(run(RULE, spec.build())[0])] == [b[2:] for b in base]


def test_a_longer_dead_end_adds_one_finding_and_leaves_the_rest() -> None:
    before = run(RULE, with_branch().build())[0]
    spec = with_branch()
    spec.tracks.append(t(15, 0, 15, 3))
    after = run(RULE, spec.build())[0]
    assert len(after) == len(before) + 1
    assert set(map(tuple, key(before))) <= set(map(tuple, key(after)))


@given(
    st.lists(
        st.tuples(
            st.integers(0, 1), st.integers(-30, 30), st.integers(-30, 30), st.sampled_from([0, 90_000])
        ),
        min_size=1,
        max_size=5,
    )
)
def test_placement_moves_never_change_the_cost(moves: list[tuple[int, int, int, int]]) -> None:
    b = with_branch().build()
    ctx = RuleContext(RULE.id, 3.0, {}, facts=facts_of(b[0]))
    state = RULE.prepare(*b, {}, ctx)
    for row, x, y, rot in moves:
        mv = Move((row,), (x * 1_000_000,), (y * 1_000_000,), (rot,), (0,))
        d = RULE.delta_cost(state, mv)
        assert (d.hard_count, d.hard_magnitude, d.soft) == (0, 0, 0.0)
        state = RULE.apply(state, mv)


def test_hint_and_fix_read_only_the_violation() -> None:
    for spec in (with_branch(), via_board(0.6), clk([(5, 0, 5, 1), (5, 1, 15, 1), (15, 1, 15, 0)])):
        for v in run(RULE, spec.build())[0]:
            assert "CLK" in RULE.hint(v)
            expected = "change_layer" if v.extra["kind"] == "via" else "reroute_hint"
            assert RULE.fix_actions(v)[0].tool == expected


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    b = (res.static, res.placement, res.routing)
    first, _ = run(RULE, b)
    second, _ = run(RULE, b)
    assert first == second


def test_second_pad_of_a_trunk_end_part_is_not_a_stub() -> None:
    spec = clk([(20, 0, 20, 6)])
    spec.parts[1] = PartSpec(
        "U1",
        [PadSpec("1", (0, 0), "CLK", size=(0.3, 0.3)), PadSpec("2", (0, 6), "CLK", size=(0.3, 0.3))],
        at=(20, 0),
    )
    assert run(RULE, spec.build())[0] == []
