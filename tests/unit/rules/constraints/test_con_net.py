"""CON-NET-LEN (placement estimate and routed copper) and CON-NET-VIAS."""

from __future__ import annotations

import pytest
from con_support import MM, Part, build, con, intent_of, run, run_con
from routed_board_builder import BoardSpec, PadSpec, PartSpec, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import Move, RuleContext
from copperlint.rules.builtin.con_net_len import ConNetLen, mst_length
from copperlint.rules.builtin.con_net_vias import ConNetVias

LEN, VIAS = ConNetLen(), ConNetVias()


def tee() -> tuple:
    """Three parts on net N: A (0,0), B (10,0), C (10,10); pad centres at the origins."""
    static, pl, _ = build(
        [
            Part("A", [("1", 0, 0, "N"), ("2", 0, 500_000, "M")], at=(0, 0)),
            Part("B", [("1", 0, 0, "N")], at=(10 * MM, 0)),
            Part("C", [("1", 0, 0, "N")], at=(10 * MM, 10 * MM)),
        ]
    )
    return static, pl


def test_mst_length_manhattan() -> None:
    assert mst_length([]) == 0 and mst_length([(0, 0)]) == 0
    assert mst_length([(0, 0), (10, 0), (10, 10)]) == 20
    assert (
        mst_length([(0, 0), (4, 3), (-4, 3), (0, 10)]) == 7 + 7 + 10
    )  # both (4, 3) and (-4, 3) hang off the origin, (0, 10) joins it directly


def test_placement_estimate_of_a_net_is_the_rectilinear_spanning_tree() -> None:
    static, pl = tee()
    limit_mm = 19.999999  # one nm under: fires with an excess of 1 nm
    (v,) = run_con(LEN, static, pl, con("CON-NET-LEN", net="N", max_length_mm=limit_mm))
    assert (v.measured, v.limit, v.unit, v.nets) == (20 * MM, 20 * MM - 1, "mm", ("N",))
    assert v.extra["stage"] == "placement" and v.refs == ("A", "B", "C")
    assert v.limit_ref is not None and v.limit_ref.param == "max_length_mm"
    assert run_con(LEN, static, pl, con("CON-NET-LEN", net="N", max_length_mm=20)) == []
    assert run_con(LEN, static, pl, con("CON-NET-LEN", net="N", max_length_mm=20.000001)) == []


def test_pin_to_pin_estimate_is_manhattan_between_the_pins() -> None:
    static, pl = tee()
    for extra, fires in ((1, False), (0, False), (-1, True)):
        vs = run_con(
            LEN,
            static,
            pl,
            con("CON-NET-LEN", **{"from": "A.1", "to": "C.1"}, max_length_mm=(20 * MM + extra) / MM),
        )
        assert bool(vs) is fires
        if fires:
            (v,) = vs
            assert v.measured == 20 * MM and v.pins == ("A.1", "C.1") and v.refs == ("A", "C")
    (v,) = run_con(LEN, static, pl, con("CON-NET-LEN", **{"from": "A.1", "to": "B.1"}, max_length_mm=5))
    fix = LEN.fix_actions(v)[0]
    assert fix.tool == "place_adjacent" and dict(fix.args) == {
        "ref": "A",
        "target_ref": "B",
        "target_pin": "1",
    }
    assert "A to B on N" in LEN.hint(v)


def test_pins_on_different_nets_and_single_part_nets_are_unusable() -> None:
    static, pl = tee()
    entries = [
        con("CON-NET-LEN", "DIFF", **{"from": "A.1", "to": "A.2"}, max_length_mm=1),
        con("CON-NET-LEN", "SAME", **{"from": "A.1", "to": "A.1"}, max_length_mm=1),
        con("CON-NET-LEN", "ONE", net="M", max_length_mm=1),
        con("CON-NET-LEN", "NONE", max_length_mm=1),
        con("CON-NET-LEN", "STAGE", net="N", max_length_mm=1, stage="routed"),
        con("CON-NET-LEN", "OK", net="N", max_length_mm=1),
    ]
    vs, ctx = run(LEN, static, pl, intent=intent_of(*entries))
    assert [v.discriminator for v in vs] == ["OK"]
    assert len(ctx.unknowns) == 5


def routed() -> tuple:
    """A (0,0) - B (10,0) joined by a 10 mm track, then a 10 mm track up to C (10,10)."""
    spec = BoardSpec(
        parts=[
            PartSpec("A", [PadSpec("1", (0.0, 0.0), "N")], at=(0.0, 0.0)),
            PartSpec("B", [PadSpec("1", (0.0, 0.0), "N")], at=(10.0, 0.0)),
            PartSpec("C", [PadSpec("1", (0.0, 0.0), "N")], at=(10.0, 10.0)),
            PartSpec("D", [PadSpec("1", (0.0, 0.0), "N")], at=(30.0, 0.0)),
        ],
        tracks=[trk(0, 0, 10, 0), trk(10, 0, 10, 10)],
        vias=[via(10, 5), via(10, 6), via(5, 0), via(20, 20, net="OTHER")],
    )
    return spec.build()


