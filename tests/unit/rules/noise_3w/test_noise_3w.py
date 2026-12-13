# ruff: noqa: E501
from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, nm, run, trk
from switcher_support import regulator

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Track
from copperlint.rules.base import Delta
from copperlint.rules.builtin.noise_3w import Noise3W
from copperlint.rules.registry import REGISTRY

RULE = Noise3W()
W = 0.2
APPROVED: dict[str, Any] = {"status": "approved", "provenance": {"source": "test"}}


def go(spec: BoardSpec, **kw: Any) -> Any:
    return run(RULE, spec.build(), **kw)


def classes(fast: list[str] | None = None, sensitive: list[str] | None = None) -> dict[str, Any]:
    out: list[dict[str, Any]] = []
    if fast:
        out.append({"id": "FAST", "nets": fast, "kind": "high_speed", **APPROVED})
    if sensitive:
        out.append({"id": "SENS", "nets": sensitive, "kind": "sensitive", **APPROVED})
    return {"net_classes": out}


SHORT = {"max_parallel_mm": 0.5}
IN = classes(["CLK"], ["AN"])


def board(
    gap: float = 0.6,
    length: float = 10.0,
    *,
    w_a: float = W,
    w_v: float = W,
    layer_v: str = "F.Cu",
    victim: str = "AN",
    extra: list[Track] | None = None,
) -> BoardSpec:
    """CLK along y=0 from x=0 to 10+; the victim at y=gap from x=0 to ``length``."""
    nets = ["CLK", victim, "AN", "DN", "DP"]
    parts = [
        PartSpec(f"K{i}", [PadSpec("1", (0, 0), n, size=(0.4, 0.4))], at=(i * 3.0, 60.0))
        for i, n in enumerate(dict.fromkeys(nets))
    ]
    tracks = [trk(0, 0, 20, 0, w=w_a, net="CLK"), trk(0, gap, length, gap, w=w_v, layer=layer_v, net=victim)]
    return BoardSpec(parts=parts, tracks=tracks + (extra or []))


def test_registered() -> None:
    assert REGISTRY.get("NOISE-3W").needs == frozenset({"tracks"})
    assert RULE.delta_cost(None, None) == Delta()  # type: ignore[arg-type]


@pytest.mark.parametrize(("gap", "fires"), [(0.599, True), (0.6, False), (0.601, False)])
def test_spacing_limit_to_the_micrometre(gap: float, fires: bool) -> None:
    vs, _ = go(board(gap), intent=IN)
    assert bool(vs) is fires
    if fires:
        (v,) = vs
        assert v.measured == nm(10) and v.limit == nm(5) and v.unit == "mm"
        assert v.extra["spacing"] == nm(gap) and v.nets == ("CLK", "AN")
        assert v.cost == pytest.approx(1.0)


@pytest.mark.parametrize(("length", "fires"), [(5.001, True), (5.0, False), (4.999, False)])
def test_parallel_length_limit_to_the_micrometre(length: float, fires: bool) -> None:
    assert bool(go(board(0.4, length), intent=IN)[0]) is fires


def test_wider_track_sets_the_spacing() -> None:
    # W = 0.4: 3W = 1.2 mm centre to centre
    assert go(board(1.0, w_a=0.4), intent=IN)[0] != []
    assert go(board(1.2, w_a=0.4), intent=IN)[0] == []
    assert go(board(1.2, w_v=0.4), intent=IN)[0] == []
    assert go(board(1.19, w_v=0.4), intent=IN)[0] != []


def test_perpendicular_crossing_and_other_layer_do_not_fire() -> None:
    cross = board(0.4, 0.1, extra=[trk(5, -3, 5, 3, net="AN")])
    assert go(cross, intent=IN)[0] == []
    assert go(board(0.4, layer_v="B.Cu"), intent=IN)[0] == []


def test_angled_piece_within_ten_degrees_counts() -> None:
    near = BoardSpec(
        parts=board().parts,
        tracks=[trk(0, 0, 20, 0, net="CLK"), trk(0, 0.3, 20, 0.3 + 20 * 0.087, net="AN")],  # about 5 degrees
    )
    (v,) = go(near, intent=IN, params=SHORT)[0]
    assert abs(v.extra["spacing"] - nm(0.3)) < nm(0.002)
    steep = BoardSpec(
        parts=board().parts,
        tracks=[trk(0, 0, 20, 0, net="CLK"), trk(0, 0.3, 20, 0.3 + 20 * 0.25, net="AN")],  # about 14 degrees
    )
    assert go(steep, intent=IN, params=SHORT)[0] == []


