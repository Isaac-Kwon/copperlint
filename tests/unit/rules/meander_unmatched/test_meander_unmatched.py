from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.base import Violation
from copperlint.rules.builtin.meander_unmatched import MeanderUnmatched
from copperlint.rules.registry import REGISTRY

RULE = MeanderUnmatched()


def board(pts: list[tuple[float, float]], net: str = "SIG") -> BoardSpec:
    def part(ref: str, at: tuple[float, float]) -> PartSpec:
        return PartSpec(ref, [PadSpec("1", (0, 0), net, size=(0.3, 0.3))], at=at)

    tracks = [trk(a[0], a[1], b[0], b[1], net=net) for a, b in zip(pts, pts[1:], strict=False)]
    return BoardSpec(parts=[part("J1", pts[0]), part("U1", pts[-1])], tracks=tracks)


def serpentine(verticals: int, pitch: float = 1.0, amp: float = 2.0, net: str = "SIG") -> BoardSpec:
    """A square wave on a straight 30 mm net: ``verticals`` legs of ``amp`` alternate up and down."""
    pts = [(0.0, 0.0), (5.0, 0.0)]
    x, y = 5.0, 0.0
    for k in range(verticals):
        y = amp if k % 2 == 0 else 0.0
        pts.append((x, y))
        x += pitch
        pts.append((x, y))
    pts.append((30.0, y))
    return board(pts, net)


def intent(section: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {section: [{"id": "E1", "status": "approved", "provenance": {}, **entry}]}


def go(spec: BoardSpec, **kw: Any) -> list[Violation]:
    return run(RULE, spec.build(), **kw)[0]


def test_registered_routed_only() -> None:
    r = REGISTRY.get("MEANDER-UNMATCHED")
    assert r.tier == "SOFT" and r.needs == frozenset({"tracks"})


def test_serpentine_fires_with_extra_length_and_region() -> None:
    (v,) = go(serpentine(4))
    assert v.extra["reversals"] == 3 and v.extra["bbox"] == (nm(5), 0, nm(8), nm(2))
    assert v.measured == nm(8) and v.unit == "mm" and v.nets == ("SIG",)
    assert v.cost is not None and v.cost > 0


def test_two_reversals_do_not_fire_and_the_limit_is_the_param() -> None:
    assert go(serpentine(3)) == []
    assert go(serpentine(4), params={"min_reversals": 4}) == []
    assert len(go(serpentine(3), params={"min_reversals": 2})) == 1


@pytest.mark.parametrize(("pitch", "fires"), [(3.0, True), (3.001, False)])
def test_connecting_leg_limit(pitch: float, fires: bool) -> None:
    assert bool(go(serpentine(4, pitch=pitch))) is fires


def test_short_legs_are_not_serpentine() -> None:
    assert go(serpentine(4, amp=0.29)) == []
    assert len(go(serpentine(4, amp=0.3))) == 1


def test_obstacle_detours_do_not_fire() -> None:
    one = board([(0, 0), (10, 0), (10, 2), (15, 2), (15, 0), (30, 0)])
    two = board([(0, 0), (8, 0), (8, 2), (10, 2), (10, 0), (15, 0), (15, 2), (17, 2), (17, 0), (30, 0)])
    assert go(one) == []
    assert go(two) == []  # two bumps far apart: the connecting leg is longer than the amplitude limit
    close = board([(0, 0), (8, 0), (8, 2), (10, 2), (10, 0), (12, 0), (12, 2), (14, 2), (14, 0), (30, 0)])
    assert len(go(close)) == 1  # the same two bumps 2 mm apart are three reversals: a serpentine


def test_straight_route_passes() -> None:
    assert go(board([(0, 0), (30, 0)])) == []


def test_matched_and_timed_nets_are_exempt() -> None:
    spec = serpentine(4)
    assert len(go(spec)) == 1
    for section, entry in (
        ("diff_pairs", {"p": "SIG", "n": "SIG_N"}),
        ("matched_groups", {"nets": ["SIG", "OTHER"]}),
        ("sensor_chains", {"kind": "shunt", "p": "SIG", "n": "OTHER"}),
        ("constraints", {"kind": "CON-NET-LEN", "net": "SIG", "max_length_mm": 40}),
        ("net_classes", {"nets": ["SIG"], "kind": "other", "max_length_mm": 40}),
    ):
        assert go(spec, intent=intent(section, entry)) == [], section
    proposed = intent("matched_groups", {"nets": ["SIG", "OTHER"]})
    proposed["matched_groups"][0]["status"] = "proposed"
    assert len(go(spec, intent=proposed)) == 1
    assert go(spec, params={"exempt_nets": "FOO, SIG"}) == []


def test_power_net_and_unrouted_net_are_not_judged() -> None:
    spec = serpentine(4)
    facts = facts_of(spec.build()[0], kinds={"SIG": "power"})
    assert go(spec, facts=facts) == []
    spec.tracks.pop()  # break the route
    assert go(spec) == []


def test_findings_are_deterministic() -> None:
    b = serpentine(6).build()
    assert run(RULE, b)[0] == run(RULE, b)[0] and len(run(RULE, b)[0]) == 1


def test_instance_counts_hint_and_fix() -> None:
    b = serpentine(4).build()
    vs, ctx = run(RULE, b)
    assert RULE.instance_counts(*b, {}, ctx, vs) == (1, 1)
    assert RULE.hint(vs[0]) and RULE.fix_actions(vs[0])


def test_clock_and_pin_form_owners_exempt_and_unusable_ones_do_not() -> None:
    spec = serpentine(4)
    clock = {"id": "C1", "source": "J1.1", "loads": ["U1.1"]}
    assert len(go(spec, intent=intent("clocks", clock))) == 1  # a clock with no limit owns nothing
    assert go(spec, intent=intent("clocks", {**clock, "matched": True})) == []
    assert go(spec, intent=intent("clocks", {**clock, "max_length_mm": 40})) == []
    pins = {"kind": "CON-NET-LEN", "from": "J1.1", "to": "U1.1", "max_length_mm": 40}
    assert go(spec, intent=intent("constraints", pins)) == []
    for bad in ({**pins, "to": "U1"}, {**pins, "to": None}, {**pins, "net": "OTHER"}):
        assert len(go(spec, intent=intent("constraints", bad))) == 1, bad
    assert go(spec, intent=intent("matched_groups", {"nets": ["S*"]})) == []
    assert (
        len(go(spec, intent=intent("net_classes", {"nets": ["SIG"], "kind": "other", "max_length_mm": None})))
        == 1
    )


def test_owner_entries_may_name_nets_by_pattern_and_a_pattern_without_a_net_owns_nothing() -> None:
    spec = serpentine(4)
    for section, entry in (
        ("diff_pairs", {"p": "SI*", "n": "OTHER"}),
        ("net_classes", {"nets": ["S?G"], "kind": "other", "max_skew_ps": 10}),
        ("constraints", {"kind": "CON-NET-LEN", "net": "S*", "max_length_mm": 40}),
        ("matched_groups", {"nets": ["SIG+OTHER"]}),
    ):
        assert go(spec, intent=intent(section, entry)) == [], section
    for section, entry in (
        ("diff_pairs", {"p": "X*", "n": "Y*"}),
        ("net_classes", {"nets": ["X*"], "kind": "other", "max_length_mm": 40}),
        ("constraints", {"kind": "CON-NET-LEN", "net": "X*", "max_length_mm": 40}),
    ):
        assert len(go(spec, intent=intent(section, entry))) == 1, section