def test_routed_length_between_pins_and_of_a_net() -> None:
    static, pl, routing = routed()
    # auto: the pins A and C are joined by copper: 20 mm, however far apart they could be
    for lim, fires in ((20 * MM + 1, False), (20 * MM, False), (20 * MM - 1, True)):
        vs = run_con(
            LEN,
            static,
            pl,
            con("CON-NET-LEN", **{"from": "A.1", "to": "C.1"}, max_length_mm=lim / MM),
            routing=routing,
        )
        assert bool(vs) is fires
        if fires:
            assert vs[0].measured == 20 * MM and vs[0].extra["stage"] == "routed"
            assert LEN.fix_actions(vs[0]) == []
    # D is not joined: auto falls back to the placement estimate; forcing routed is an unknown
    (v,) = run_con(
        LEN, static, pl, con("CON-NET-LEN", **{"from": "A.1", "to": "D.1"}, max_length_mm=25), routing=routing
    )
    assert v.extra["stage"] == "placement" and v.measured == 30 * MM
    vs, ctx = run(
        LEN,
        static,
        pl,
        routing,
        intent=intent_of(
            con("CON-NET-LEN", **{"from": "A.1", "to": "D.1"}, max_length_mm=25, stage="routed")
        ),
    )
    assert vs == [] and len(ctx.unknowns) == 1
    # a whole net: the total copper is held only when every pad is joined
    (v,) = run_con(LEN, static, pl, con("CON-NET-LEN", net="N", max_length_mm=25), routing=routing)
    assert v.extra["stage"] == "placement"  # D is unrouted
    forced = run_con(
        LEN, static, pl, con("CON-NET-LEN", net="N", max_length_mm=25, stage="placement"), routing=routing
    )
    assert forced[0].extra["stage"] == "placement"


def test_routed_value_is_held_by_delta() -> None:
    static, pl, routing = routed()
    entry = intent_of(con("CON-NET-LEN", **{"from": "A.1", "to": "C.1"}, max_length_mm=5))
    state = LEN.prepare(static, pl, routing, entry, RuleContext("CON-NET-LEN", 3.0, {}))
    row = next(i for i, f in enumerate(static.footprints) if f.ref == "C")
    assert LEN.delta_cost(state, Move((row,), (0,), (0,), (0,), (0,))).soft == 0.0
    assert getattr(LEN, "holds_routing", False)


def test_net_vias_counts_vias_of_the_net() -> None:
    static, pl, routing = routed()
    for lim, fires in ((3, False), (2, True)):
        vs = run_con(VIAS, static, pl, con("CON-NET-VIAS", net="N", max_vias=lim), routing=routing)
        assert bool(vs) is fires
        if fires:
            (v,) = vs
            assert (v.measured, v.limit, v.unit, v.nets, v.ids) == (3, 2, "count", ("N",), ())
            assert v.cost == pytest.approx(0.5)
            assert v.limit_ref is not None and v.limit_ref.param == "max_vias"
            assert VIAS.fix_actions(v) == [] and "3 vias" in VIAS.hint(v)
    (v,) = run_con(VIAS, static, pl, con("CON-NET-VIAS", net="N", max_vias=0), routing=routing)
    assert v.cost == pytest.approx(3.0)  # a zero limit is measured against one via
    assert run_con(VIAS, static, pl, con("CON-NET-VIAS", net="OTHER", max_vias=1), routing=routing) == []


def test_net_vias_is_routing_only_and_needs_tracks() -> None:
    static, pl, routing = routed()
    assert VIAS.needs == frozenset({"tracks"}) and getattr(VIAS, "holds_routing", False)
    entry = intent_of(con("CON-NET-VIAS", net="N", max_vias=1))
    state = VIAS.prepare(static, pl, routing, entry, RuleContext("CON-NET-VIAS", 3.0, {}))
    assert VIAS.delta_cost(state, Move((0,), (1,), (1,), (0,), (0,))).soft == 0.0
    vs, ctx = run(
        VIAS,
        static,
        pl,
        routing,
        intent=intent_of(
            con("CON-NET-VIAS", "BAD", net="NOPE", max_vias=1),
            con("CON-NET-VIAS", "NEG", net="N", max_vias=-1),
        ),
    )
    assert vs == [] and len(ctx.unknowns) == 2