def test_overlapping_victim_pieces_do_not_count_twice() -> None:
    twice = board(0.4, 10.0, extra=[trk(2, 0.4, 8, 0.4, net="AN")])
    (v,) = go(twice, intent=IN)[0]
    assert v.measured == nm(10)


def test_diff_pair_partner_is_exempt() -> None:
    spec = board(0.4, victim="DN")
    both = {"net_classes": classes(["CLK"], ["DN"])["net_classes"]}
    assert go(spec, intent=both)[0] != []
    facts = facts_of(spec.build()[0], candidates=[("CLK", "DN")])
    assert go(spec, intent=both, facts=facts)[0] == []
    pair = {"diff_pairs": [{"id": "P", "p": "CLK", "n": "DN", **APPROVED}]}
    assert go(spec, intent={**both, **pair})[0] == []


def test_net_is_not_its_own_victim() -> None:
    both = classes(["CLK"], ["CLK"])
    assert go(board(0.4, victim="CLK"), intent=both)[0] == []


def test_victim_modes() -> None:
    fast_only = classes(["CLK"])
    vs, ctx = go(board(0.4), intent=fast_only)
    assert vs == [] and ctx.not_applicable_reason is not None
    vs, _ = go(board(0.4), intent=fast_only, params={"victims": "all_signal"})
    assert [v.extra["victim"] for v in vs] == ["AN"]


def test_regulator_switch_net_is_an_aggressor_and_feedback_a_victim() -> None:
    parts = [
        PartSpec(
            "U1",
            [PadSpec("1", (0, 0), "SW", size=(0.4, 0.4)), PadSpec("2", (0, 5), "FB", size=(0.4, 0.4))],
            at=(0, 30),
        ),
        PartSpec("R1", [PadSpec("1", (0, 0), "FB", size=(0.4, 0.4))], at=(10, 30)),
        PartSpec("L1", [PadSpec("1", (0, 0), "SW", size=(0.4, 0.4))], at=(10, 40)),
    ]
    spec = BoardSpec(parts=parts, tracks=[trk(0, 0, 20, 0, net="SW"), trk(0, 0.4, 20, 0.4, net="FB")])
    intent = {"regulators": [regulator(feedback_net="FB")]}
    (v,) = go(spec, intent=intent)[0]
    assert (v.extra["aggressor"], v.extra["victim"]) == ("SW", "FB")


def test_parameter_overrides_and_source() -> None:
    vs, _ = go(board(0.8), intent=IN, params={"spacing_w": 5.0})
    assert len(vs) == 1
    vs, _ = go(board(0.4), intent=IN, params={"max_parallel_mm": 12.0})
    assert vs == []


def test_hint_fix_and_counts() -> None:
    b = board(0.4)
    vs, ctx = go(b, intent=IN)
    (v,) = vs
    assert "CLK" in RULE.hint(v) and "AN" in RULE.hint(v)
    (fix,) = RULE.fix_actions(v)
    assert fix.args["net"] == "AN"
    assert RULE.instance_counts(*b.build(), IN, ctx, vs) == (1, 1)


def test_not_applicable_without_nets() -> None:
    assert go(board(0.4), intent={})[1].not_applicable_reason is not None


def test_translation_and_repeat_change_nothing() -> None:
    a = go(board(0.4), intent=IN)[0]
    shifted = board(0.4)
    d = nm(7.3)
    shifted.tracks = [
        Track((t.start[0] + d, t.start[1] + d), (t.end[0] + d, t.end[1] + d), t.width, t.layer, t.net)
        for t in shifted.tracks
    ]
    for p in shifted.parts:
        p.at = (p.at[0] + 7.3, p.at[1] + 7.3)
    b = go(shifted, intent=IN)[0]
    c = go(board(0.4), intent=IN)[0]
    key = lambda vs: [(v.measured, v.cost, v.discriminator, v.extra["spacing"]) for v in vs]  # noqa: E731
    assert key(a) == key(b) == key(c)
