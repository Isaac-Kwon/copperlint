from __future__ import annotations

import pytest
from routed_path_support import nm, run
from switcher_support import intent, regulator, stage

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.pwr_sw_shield import PwrSwShield

RULE = PwrSwShield()
IN = intent(sensitive=["AN"])


@pytest.mark.parametrize(("y", "fires"), [(0.399, True), (0.4, False), (0.0, True)])
def test_margin_limit_to_the_micrometre(y: float, fires: bool) -> None:
    vs, _ = run(RULE, stage(y, "B.Cu").build(), intent=IN)
    assert bool(vs) is fires
    if fires and y:
        (v,) = vs
        assert (v.measured, v.limit) == (nm(y - 0.2), nm(0.2))
        assert v.extra["adjacent_layer"] == "B.Cu" and v.extra["layer"] == "F.Cu"


def test_same_layer_is_not_a_shield_matter() -> None:
    assert run(RULE, stage(0.0, "F.Cu").build(), intent=IN)[0] == []


def test_four_layer_stack_only_adjacent_layer_counts() -> None:
    vs, _ = run(RULE, stage(0.0, "In2.Cu", copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")).build(), intent=IN)
    assert vs == []
    vs, _ = run(RULE, stage(0.0, "In1.Cu", copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")).build(), intent=IN)
    assert len(vs) == 1


def test_inductor_body_over_a_sensitive_net() -> None:
    from routed_path_support import trk

    spec = stage(None)
    spec.tracks.append(trk(10, 0, 13, 0, net="AN", layer="B.Cu"))
    vs, _ = run(RULE, spec.build(), intent=intent(regulator(inductor="L1", switch_nets=["SW"]), ["AN"]))
    assert {v.extra["source"] for v in vs} == {"inductor", "switch"}


def test_entry_margin_and_not_applicable() -> None:
    b = stage(0.5, "B.Cu").build()
    assert run(RULE, b, intent=IN)[0] == []
    (v,) = run(RULE, b, intent=intent(regulator(shield_margin_mm=0.4), ["AN"]))[0]
    assert v.limit == nm(0.4)
    assert run(RULE, b, intent={})[1].not_applicable_reason is not None
