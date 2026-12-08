"""Registration of the guard stitching, under-trace and fence defect generators."""

from __future__ import annotations

from typing import Any

import pytest
from routed_board_builder import BoardSpec, PadSpec, PartSpec, trk, via

from copperlint.intent.facts import extract_facts
from copperlint.pipeline import default_ruleset
from copperlint.tools import defects as D
from copperlint.tools import defects_guard_next as G


def test_generators_are_registered_with_their_rules() -> None:
    for kind, rule in G.RULE_OF_KIND_GUARD_NEXT.items():
        assert kind in D.GENERATORS and D.RULE_OF_KIND[kind] == rule
    assert set(G.GENERATORS_GUARD_NEXT) == set(G.RULE_OF_KIND_GUARD_NEXT)
    assert set(G.RULE_OF_KIND_GUARD_NEXT.values()) == {"GUARD-VIA", "HIZ-UNDER", "GUARD-RING"}


# ---- a synthetic guarded trace: every generator fires on it and its control stays quiet

_RS = D.default_run_ruleset(default_ruleset())
_INTENT: dict[str, Any] = {
    "schema": "copperlint/intent@0",
    "attestations": [],
    "guards": [
        {
            "id": "G1",
            "guarded": ["HZ"],
            "guard": "GRD",
            "drive": "ground",
            "status": "approved",
            "provenance": {"by": "human"},
        }
    ],
}


def _ctx() -> D.BoardCtx:
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))]),
        PartSpec("J1", [PadSpec("1", (0, 0), "HZ", size=(0.2, 0.2))], at=(30, 0)),
        PartSpec("K1", [PadSpec("1", (0, 0), "GRD", size=(0.2, 0.2))], at=(0, 20)),
        PartSpec("K2", [PadSpec("1", (0, 0), "OTH", size=(0.2, 0.2))], at=(30, 20)),
    ]
    tracks = [trk(0, 0, 30, 0, net="HZ")]
    for s in (1, -1):
        tracks += [
            trk(0, s * 0.5, 30, s * 0.5, net="GRD"),
            trk(0, s * 0.5, 30, s * 0.5, layer="B.Cu", net="GRD"),
        ]
    vias = [via(x, 1.0, net="GRD") for x in (2.5, 7.5, 12.5, 17.5, 22.5, 27.5)]
    static, placement, routing = BoardSpec(parts=parts, tracks=tracks, vias=vias).build()
    facts = extract_facts(static, routing, _INTENT, {})
    base = D.lint_state(static, placement, routing, _INTENT, facts, _RS)
    c = D.BoardCtx(
        "synthetic", static, placement, routing, _INTENT, facts, base, D.Limits.of(_RS, _INTENT, routing), "0"
    )
    c.ruleset = _RS
    return c


@pytest.fixture(scope="module")
def ctx() -> D.BoardCtx:
    return _ctx()


def test_the_synthetic_guard_is_clean_to_begin_with(ctx: D.BoardCtx) -> None:
    assert [v["rule"] for v in ctx.baseline["violations"] if v["rule"] in ("GUARD-VIA", "HIZ-UNDER")] == []


def test_removing_the_stitching_vias_is_found(ctx: D.BoardCtx) -> None:
    (d,) = G.gen_guard_via_removed(ctx, 0)
    assert isinstance(d, D.Defect)
    out = D.run_defect(ctx, d, _RS)
    assert out.detected and (out.measured or 0) > 20.0


def test_a_track_under_the_guarded_one_is_found_and_the_control_is_quiet(ctx: D.BoardCtx) -> None:
    made = [r for r in G.gen_hiz_under_track(ctx, 0) if isinstance(r, D.Defect)]
    assert len(made) == 4
    for d in made:
        out = D.run_defect(ctx, d, _RS)
        if D.is_control(d):
            assert not out.detected, d.label
        else:
            assert out.detected and out.measured == pytest.approx((d.intended_nm or 0) / 1e6, abs=0.002), (
                d.label
            )
