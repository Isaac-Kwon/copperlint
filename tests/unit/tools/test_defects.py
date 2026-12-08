# ruff: noqa: E501
"""Defect generators on a small synthetic board: each produces the labelled violation with the current rules."""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from copperlint.core.model import (
    BoardStatic,
    Footprint,
    Net,
    Outline,
    Pad,
    PadKind,
    PadShape,
    Placement,
    Polygon,
    Routing,
    StackUp,
    canonical_json,
)
from copperlint.intent.facts import extract_facts
from copperlint.pipeline import ROOT, default_ruleset
from copperlint.tools import defects as D

MM = 1_000_000


def _rect(hx: float, hy: float) -> Polygon:
    x, y = round(hx * MM), round(hy * MM)
    return Polygon(np.array([[-x, -y], [x, -y], [x, y], [-x, y]], dtype=np.int64))


def _pad(
    num: str, x: float, y: float, net: str | None, *, ptype: str | None = None, fn: str | None = None
) -> Pad:
    return Pad(
        num, PadKind.SMD, PadShape.RECT, (round(x * MM), round(y * MM)), 0, (400_000, 400_000), ("F.Cu",),
        net=net, pintype=ptype, pinfunction=fn,
    )  # fmt: skip


# ref, library id, value, courtyard half size, pads, height (mm) or None, position
_PARTS: list[tuple[str, str, str, tuple[float, float], list[Pad], float | None, tuple[float, float]]] = [
    ("U1", "Package_QFP:LQFP-32", "MCU", (2.2, 2.2),
     [_pad("1", -1.5, 0, "+3V3", ptype="power_in", fn="VDD"), _pad("2", 1.5, 0, "GND", ptype="power_in", fn="VSS"),
      _pad("3", 0, 1.5, "XI", ptype="input", fn="OSC_IN"), _pad("4", 0, -1.5, "XO", ptype="output", fn="OSC_OUT")],
     None, (30, 30)),
    ("C1", "Capacitor_SMD:C_0402", "100n", (0.8, 0.5), [_pad("1", -0.5, 0, "+3V3"), _pad("2", 0.5, 0, "GND")], None, (26.5, 30)),
    ("Y1", "Crystal:Crystal_SMD_3225-4Pin", "8MHz", (2.0, 1.0), [_pad("1", -1.1, 0, "XI"), _pad("2", 1.1, 0, "XO")], None, (34.5, 30)),
    ("C2", "Capacitor_SMD:C_0402", "12p", (0.5, 0.8), [_pad("1", 0, -0.5, "XI"), _pad("2", 0, 0.5, "GND")], None, (33.4, 32.2)),
    ("C3", "Capacitor_SMD:C_0402", "12p", (0.5, 0.8), [_pad("1", 0, 0.5, "XO"), _pad("2", 0, -0.5, "GND")], None, (35.6, 27.8)),
    ("J1", "Connector_PinHeader_2.54mm:PinHeader_1x02", "HDR", (2.0, 1.5), [_pad("1", -1, 0, "S1"), _pad("2", 1, 0, "S2")], 8.0, (60, 45)),
    ("R1", "Resistor_SMD:R_0603", "10k", (0.8, 0.5), [_pad("1", -0.5, 0, "S1"), _pad("2", 0.5, 0, "S3")], 0.5, (20, 45)),
    ("R2", "Resistor_SMD:R_0603", "10k", (0.8, 0.5), [_pad("1", -0.5, 0, "S2"), _pad("2", 0.5, 0, "S3")], 0.5, (20, 52)),
]  # fmt: skip


