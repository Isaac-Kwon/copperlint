# ruff: noqa: E501
from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import nm, poly, run, trk, zone
from switcher_support import intent, regulator, stage

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.pwr_fb_node import PwrFbNode
from copperlint.rules.registry import REGISTRY

RULE = PwrFbNode()


def reg(**kw: Any) -> dict[str, Any]:
    return regulator(feedback_pin="U1.2", divider=["R1"], inductor="L1", output_net="VOUT", **kw)


def board(
    length: float = 12.0, extra: list[Any] | None = None, zones: list[Any] | None = None
) -> tuple[Any, Any, Any]:
    """FB pin at (0,5), divider R1 FB pad at (0,12): spread 7 mm, track 12 mm unless ``length`` is changed."""
    spec = stage(None)
    spec.tracks.append(trk(0, 5, 0, length, net="FB"))
    spec.tracks += extra or []
    spec.zones += zones or []
    return spec.build()


def kinds(vs: list[Any]) -> list[str]:
    return sorted(v.extra["kind"] for v in vs)


def test_registered() -> None:
    r = REGISTRY.get("PWR-FB-NODE")
    assert r.tier == "SOFT" and r.needs == frozenset()


@pytest.mark.parametrize(("limit", "fires"), [(6.999, True), (7.0, False), (7.001, False)])
def test_spread_limit_to_the_micrometre(limit: float, fires: bool) -> None:
    vs, _ = run(RULE, board(), intent=intent(reg(fb_node_max_spread_mm=limit)))
    assert kinds(vs) == (["spread"] if fires else [])
    if fires:
        assert (vs[0].measured, vs[0].limit, vs[0].unit) == (nm(7), nm(limit), "mm")
        assert vs[0].extra["far_ref"] == "R1"


def test_default_spread_is_six_millimetres() -> None:
    (v,) = run(RULE, board(), intent=intent(reg()))[0]
    assert (v.extra["kind"], v.limit) == ("spread", nm(6.0))


def test_spread_needs_no_copper() -> None:
    spec = stage(None)
    vs, ctx = run(RULE, spec.build(), intent=intent(reg()))
    assert kinds(vs) == ["spread"] and ctx.not_applicable_reason is None


def test_branches_count_toward_node_copper() -> None:
    quiet = reg(fb_node_max_spread_mm=10.0)
    assert run(RULE, board(), intent=intent(quiet))[0] == []
    b = board(extra=[trk(0, 8, 9, 8, net="FB")])  # 12 mm trace plus a 9 mm branch ... 7 + 9 = 16 mm total
    vs, _ = run(RULE, b, intent=intent(quiet))
    assert vs == []
    vs, _ = run(RULE, b, intent=intent(quiet), params={"max_node_copper_mm": 15.0})
    (v,) = vs
    assert (v.extra["kind"], v.measured) == ("copper", nm(7 + 9))


def test_pour_on_the_node_fires_and_a_sliver_does_not() -> None:
    quiet = reg(fb_node_max_spread_mm=10.0)
    big = zone("F.Cu", "FB", poly((-5, 20), (-1, 20), (-1, 24), (-5, 24)))
    vs, _ = run(RULE, board(zones=[big]), intent=intent(quiet))
    (v,) = vs
    assert v.extra["kind"] == "pour" and v.unit == "mm2" and v.measured == 16_000_000_000_000
    small = zone("F.Cu", "FB", poly((-5, 20), (-4.5, 20), (-4.5, 21), (-5, 21)))
    assert run(RULE, board(zones=[small]), intent=intent(quiet))[0] == []


def test_fixed_output_has_no_divider_node_and_is_not_judged() -> None:
    fixed = regulator(feedback_pin="U1.2", output_net="FB")
    vs, ctx = run(RULE, board(), intent=intent(fixed))
    assert vs == [] and ctx.not_applicable_reason is not None


def test_not_applicable_without_feedback_data() -> None:
    assert run(RULE, board(), intent={})[1].not_applicable_reason is not None
    assert run(RULE, board(), intent=intent(regulator()))[1].not_applicable_reason is not None


def test_translation_invariance() -> None:
    from perturb import translate

    b = board()
    base = [(v.measured, v.discriminator) for v in run(RULE, b, intent=intent(reg()))[0]]
    assert base
    assert [(v.measured, v.discriminator) for v in run(RULE, translate(b), intent=intent(reg()))[0]] == base


def test_entry_fields_are_instance_limits() -> None:
    vs, _ = run(RULE, board(), intent=intent(reg(fb_node_max_spread_mm=3.0)))
    (v,) = vs
    assert v.limit == nm(3.0) and v.limit_ref is not None and v.limit_ref.layer == "instance"
    b = board(extra=[trk(0, 8, 9, 8, net="FB")])
    vs, _ = run(RULE, b, intent=intent(reg(fb_node_max_spread_mm=10.0, fb_node_max_copper_mm=10.0)))
    assert [v.extra["kind"] for v in vs] == ["copper"] and vs[0].limit == nm(10.0)
