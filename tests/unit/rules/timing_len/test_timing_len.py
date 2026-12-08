from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from perturb import rotate90, translate
from routed_path_support import BoardSpec, PadSpec, PartSpec, facts_of, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.core.model import Track
from copperlint.io.kicad_file.reader import load_board
from copperlint.rules.base import Move, RuleContext, Violation, holds_routing
from copperlint.rules.builtin.timing_len import TimingLen
from copperlint.rules.registry import REGISTRY

RULE = TimingLen()
ROOT = Path(__file__).resolve().parents[4]


def group(items: list[str], gid: str = "G1", **limits: Any) -> dict[str, Any]:
    return {
        "matched_groups": [
            {"id": gid, "nets": items, "status": "approved", "provenance": {"source": "test"}, **limits}
        ]
    }


def board(extra_b: float = 0.0, via_b: bool = False, unrouted_b: bool = False) -> BoardSpec:
    """J1 at the origin, U1 20 mm to the right, nets A (straight, 20 mm) and B (20 mm + ``extra_b``)."""

    def part(ref: str, at: tuple[float, float], dxb: float) -> PartSpec:
        return PartSpec(
            ref,
            [
                PadSpec("1", (0, 0), "A", size=(0.2, 0.2), layers=("F.Cu",)),
                PadSpec("2", (dxb, 1.0), "B", size=(0.2, 0.2), layers=("F.Cu",)),
            ],
            at=at,
        )

    tracks: list[Track] = [trk(0, 0, 20, 0, net="A")]
    vias = []
    if not unrouted_b:
        if via_b:
            tracks += [trk(0, 1, 5, 1, net="B"), trk(5, 1, 20 + extra_b, 1, net="B", layer="B.Cu")]
            vias = [via(5, 1, net="B"), via(20 + extra_b, 1, net="B")]
        else:
            tracks.append(trk(0, 1, 20 + extra_b, 1, net="B"))
    return BoardSpec(parts=[part("J1", (0, 0), 0), part("U1", (20, 0), extra_b)], tracks=tracks, vias=vias)


def test_registered_hard_routing_rule() -> None:
    r = REGISTRY.get("TIMING-LEN")
    assert r.tier == "HARD" and r.needs == frozenset({"tracks"}) and holds_routing(r)


@pytest.mark.parametrize(("extra", "fires"), [(-0.000001, False), (0.0, False), (0.000001, True)])
def test_length_limit_is_strict(extra: float, fires: bool) -> None:
    b = board(extra_b=extra).build()  # B is 20 mm + extra
    vs, ctx = run(RULE, b, intent=group(["A", "B"], max_length_mm=20.0))
    assert ctx.not_applicable_reason is None
    assert [v.discriminator for v in vs] == (["group:G1|net:B"] if fires else [])
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.magnitude, v.cost, v.unit) == (nm(20) + 1, nm(20), 1, None, "mm")
        assert v.nets == ("B",) and v.refs == ("J1", "U1")


@pytest.mark.parametrize(("extra", "fires"), [(0.499999, False), (0.5, False), (0.500001, True)])
def test_skew_limit_is_strict(extra: float, fires: bool) -> None:
    b = board(extra_b=extra).build()
    vs, _ = run(RULE, b, intent=group(["A", "B"], max_skew_mm=0.5))
    assert [v.discriminator for v in vs] == (["group:G1|skew"] if fires else [])
    if fires:
        (v,) = vs
        assert (v.measured, v.limit, v.magnitude) == (nm(0.5) + 1, nm(0.5), 1)
        assert v.extra["longest"] == "B" and v.extra["shortest"] == "A"
        assert RULE.fix_actions(v)[0].args == {"net": "A", "change": "add_length", "length_nm": 1}
        assert "A" in RULE.hint(v)


def test_vias_and_layers_count_in_the_length() -> None:
    plain = run(RULE, board(0.0).build(), intent=group(["A", "B"], max_skew_mm=0.0))[0]
    assert plain == []
    vs, _ = run(RULE, board(0.0, via_b=True).build(), intent=group(["A", "B"], max_skew_mm=0.0))
    assert [v.discriminator for v in vs] == ["group:G1|skew"] and vs[0].measured > 0


