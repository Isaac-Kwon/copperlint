from __future__ import annotations

from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec, nm, run, trk, via

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.sense_pair import SensePair
from copperlint.rules.registry import REGISTRY

RULE = SensePair()
GAP = 0.35


def chain(**extra: Any) -> dict[str, Any]:
    e = {"id": "SC1", "kind": "shunt", "p": "SNS_P", "n": "SNS_N", "status": "approved",
         "provenance": {"source": "test"}, **extra}  # fmt: skip
    return {"sensor_chains": [e]}


def board(
    n_segs: list[tuple[float, float, float, float]] | None = None, vias: list[Any] | None = None
) -> BoardSpec:
    """Shunt pads at the origin, amplifier 20 mm to the right; default routing: two parallel tracks."""

    def _pads() -> list[PadSpec]:
        return [
            PadSpec("1", (0, 0), "SNS_P", size=(0.2, 0.2)),
            PadSpec("2", (0, GAP), "SNS_N", size=(0.2, 0.2)),
        ]

    n_segs = n_segs or [(0, GAP, 20, GAP)]
    parts = [
        PartSpec("R1", _pads()),
        PartSpec("U1", _pads(), at=(20, 0)),
    ]
    tracks = [trk(0, 0, 20, 0, net="SNS_P")] + [trk(*s, net="SNS_N") for s in n_segs]
    return BoardSpec(parts=parts, tracks=tracks, vias=vias or [])


def checks(vs: list[Any]) -> dict[str, Any]:
    return {str(v.extra["check"]): v for v in vs}


def jog(run_mm: float) -> list[tuple[float, float, float, float]]:
    return [
        (0, GAP, 8, GAP),
        (8, GAP, 8, GAP + 0.3),
        (8, GAP + 0.3, 8 + run_mm, GAP + 0.3),
        (8 + run_mm, GAP + 0.3, 8 + run_mm, GAP),
        (8 + run_mm, GAP, 20, GAP),
    ]


def test_registered() -> None:
    assert REGISTRY.get("SENSE-PAIR").needs == frozenset({"tracks"})


def test_coupled_pair_is_clean() -> None:
    b = board().build()
    vs, ctx = run(RULE, b, intent=chain())
    assert vs == [] and ctx.not_applicable_reason is None
    assert RULE.instance_counts(*b, chain(), ctx, vs) == (3, 0)


def test_not_applicable_without_a_shunt_chain() -> None:
    assert run(RULE, board().build(), intent={})[1].not_applicable_reason is not None


@pytest.mark.parametrize(("run_mm", "fires"), [(1.399, False), (1.4, False), (1.401, True)])
def test_uncoupled_limit_is_strict(run_mm: float, fires: bool) -> None:
    vs, _ = run(RULE, board(jog(run_mm)).build(), intent=chain(), params={"max_skew_mm": 50.0})
    got = checks(vs)
    assert ("uncoupled" in got) is fires
    if fires:
        assert (got["uncoupled"].measured, got["uncoupled"].limit) == (nm(run_mm + 0.6), nm(2.0))


def test_via_count_limit() -> None:
    spec = board([(0, GAP, 8, GAP)], vias=[via(8, GAP, "SNS_N")])
    spec.tracks.append(trk(8, GAP, 20, GAP, layer="B.Cu", net="SNS_N"))
    spec.parts[1].pads[1].layers = ("B.Cu",)
    v = checks(run(RULE, spec.build(), intent=chain())[0])["vias"]
    assert (v.measured, v.limit, v.unit) == (1, 0, "count")
    assert "vias" not in checks(run(RULE, spec.build(), intent=chain(max_vias=1))[0])


def test_instance_limits_are_reported() -> None:
    b = board(jog(1.0)).build()
    vs, _ = run(RULE, b, intent=chain(max_uncoupled_mm=0.5), params={"max_skew_mm": 50.0})
    lim = checks(vs)["uncoupled"].limit_ref
    assert (lim.layer, lim.entry) == ("instance", "sensor_chains/SC1")


def test_chain_through_a_series_part() -> None:
    # SNS_N continues through a series resistor: the item "A+B" chains two nets
    spec = board()
    assert run(RULE, spec.build(), intent=chain(p="SNS_P+SNS_P"))[0] is not None


def _with_load() -> BoardSpec:
    """The sense nets also reach a third part 40 mm away; the shunt and the amplifier are R1 and U1."""
    spec = board()
    spec.parts.append(
        PartSpec(
            "J9",
            [
                PadSpec("1", (0, 0), "SNS_P", size=(0.2, 0.2)),
                PadSpec("2", (0, GAP), "SNS_N", size=(0.2, 0.2)),
            ],
            at=(40, 0),
        )
    )
    spec.tracks += [trk(20, 0, 40, 0, net="SNS_P"), trk(20, GAP, 40, GAP, net="SNS_N")]
    return spec


def test_legs_are_measured_between_the_named_shunt_and_amplifier() -> None:
    vs, ctx = run(RULE, _with_load().build(), intent=chain(shunt="R1", amp="U1"))
    assert vs == [] and [u.kind for u in ctx.unknowns] == []


def test_a_bad_row_name_falls_back_to_the_net_ends() -> None:
    a = run(RULE, _with_load().build(), intent=chain(shunt="R1", amp="R1"))
    b = run(RULE, _with_load().build(), intent=chain())
    assert [u.kind for u in a[1].unknowns] == [u.kind for u in b[1].unknowns]


def _far_pads() -> BoardSpec:
    """Shunt pads 6 mm apart; the N line runs down between them inside the pad box, then beside the P line."""
    parts = [
        PartSpec(
            "R1",
            [PadSpec("1", (0, 0), "SNS_P", size=(0.2, 0.2)), PadSpec("2", (0, 6), "SNS_N", size=(0.2, 0.2))],
        ),
        PartSpec(
            "U1",
            [
                PadSpec("1", (0, 0), "SNS_P", size=(0.2, 0.2)),
                PadSpec("2", (0, GAP), "SNS_N", size=(0.2, 0.2)),
            ],
            at=(20, 0),
        ),
    ]
    tracks = [
        trk(0, 0, 20, 0, net="SNS_P"),
        trk(0, 6, 0, GAP, net="SNS_N"),
        trk(0, GAP, 20, GAP, net="SNS_N"),
    ]
    return BoardSpec(parts=parts, tracks=tracks)


def test_pad_box_exemption_is_off_by_default_and_per_entry() -> None:
    b = _far_pads().build()
    shunt = {"shunt": "R1", "amp": "U1", "gap_mm": GAP}
    (v,) = [
        x
        for x in run(RULE, b, intent=chain(**shunt), params={"max_skew_mm": 50.0})[0]
        if x.extra["check"] == "uncoupled"
    ]
    assert v.measured > nm(4.0)
    vs, _ = run(RULE, b, intent=chain(exempt_pad_box=True, **shunt), params={"max_skew_mm": 50.0})
    assert "uncoupled" not in checks(vs)


def test_pad_box_exemption_needs_the_shunt_part() -> None:
    vs, _ = run(
        RULE, _far_pads().build(), intent=chain(exempt_pad_box=True, gap_mm=GAP), params={"max_skew_mm": 50.0}
    )
    assert "uncoupled" in checks(vs)
