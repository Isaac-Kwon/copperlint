"""Second-wave defect generators on a committed routed board: labelled, deterministic, no file written."""

from __future__ import annotations

from pathlib import Path

import pytest

from copperlint.core.model import canonical_json
from copperlint.io.kicad_file.reader import load_board
from copperlint.pipeline import ROOT, board_facts, default_ruleset, load_intent
from copperlint.tools import defects as D

BOARD = ROOT / "fixtures" / "boards" / "n0183to2k"
M2_KINDS = (
    "via_in_pad",
    "plane_slot",
    "stub_branch",
    "diff_skew",
    "diff_uncoupled",
    "sym_skew",
    "neck_width",
    "tombstone_asym",
    "kelvin_merge",
    "esd_behind",
    "loop_far",
    "decap_loop",
    "part_cross",
    "courtyard_edge",
)


def _pcb() -> Path:
    return sorted(BOARD.glob("*.kicad_pcb"))[0]


@pytest.fixture(scope="module")
def ctx() -> D.BoardCtx:
    pcb = _pcb()
    read = load_board(pcb)
    facts = board_facts(pcb)
    rs = D.default_run_ruleset(default_ruleset()).with_param_overrides(list(D.RUN_PARAMS))
    intent = load_intent(None)
    base = D.lint_state(read.static, read.placement, read.routing, intent, facts, rs)
    c = D.BoardCtx(
        "n0183to2k", read.static, read.placement, read.routing, intent, facts, base,
        D.Limits.of(rs, intent, read.routing), "0",
    )  # fmt: skip
    c.ruleset = rs
    return c


def test_every_second_wave_kind_is_registered() -> None:
    for kind in M2_KINDS:
        assert kind in D.GENERATORS
        assert kind in D.RULE_OF_KIND


@pytest.mark.parametrize("kind", ["via_in_pad", "stub_branch", "neck_width", "courtyard_edge"])
def test_injection_fires_and_control_is_quiet(ctx: D.BoardCtx, kind: str) -> None:
    results = [r for v in range(3) for r in D.GENERATORS[kind](ctx, v)]
    made = [r for r in results if isinstance(r, D.Defect)]
    assert made, f"{kind}: every injection skipped on the committed board"
    for d in made:
        out = D.run_defect(ctx, d, ctx.ruleset)  # type: ignore[arg-type]
        if D.is_control(d):
            assert not out.detected, f"{d.label}: control fired"
        else:
            assert out.detected, f"{d.label}: missed ({out.detail})"


@pytest.mark.parametrize("kind", M2_KINDS)
def test_generation_is_deterministic_and_leaves_the_model_alone(ctx: D.BoardCtx, kind: str) -> None:
    before = (canonical_json(ctx.static), canonical_json(ctx.routing), canonical_json(ctx.placement))
    a = D.GENERATORS[kind](ctx, 0)
    b = D.GENERATORS[kind](ctx, 0)
    assert len(a) == len(b)
    for x, y in zip(a, b, strict=True):
        assert type(x) is type(y)
        if isinstance(x, D.Defect) and isinstance(y, D.Defect):
            assert canonical_json(x.routing) == canonical_json(y.routing)
            assert canonical_json(x.placement) == canonical_json(y.placement)
    assert before == (canonical_json(ctx.static), canonical_json(ctx.routing), canonical_json(ctx.placement))
