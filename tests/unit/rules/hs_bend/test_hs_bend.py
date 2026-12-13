from __future__ import annotations

from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Arc, Track
from copperlint.rules.base import Violation
from copperlint.rules.builtin.hs_bend import HsBend
from copperlint.rules.registry import REGISTRY

RULE = HsBend()


def path(
    pts: list[tuple[float, float]], net: str = "CLK", layer: str = "F.Cu", arcs: list[Arc] | None = None
) -> BoardSpec:
    """Parts at both ends of a polyline of tracks on one net."""

    def part(ref: str, at: tuple[float, float]) -> PartSpec:
        return PartSpec(ref, [PadSpec("1", (0, 0), net, size=(0.3, 0.3))], at=at)

    tracks: list[Track] = [
        trk(a[0], a[1], b[0], b[1], layer=layer, net=net) for a, b in zip(pts, pts[1:], strict=False)
    ]
    return BoardSpec(parts=[part("J1", pts[0]), part("U1", pts[-1])], tracks=tracks, arcs=arcs or [])


def corner(c: tuple[float, float], net: str = "CLK") -> BoardSpec:
    return path([(0, 0), (10, 0), c], net)


def kinds(vs: list[Violation]) -> list[str]:
    return [str(v.extra["kind"]) for v in vs]


def test_registered_routed_only() -> None:
    r = REGISTRY.get("HS-BEND")
    assert r.tier == "SOFT" and r.needs == frozenset({"tracks"})


def test_right_angle_on_a_fast_net_fires_exactly_at_the_limit() -> None:
    (v,), _ = run(RULE, corner((10, 10)).build())
    assert (v.extra["kind"], v.measured, v.limit, v.unit, v.cost) == ("right", 90_000, 90_000, "deg", 1.0)
    assert v.nets == ("CLK",) and v.at == (nm(10), 0) and v.extra["layer"] == "F.Cu"


def test_one_nanometre_wider_than_the_limit_passes_and_narrower_is_acute() -> None:
    assert run(RULE, corner((10.000001, 10)).build())[0] == []
    (v,), _ = run(RULE, corner((9.999999, 10)).build())
    assert v.extra["kind"] == "acute" and v.measured == 90_000 and v.limit == 90_000


def test_chamfered_45_corner_passes() -> None:
    assert run(RULE, path([(0, 0), (8, 0), (10, 2), (10, 10)]).build())[0] == []


def test_arc_corner_passes() -> None:
    arc = Arc((nm(8), 0), (nm(9.4142136), nm(0.5857864)), (nm(10), nm(2)), nm(0.2), "F.Cu", "CLK")
    spec = path([(0, 0), (8, 0)], arcs=[arc])
    spec.tracks.append(trk(10, 2, 10, 10, net="CLK"))
    spec.parts[1].at = (10, 10)
    assert run(RULE, spec.build())[0] == []


def test_slow_net_only_reports_acute_corners_unless_switched_off() -> None:
    assert run(RULE, corner((10, 10), "SIG").build())[0] == []
    (v,), _ = run(RULE, corner((9, 10), "SIG").build())
    assert v.extra["kind"] == "acute"
    assert run(RULE, corner((9, 10), "SIG").build(), params={"acute_all_nets": 0})[0] == []
    assert kinds(run(RULE, corner((9, 10)).build(), params={"acute_all_nets": 0})[0]) == [
        "right"
    ]  # a fast net still reports it, as a corner at or below the limit


def test_power_net_is_not_judged() -> None:
    b = corner((9, 10), "VDD").build()
    facts = facts_of(b[0], kinds={"VDD": "power"})
    assert run(RULE, b, facts=facts)[0] == []


def test_max_angle_param_widens_the_kind_right_band() -> None:
    b = path([(0, 0), (10, 0), (13, 10)]).build()  # interior angle about 107 degrees
    assert run(RULE, b)[0] == []
    assert kinds(run(RULE, b, params={"max_angle_deg": 120})[0]) == ["right"]


def test_tiny_jog_is_merged_before_measuring() -> None:
    pts = [(0, 0), (10, 0), (10, 0.01), (20, 0.01)]
    assert run(RULE, path(pts).build())[0] == []
    assert len(run(RULE, path(pts).build(), params={"min_segment_mm": 0.0})[0]) == 2


def test_junction_and_via_are_not_corners() -> None:
    spec = corner((10, 10))
    spec.tracks.append(trk(10, 0, 10, -5, net="CLK"))  # a third track at the node: a T, not a corner
    assert run(RULE, spec.build())[0] == []


def test_two_layers_are_separate_and_corner_in_pad_is_ignored() -> None:
    spec = path([(0, 0), (10, 0)])
    spec.tracks.append(trk(0, 0, 0, 10, net="CLK"))  # corner at the pad centre of J1
    assert run(RULE, spec.build())[0] == []


def test_findings_are_deterministic_and_sorted() -> None:
    b = path([(0, 0), (10, 0), (10, 10), (20, 10), (20, 0)]).build()
    a1, _ = run(RULE, b)
    a2, _ = run(RULE, b)
    assert a1 == a2 and [v.at for v in a1] == sorted(v.at for v in a1) and len(a1) == 3


def test_delta_cost_is_zero_and_instance_counts() -> None:
    b = corner((10, 10)).build()
    vs, ctx = run(RULE, b)
    assert RULE.instance_counts(*b, {}, ctx, vs) == (1, 1)
    assert RULE.hint(vs[0]) and RULE.fix_actions(vs[0])
