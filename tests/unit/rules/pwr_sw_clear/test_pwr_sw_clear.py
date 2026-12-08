# ruff: noqa: E501
from __future__ import annotations

import pytest
from routed_path_support import nm, run, trk
from switcher_support import intent, regulator, stage

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.pwr_sw_clear import PwrSwClear
from copperlint.rules.registry import REGISTRY

RULE = PwrSwClear()
IN = intent(sensitive=["AN"])


def test_registered() -> None:
    assert REGISTRY.get("PWR-SW-CLEAR").needs == frozenset({"tracks"})


@pytest.mark.parametrize(("y", "fires"), [(1.199, True), (1.2, False), (1.201, False)])
def test_clearance_limit_to_the_micrometre(y: float, fires: bool) -> None:
    vs, _ = run(RULE, stage(y).build(), intent=IN)
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.unit) == (nm(y - 0.2), nm(1.0), "mm")
        assert v.extra["source"] == "switch" and v.extra["net"] == "AN" and v.nets == ("SW", "AN")


def test_other_layer_is_not_a_clearance_matter() -> None:
    assert run(RULE, stage(0.3, "B.Cu").build(), intent=IN)[0] == []


def test_unmarked_net_is_not_judged() -> None:
    assert run(RULE, stage(0.5).build(), intent=intent())[0] == []
    assert run(RULE, stage(0.5).build(), intent=intent(regulator(sensitive_nets=["AN"])))[0] != []


def test_ignored_and_power_nets_are_not_judged() -> None:
    assert run(RULE, stage(0.5).build(), intent=intent(regulator(ignore_nets=["AN"]), ["AN"]))[0] == []
    assert run(RULE, stage(0.5).build(), intent=intent(regulator(input_net="AN"), ["AN"]))[0] == []


def test_inductor_body_counts() -> None:
    spec = stage(None)
    spec.tracks.append(trk(9, 0.6, 14, 0.6, net="AN"))
    vs, _ = run(RULE, spec.build(), intent=intent(regulator(inductor="L1", switch_nets=["SW"]), ["AN"]))
    kinds = sorted(v.extra["source"] for v in vs)
    assert kinds == ["inductor", "switch"]


def test_entry_limit_and_its_source() -> None:
    b = stage(0.8).build()
    assert run(RULE, b, intent=intent(regulator(sw_min_clearance_mm=0.5), ["AN"]))[0] == []
    (v,) = run(RULE, b, intent=intent(regulator(sw_min_clearance_mm=0.9), ["AN"]))[0]
    assert v.limit_ref is not None
    assert (v.limit, v.limit_ref.layer, v.limit_ref.entry) == (nm(0.9), "instance", "regulators/R1")


def test_counts_and_not_applicable() -> None:
    b = stage(0.8).build()
    vs, ctx = run(RULE, b, intent=IN)
    assert RULE.instance_counts(*b, IN, ctx, vs) == (1, 1)
    assert run(RULE, b, intent={})[1].not_applicable_reason is not None
    assert run(RULE, b, intent=intent())[1].not_applicable_reason is not None


def test_translation_changes_nothing() -> None:
    a = run(RULE, stage(0.8).build(), intent=IN)[0]
    spec = stage(0.8)
    spec.tracks = [
        trk(
            t.start[0] / 1e6 + 7,
            t.start[1] / 1e6 + 3,
            t.end[0] / 1e6 + 7,
            t.end[1] / 1e6 + 3,
            w=0.2,
            layer=t.layer,
            net=t.net,
        )
        for t in spec.tracks
    ]
    for p in spec.parts:
        p.at = (p.at[0] + 7, p.at[1] + 3)
    b = run(RULE, spec.build(), intent=IN)[0]
    assert [(v.measured, v.cost, v.discriminator) for v in a] == [
        (v.measured, v.cost, v.discriminator) for v in b
    ]


def test_delta_cost_is_zero() -> None:
    from copperlint.rules.base import Delta

    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]


def test_fixed_output_feedback_net_is_the_output_and_is_not_a_victim() -> None:
    """A fixed-output part ties its feedback pin to the output net: that net is the power stage's own, never
    judged against the switch node (it runs beside the inductor by design)."""
    from routed_path_support import BoardSpec, PadSpec, PartSpec

    parts = [
        PartSpec(
            "U1", [PadSpec("1", (0, 0), "SW", size=(0.4, 0.4)), PadSpec("2", (0, 5), "VOUT")], at=(0, 0)
        ),
        PartSpec("C1", [PadSpec("1", (0, 0), "VOUT")], at=(8, 0.6)),
    ]
    tracks = [trk(0, 0, 10, 0, net="SW"), trk(0, 5, 8, 0.6, net="VOUT"), trk(1, 0.5, 9, 0.5, net="VOUT")]
    reg = regulator(feedback_pin="U1.2", output_net="VOUT")
    vs, _ = run(RULE, BoardSpec(parts=parts, tracks=tracks).build(), intent=intent(reg))
    assert vs == []
