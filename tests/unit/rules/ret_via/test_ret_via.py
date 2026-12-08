"""RET-VIA: exact synthetic cases, limits, metamorphic checks and a smoke run on the committed boards."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from limits_support import source
from perturb import check_invariants
from perturb import run as perturb_run
from routed_board_builder import BoardSpec, PadSpec, PartSpec, nm, rect, trk, via, zone
from soft_board_builder import move_of, prepared, run, simple_facts

import copperlint.rules.builtin  # noqa: F401
from copperlint.pipeline import lint_board
from copperlint.rules.base import RuleContext, Violation
from copperlint.rules.builtin.ret_via import RetVia
from copperlint.rules.registry import REGISTRY, RuleSet, load_catalog

RULE = RetVia()
ROOT = Path(__file__).resolve().parents[4]
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
OUTLINE = rect(-5, -10, 25, 10)
PROV = {"by": "human"}


def board(
    *,
    extra_vias: Sequence[Any] = (),
    gnd2: bool = False,
    copper: tuple[str, ...] = FOUR,
    zones: bool = True,
    signal: str = "SCK",
) -> BoardSpec:
    """A signal that dives from F.Cu to B.Cu at x = 5; GND on In1, and +3V3 (or GND with ``gnd2``) on In2."""
    zs = []
    if zones:
        zs = [zone("In1.Cu", "GND", OUTLINE), zone("In2.Cu", "GND" if gnd2 else "+3V3", OUTLINE)]
    return BoardSpec(
        parts=[
            PartSpec("R1", [PadSpec("1", (0, 0), signal, layers=("F.Cu",))], at=(0, 0)),
            PartSpec("R2", [PadSpec("1", (0, 0), signal, layers=("B.Cu",))], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 5, 0, net=signal), trk(5, 0, 10, 0, net=signal, layer="B.Cu")],
        vias=[via(5, 0, net=signal), *extra_vias],
        zones=zs,
        copper=copper,
        outline=OUTLINE,
    )


def lint(
    spec: BoardSpec, intent: Mapping[str, Any] | None = None, params: Mapping[str, Any] | None = None
) -> tuple[list[Violation], RuleContext]:
    static, pl, routing = spec.build()
    ctx = RuleContext(RULE.id, 1.0, {}, facts=simple_facts(static), params=dict(params or {}))
    return RULE.violations(static, pl, routing, intent or {}, ctx), ctx


def test_registered_and_needs_copper() -> None:
    assert "RET-VIA" in REGISTRY
    assert RULE.needs == {"tracks", "vias", "zones"}
    assert RULE.holds_routing


def test_no_return_via_fires_with_the_sentinel_distance() -> None:
    (v,) = lint(board())[0]
    assert v.extra["kind"] == "ref_net_change"
    assert v.extra["exists"] is False and v.extra["found"] == 0
    assert v.limit == nm(5.08) and v.measured == 2 * nm(5.08)
    assert v.cost == pytest.approx(2.0)
    assert v.nets == ("SCK",) and v.at == (nm(5), 0)
    assert v.extra["layers"] == "F.Cu-B.Cu" and v.extra["ref_nets"] == "+3V3,GND"
    assert "return via" in RULE.hint(v)
    assert RULE.fix_actions(v)[0].tool == "add_via"


@pytest.mark.parametrize(("dy", "fires"), [(5.079999, False), (5.08, False), (5.080001, True)])
def test_distance_limit_is_inclusive(dy: float, fires: bool) -> None:
    vs, _ = lint(board(extra_vias=[via(5, dy, net="GND")]))
    assert [v.measured for v in vs] == ([nm(dy)] if fires else [])
    if fires:
        assert vs[0].extra["exists"] is True and vs[0].cost == pytest.approx(1 + 1 / 5_080_000)


def test_a_supply_via_counts_when_the_reference_is_that_supply() -> None:
    assert lint(board(extra_vias=[via(5, 2, net="+3V3")]))[0] == []


def test_vias_of_other_nets_or_short_spans_do_not_count() -> None:
    other = via(5, 1, net="OTHER")
    short = via(5, 1.5, net="GND", layers=("F.Cu", "In1.Cu"))
    vs, _ = lint(board(extra_vias=[other, short]))
    assert len(vs) == 1 and vs[0].extra["found"] == 0


def test_min_return_vias_counts_the_kth_nearest() -> None:
    spec = board(extra_vias=[via(5, 1, net="GND"), via(5, 4, net="GND"), via(5, 6, net="GND")])
    assert lint(spec)[0] == []
    (v,) = lint(spec, params={"min_return_vias": 3})[0]
    assert v.measured == nm(6) and v.extra["found"] == 2 and v.extra["needed"] == 3


def test_through_hole_pin_of_a_ground_net_is_a_return_via() -> None:
    from copperlint.core.model import PadKind

    spec = board()
    spec.parts.append(
        PartSpec("J1", [PadSpec("1", (0, 0), "GND", kind=PadKind.THT, drill=0.8, size=(1.5, 1.5))], at=(5, 3))
    )
    assert lint(spec)[0] == []


def test_same_reference_net_on_both_sides_is_a_layer_change() -> None:
    (v,) = lint(board(gnd2=True))[0]
    assert v.extra["kind"] == "ref_layer_change" and v.extra["ref_nets"] == "GND"


def test_common_reference_layer_is_exempt_unless_required() -> None:
    spec = board(zones=False)
    spec.zones = [zone("In1.Cu", "GND", OUTLINE)]
    spec.vias = [via(5, 0, net="SCK", layers=("F.Cu", "In2.Cu"))]
    spec.tracks = [trk(0, 0, 5, 0, net="SCK"), trk(5, 0, 10, 0, net="SCK", layer="In2.Cu")]
    spec.parts[1].pads[0].layers = ("In2.Cu",)
    # In2.Cu is a signal layer next to the same plane (In1) as F.Cu: the return stays on In1
    assert lint(spec)[0] == []
    (v,) = lint(spec, params={"common_reference": "require"})[0]
    assert v.extra["layers"] == "F.Cu-In2.Cu"


def test_two_layer_board_without_pour_is_unknown_not_clean() -> None:
    vs, ctx = lint(board(zones=False, copper=("F.Cu", "B.Cu")))
    assert vs == []
    assert [u.kind for u in ctx.unknowns] == ["RET-VIA:no_reference_layer"] * 2


def test_two_layer_board_with_a_pour_on_the_far_side_is_judged() -> None:
    spec = board(zones=False, copper=("F.Cu", "B.Cu"))
    spec.zones = [zone("B.Cu", "GND", OUTLINE), zone("F.Cu", "GND", OUTLINE)]
    vs, _ = lint(spec)
    assert len(vs) == 1 and vs[0].extra["kind"] == "ref_layer_change"


def test_a_via_that_only_ends_one_track_is_not_a_layer_change() -> None:
    spec = board()
    spec.tracks = [trk(0, 0, 5, 0, net="SCK")]
    assert lint(spec)[0] == []


def test_hatched_plane_is_unknown() -> None:
    spec = board()
    spec.zones = [zone("In1.Cu", "GND", OUTLINE, hatched=True), zone("In2.Cu", "+3V3", OUTLINE)]
    vs, ctx = lint(spec)
    assert vs == [] and [u.kind for u in ctx.unknowns] == [
        "RET-VIA:no_reference_layer",
        "RET-VIA:ref_unknown",
    ]


def test_scope_by_name_class_and_all_signals() -> None:
    assert lint(board(signal="FOO"))[0] == [] and lint(board(signal="FOO"))[1].not_applicable_reason
    cls = {"net_classes": [{"id": "n1", "status": "approved", "nets": ["FOO"], "kind": "high_speed"}]}
    assert len(lint(board(signal="FOO"), cls)[0]) == 1
    proposed = {"net_classes": [{"id": "n1", "status": "proposed", "nets": ["FOO"], "kind": "high_speed"}]}
    assert lint(board(signal="FOO"), proposed)[1].not_applicable_reason
    assert len(lint(board(signal="FOO"), params={"scope": "all_signals"})[0]) == 1
    for name in ("MOSI", "/ADC/SCK", "CLK_OUT", "SPI_MISO"):
        assert len(lint(board(signal=name))[0]) == 1, name


def limit(param: str, value: float, net: str = "SCK", id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "RET-VIA", "param": param, "value": value,
        "on": {"net": net}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def test_instance_limits_change_the_verdict_and_name_their_source() -> None:
    spec = board(extra_vias=[via(5, 2, net="GND")])
    assert lint(spec)[0] == []
    (v,) = lint(spec, {"limits": [limit("max_return_via_mm", 1.27)]})[0]
    assert v.limit == nm(1.27) and v.measured == nm(2)
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_return_via_mm")
    assert lint(spec, {"limits": [limit("max_return_via_mm", 1.27, net="OTHER")]})[0] == []
    (w,) = lint(
        spec, {"limits": [limit("max_return_via_mm", 1.27), limit("max_return_via_mm", 0.5, id_="L2")]}
    )[0]
    assert source(w)["entry"] == "limits/L2"  # the lower maximum is stricter
    (m,) = lint(spec, {"limits": [limit("min_return_vias", 2)]})[0]
    assert m.extra["needed"] == 2


def test_delta_cost_is_zero_and_state_is_trivial() -> None:
    static, pl, routing = board().build()
    state = prepared(RULE, static, pl, facts=simple_facts(static))
    assert RULE.delta_cost(state, move_of(pl, 0, x=1)).soft == 0.0
    assert RULE.apply(state, move_of(pl, 0, x=1)) is state


def test_metamorphic_translation_rename_local() -> None:
    model = board().build()
    ruleset = RuleSet.from_registry(REGISTRY, load_catalog(), "0.1.0")
    base = perturb_run(model, ruleset)
    assert base["ruleset"]["rules"]["RET-VIA"]["status"] == "ran"
    assert [v["nets"] for v in base["violations"] if v["rule"] == "RET-VIA"] == [["SCK"]]
    assert check_invariants(model, ruleset, RULE) == []


def test_instance_counts() -> None:
    static, pl, routing = board().build()
    vs, ctx = run(RULE, static, pl, routing, facts=simple_facts(static))
    assert RULE.instance_counts(static, pl, routing, {}, ctx, vs) == (1, 1)
    static, pl, routing = board(extra_vias=[via(5, 2, net="GND")]).build()
    vs, ctx = run(RULE, static, pl, routing, facts=simple_facts(static))
    assert RULE.instance_counts(static, pl, routing, {}, ctx, vs) == (1, 0)


@pytest.mark.parametrize("name", ["hasp-switchplate", "i2c-moisture-sensor", "n0183to2k"])
def test_committed_boards_run_and_are_deterministic(name: str) -> None:
    pcb = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    a = lint_board(pcb).report["body"]
    b = lint_board(pcb).report["body"]
    assert a == b
    assert a["ruleset"]["rules"]["RET-VIA"]["status"] in ("ran", "not_applicable")


def _entry(kind: str, **kw: Any) -> dict[str, Any]:
    return (
        {"id": "e1", "status": "approved", **kw, "kind": kind}
        if kind
        else {"id": "e1", "status": "approved", **kw}
    )


@pytest.mark.parametrize(
    "intent",
    [
        {"net_classes": [_entry("analog", nets=["SCK"])]},
        {"net_classes": [_entry("sensitive", nets=["SCK"])]},
        {"symmetric_pairs": [_entry("", nets=["SCK+OTHER"])]},
        {"guards": [_entry("", guarded=["SCK"])]},
        {"sensor_chains": [_entry("", p="SCK", n="OTHER")]},
    ],
)
def test_nets_the_intent_marks_analog_are_not_judged_by_name(intent: Mapping[str, Any]) -> None:
    assert len(lint(board())[0]) == 1
    v, ctx = lint(board(), intent)
    assert v == [] and ctx.not_applicable_reason


def test_a_fast_class_opts_an_analog_marked_net_back_in() -> None:
    intent = {"net_classes": [_entry("analog", nets=["SCK"]), {**_entry("clock", nets=["SCK"]), "id": "e2"}]}
    assert len(lint(board(), intent)[0]) == 1


def test_a_plus_minus_pair_alone_is_not_fast() -> None:
    assert lint(board(signal="IN1+"))[0] == []