def synthetic() -> tuple[BoardStatic, Placement, Routing]:
    fps: list[Footprint] = []
    for i, (ref, lib, value, half, pads, height, _) in enumerate(_PARTS):
        fps.append(
            Footprint(
                ref=ref, fp_uuid=f"9b0f3e11-0000-4000-8000-{i:012d}", lib_id=lib,
                symbol_path=f"/5d1e7c2a-0000-4000-8000-{i:012d}", pads=tuple(pads),
                courtyard_mount=(_rect(*half),), fields=(("Value", value),),
                height=None if height is None else round(height * MM), attributes=("smd",),
            )
        )  # fmt: skip
    order = sorted(range(len(fps)), key=lambda i: fps[i].key)
    fps = [fps[i] for i in order]
    pos = [_PARTS[i][6] for i in order]
    nets = sorted({p.net for fp in fps for p in fp.pads if p.net})
    static = BoardStatic(tuple(fps), tuple(Net(n) for n in nets), StackUp((), 1_600_000))
    n = len(fps)
    placement = Placement(
        x=np.array([round(p[0] * MM) for p in pos], dtype=np.int64),
        y=np.array([round(p[1] * MM) for p in pos], dtype=np.int64),
        rot=np.zeros(n, dtype=np.int64),
        side=np.zeros(n, dtype=np.int8),
        locked=np.zeros(n, dtype=np.bool_),
        outline=Outline(
            Polygon(np.array([[0, 0], [80 * MM, 0], [80 * MM, 60 * MM], [0, 60 * MM]], dtype=np.int64))
        ),
    )
    return static, placement, Routing()


_RS = D.default_run_ruleset(default_ruleset()).with_param_overrides(["DFA-SPACE.height_term=true"])
_INTENT: dict[str, Any] = {"schema": "copperlint/intent@0", "attestations": []}


def make_ctx(seed: str = "0") -> D.BoardCtx:
    static, placement, routing = synthetic()
    facts = extract_facts(static, routing, _INTENT, {})
    base = D.lint_state(static, placement, routing, _INTENT, facts, _RS)
    return D.BoardCtx(
        "synthetic",
        static,
        placement,
        routing,
        _INTENT,
        facts,
        base,
        D.Limits.of(_RS, _INTENT, routing),
        seed,
    )


@pytest.fixture(scope="module")
def ctx() -> D.BoardCtx:
    return make_ctx()


def test_synthetic_baseline_is_clean(ctx: D.BoardCtx) -> None:
    assert ctx.baseline["violations"] == []


def _results(ctx: D.BoardCtx, kind: str, variant: int = 0) -> list[D.Result]:
    return D.GENERATORS[kind](ctx, variant)


def _run(ctx: D.BoardCtx, d: D.Defect) -> D.Outcome:
    return D.run_defect(ctx, d, _RS)


# Which other rules may react locally to the moved part on this board, and why.
_LOCAL_OK: dict[str, set[str]] = {
    "decap_far": set(),
    "crystal_far": set(),
    "loadcap_far": set(),
    "overlap": {"DFA-SPACE", "PROX-DECAP", "PROX-CRIT"},  # a part dropped on another is also too close to it
    "outline_out": {"PROX-DECAP", "PROX-CRIT"},  # moving a part towards the edge can move a decap or load cap
    "keepout": set(),
    "anchor_pos": {"PROX-DECAP", "PROX-CRIT", "DFA-SPACE", "HARD-OVERLAP", "HARD-OUTLINE"},
    "anchor_rot": {"PROX-DECAP", "PROX-CRIT", "DFA-SPACE", "HARD-OVERLAP", "HARD-OUTLINE"},
    "tall_short": set(),
    "flip_bottom": set(),
}


@pytest.mark.parametrize("kind", sorted(_LOCAL_OK))
def test_generator_produces_the_labelled_violation(ctx: D.BoardCtx, kind: str) -> None:
    results = _results(ctx, kind)
    assert results
    produced = 0
    for r in results:
        if isinstance(r, D.Skip):
            pytest.fail(f"{kind} skipped on the synthetic board: {r.reason}")
        out = _run(ctx, r)
        if D.is_control(r):
            assert not out.detected, f"{r.label}: control fired"
            continue
        produced += 1
        assert out.detected, f"{r.label}: not detected ({out.detail})"
        assert out.measured is not None and r.intended_nm is not None
        assert not [c for c in out.cross_talk if not c["local"]], f"{r.label}: cross-talk elsewhere"
        rules = {c["rule"] for c in out.cross_talk}
        assert rules <= _LOCAL_OK[kind], f"{r.label}: unexpected cross-talk {sorted(rules - _LOCAL_OK[kind])}"
    assert produced