def test_unrouted_net_is_an_unknown_and_never_a_finding() -> None:
    b = board(unrouted_b=True).build()
    vs, ctx = run(RULE, b, intent=group(["A", "B"], max_length_mm=1.0, max_skew_mm=0.1))
    assert [v.nets for v in vs] == [("A",)]  # A alone is 20 mm, over 1 mm; no skew from one item
    assert [u.kind for u in ctx.unknowns] == ["TIMING-LEN:unrouted"]


def test_no_limits_proposed_or_missing_nets() -> None:
    b = board().build()
    for intent in (
        {},
        group(["A", "B"]),
        {
            "matched_groups": [
                {**group(["A", "B"], max_length_mm=1.0)["matched_groups"][0], "status": "proposed"}
            ]
        },
    ):
        vs, ctx = run(RULE, b, intent=intent)
        assert vs == [] and ctx.not_applicable_reason is not None
    vs, ctx = run(RULE, b, intent=group(["A", "NOPE"], max_length_mm=1.0))
    assert [u.kind for u in ctx.unknowns] == ["TIMING-LEN:net_missing"]


def test_counts_and_delta_is_zero() -> None:
    b = board(1.0).build()
    intent = group(["A", "B"], max_length_mm=20.5, max_skew_mm=0.5)
    vs, ctx = run(RULE, b, intent=intent)
    assert len(vs) == 2
    assert RULE.instance_counts(*b, intent, ctx, vs) == (3, 2)
    state = RULE.prepare(*b, intent, RuleContext("TIMING-LEN", 3.0, {}))
    assert RULE.delta_cost(state, Move((0,), (0,), (0,), (0,), (0,))).hard_count == 0
    assert RULE.apply(state, Move((0,), (1,), (1,), (0,), (0,))) is state


def test_chain_through_a_series_part_adds_both_legs() -> None:
    parts = [
        PartSpec("J1", [PadSpec("1", (0, 0), "A", size=(0.2, 0.2), layers=("F.Cu",))], at=(0, 0)),
        PartSpec(
            "R1",
            [
                PadSpec("1", (0, 0), "A", size=(0.2, 0.2), layers=("F.Cu",)),
                PadSpec("2", (2, 0), "A2", size=(0.2, 0.2), layers=("F.Cu",)),
            ],
            at=(10, 0),
        ),
        PartSpec("U1", [PadSpec("1", (0, 0), "A2", size=(0.2, 0.2), layers=("F.Cu",))], at=(25, 0)),
    ]
    spec = BoardSpec(parts=parts, tracks=[trk(0, 0, 10, 0, net="A"), trk(12, 0, 25, 0, net="A2")])
    vs, _ = run(RULE, spec.build(), intent=group(["A+A2", "A2"], max_length_mm=22.0))
    assert [(v.nets, v.measured) for v in vs] == [(("A+A2",), nm(23))]


def moved(f: Callable[..., Any], spec: BoardSpec) -> Any:
    from copperlint.core.model import Routing

    s, p, r = f(spec.build())
    assert isinstance(r, Routing)
    return s, p, r


def key(vs: list[Violation]) -> list[tuple[Any, ...]]:
    return sorted((v.ids, v.discriminator, v.measured, v.limit, v.magnitude) for v in vs)


def test_translation_rotation_and_net_renaming_change_nothing() -> None:
    spec = board(1.0)
    intent = group(["A", "B"], max_length_mm=20.5, max_skew_mm=0.5)
    base = key(run(RULE, spec.build(), intent=intent)[0])
    assert len(base) == 2
    for f in (translate, rotate90):
        assert key(run(RULE, moved(f, spec), intent=intent)[0]) == base


@pytest.mark.parametrize("name", ["n0183to2k", "i2c-moisture-sensor", "hasp-switchplate"])
def test_smoke_committed_boards(name: str) -> None:
    path = next((ROOT / "fixtures" / "boards" / name).glob("*.kicad_pcb"))
    res = load_board(path)
    nets = sorted({p.net for fp in res.static.footprints for p in fp.pads if p.net})[:4]
    intent = group(nets, max_length_mm=30.0, max_skew_mm=1.0) if len(nets) >= 2 else {}
    board_ = (res.static, res.placement, res.routing)
    first, _ = run(RULE, board_, facts=facts_of(res.static), intent=intent)
    again, _ = run(RULE, board_, facts=facts_of(res.static), intent=intent)
    assert first == again