@pytest.mark.parametrize("kind", ["decap_far", "crystal_far", "loadcap_far", "anchor_pos"])
def test_control_is_quiet_and_sweep_is_ordered(ctx: D.BoardCtx, kind: str) -> None:
    results = [r for r in _results(ctx, kind) if isinstance(r, D.Defect)]
    assert any(D.is_control(r) for r in results)
    real = [r for r in results if not D.is_control(r)]
    assert [r.factor for r in real] == sorted(r.factor or 0 for r in real)
    sev = [_run(ctx, r).severity for r in real]
    assert all(s is not None for s in sev)
    assert sev == sorted(sev)  # type: ignore[type-var]
    assert len(set(sev)) == len(sev)


def test_magnitudes_follow_the_rule_parameters(ctx: D.BoardCtx) -> None:
    """Changing a threshold through the ruleset moves the injected distances and the control stays below."""
    rs = _RS.with_param_overrides(["PROX-DECAP.max_distance_mm=5"])
    limits = D.Limits.of(rs, _INTENT, ctx.routing)
    assert limits.get("PROX-DECAP", "max_distance_mm") == 5
    ctx2 = D.BoardCtx(
        ctx.name,
        ctx.static,
        ctx.placement,
        ctx.routing,
        ctx.intent,
        ctx.facts,
        ctx.baseline,
        limits,
        ctx.seed,
    )
    res = [r for r in D.gen_decap_far(ctx2, 0) if isinstance(r, D.Defect)]
    by = {r.magnitude: r for r in res}
    assert by["1.1x"].limit_nm == 5 * MM
    assert abs((by["1.1x"].intended_nm or 0) - 5_500_000) <= 15_000
    assert abs((by["reach"].intended_nm or 0) - 0.97 * 6 * MM) <= 60_000  # stays inside reach_mm
    out = D.lint_state(by["1.1x"].static, by["1.1x"].placement, ctx.routing, _INTENT, ctx.facts, rs)
    assert any(v["rule"] == "PROX-DECAP" for v in out["violations"])


def test_decap_far_label_and_distance(ctx: D.BoardCtx) -> None:
    r = next(r for r in _results(ctx, "decap_far") if isinstance(r, D.Defect) and r.magnitude == "mid")
    assert r.rule == "PROX-DECAP" and r.tier == "SOFT" and r.refs == ("C1",)
    assert abs((r.intended_nm or 0) - round((r.limit_nm or 0) * (r.factor or 0))) <= 15_000
    out = _run(ctx, r)
    assert out.measured is not None and abs(out.measured - nm_mm(r.intended_nm or 0)) < 0.02


def nm_mm(nm: int) -> float:
    return nm / MM


def test_overlap_depth_is_close_to_the_label(ctx: D.BoardCtx) -> None:
    min_pen = ctx.limits.mm("HARD-OVERLAP", "min_penetration_mm") or 0
    for r in _results(ctx, "overlap"):
        assert isinstance(r, D.Defect)
        assert r.tier == "HARD" and len(r.refs) == 2
        want = round(min_pen * r.factor) if r.factor else round(float(r.magnitude.removesuffix("mm")) * MM)
        assert abs((r.intended_nm or 0) - want) <= 0.06 * want + 5_000


def test_keepout_adds_an_area_and_keeps_the_part(ctx: D.BoardCtx) -> None:
    r = next(r for r in _results(ctx, "keepout") if isinstance(r, D.Defect))
    assert len(r.static.rule_areas) == len(ctx.static.rule_areas) + 1
    assert canonical_json(r.placement) == canonical_json(ctx.placement)
    assert "footprints" in r.static.rule_areas[-1].forbids


def test_anchor_intent_is_valid_against_the_schema(ctx: D.BoardCtx) -> None:
    schema = json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    for kind in ("anchor_pos", "anchor_rot"):
        for r in _results(ctx, kind):
            assert isinstance(r, D.Defect)
            doc = dict(r.intent)
            doc.setdefault("project", {"name": "defect"})
            assert not list(validator.iter_errors(doc)), list(validator.iter_errors(doc))[:2]
            assert doc["anchors"][-1]["status"] == "approved"


def test_tall_short_uses_the_rules_required_gap(ctx: D.BoardCtx) -> None:
    results = [r for r in _results(ctx, "tall_short") if isinstance(r, D.Defect)]
    assert len(results) == 3
    for r in results:
        k = float(ctx.limits.get("DFA-SPACE", "k"))
        base = ctx.limits.mm("DFA-SPACE", "gap_mm") or 0
        assert r.limit_nm == max(base, round(7.5 * MM * k))  # height difference 8.0 - 0.5 mm
        assert r.limit_nm and r.intended_nm and r.intended_nm < r.limit_nm
        assert abs(r.intended_nm - round(r.limit_nm * (r.factor or 0))) <= max(5_000, r.intended_nm // 50)


def test_flip_bottom_skips_double_sided_boards(ctx: D.BoardCtx) -> None:
    rows = [i for i in range(ctx.placement.n)]
    side = ctx.placement.side.copy()
    side[rows[: len(rows) // 2]] = 1
    two = D.BoardCtx(
        "two", ctx.static, Placement(ctx.placement.x, ctx.placement.y, ctx.placement.rot, side, ctx.placement.locked, ctx.placement.outline),
        ctx.routing, ctx.intent, ctx.facts, ctx.baseline, ctx.limits,
    )  # fmt: skip
    res = D.gen_flip_bottom(two, 0)
    assert len(res) == 1 and isinstance(res[0], D.Skip) and "single-sided" in res[0].reason


def test_locked_parts_are_never_moved(ctx: D.BoardCtx) -> None:
    locked = np.ones(ctx.placement.n, dtype=np.bool_)
    p = ctx.placement
    ctx2 = D.BoardCtx(
        "locked", ctx.static, Placement(p.x, p.y, p.rot, p.side, locked, p.outline), ctx.routing, ctx.intent,
        ctx.facts, ctx.baseline, ctx.limits,
    )  # fmt: skip
    for kind in sorted(D.GENERATORS):
        for r in D.GENERATORS[kind](ctx2, 0):
            if isinstance(r, D.Defect):
                assert canonical_json(r.placement) == canonical_json(ctx2.placement), kind


def test_generation_is_deterministic_per_seed() -> None:
    def digest(seed: str) -> list[tuple[str, str]]:
        c = make_ctx(seed)
        out: list[tuple[str, str]] = []
        for r in D.generate(c, variants=2):
            if isinstance(r, D.Defect):
                out.append(
                    (
                        r.label,
                        canonical_json({"p": r.placement, "s": r.static}).hex()[:64] + str(r.intended_nm),
                    )
                )
            else:
                out.append((f"{r.kind}#{r.variant}@{r.magnitude}", r.reason))
        return out

    a, b = digest("7"), digest("7")
    assert a == b and a
    assert digest("8") != a  # another seed picks other targets or directions


def test_summarise_counts_and_recall() -> None:
    recs = [
        {"kind": "k", "rule": "R", "magnitude": "1x", "status": "detected"},
        {"kind": "k", "rule": "R", "magnitude": "1x", "status": "missed"},
        {"kind": "k", "rule": "R", "magnitude": "1x", "status": "skipped"},
        {"kind": "k", "rule": "R", "magnitude": "2x", "status": "detected"},
    ]
    rows = D.summarise(recs)
    assert rows[0]["recall"] == 0.5 and rows[0]["skipped"] == 1 and rows[1]["recall"] == 1.0
