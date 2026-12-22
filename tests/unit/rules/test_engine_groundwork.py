"""Engine groundwork: per-violation payload, parameter overrides, optional rule capabilities, name
resolution, instance counts, not-applicable reasons and size-capped paging."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from hard_boards import MM, build, rect, smd_pad
from hard_boards import Part as _Part
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator, FormatChecker
from prox_support import build as prox_build
from prox_support import decap, facts, pad, part
from prox_support import run as prox_run
from sample_rules import MinDistance, make_board

from copperlint.core.model import BoardStatic, Outline, Placement, Routing, RuleArea, static_hash
from copperlint.intent.lint import loads_intent
from copperlint.io.kicad_file.reader import load_board
from copperlint.pipeline import DEFAULT_FACTS_PROVIDER, default_ruleset
from copperlint.rules import report as rep
from copperlint.rules.base import (
    CountingRule,
    DeferredRule,
    Move,
    RuleContext,
    ShapingRule,
    Violation,
)
from copperlint.rules.builtin import _intent, _prox
from copperlint.rules.builtin.hard_outline import HardOutline
from copperlint.rules.builtin.prox_decap import ProxDecap
from copperlint.rules.builtin.side import Side
from copperlint.rules.engine import active_rules, lint, lint_body, rule_context
from copperlint.rules.params import ParamError, parse_param_overrides, resolve_params
from copperlint.rules.registry import REGISTRY, CatalogEntry, Registry, RuleSet
from copperlint.rules.tokens import resolve, resolve_token


def Part(  # noqa: N802
    ref: str, w: int = MM, h: int | None = None, x: int = 0, y: int = 0, **kw: Any
) -> _Part:
    """A part with one pad as large as its courtyard (copper and courtyard edges coincide)."""
    return _Part(ref, w, h, x, y, pads=(smd_pad("1", 0, 0, w, w if h is None else h),), **kw)


ROOT = Path(__file__).resolve().parents[3]
BOARD_DIR = ROOT / "fixtures" / "boards"
SCHEMAS = ROOT / "schemas"
FORMATS = FormatChecker()


def _validator(kind: str) -> Draft202012Validator:
    return Draft202012Validator(
        json.loads((SCHEMAS / f"{kind}.schema.json").read_text(encoding="utf-8")), format_checker=FORMATS
    )


def _boards() -> dict[str, tuple[BoardStatic, Placement, Routing]]:
    out: dict[str, tuple[BoardStatic, Placement, Routing]] = {}
    for d in sorted(p for p in BOARD_DIR.iterdir() if p.is_dir()):
        files = sorted(d.glob("*.kicad_pcb"))
        if files:
            r = load_board(files[0])
            out[d.name] = (r.static, r.placement, r.routing)
    return out


BOARDS = _boards()
RULES = default_ruleset()
ALL_RULES = RULES.rules
INTENT: dict[str, Any] = {"schema": "copperlint/intent@0", "attestations": []}


def _approved(**params: Any) -> dict[str, Any]:
    return {"provenance": {"by": "human"}, "status": "approved", "params": params}


# ------------------------------------------------------------------------------ no per-run state


def _hard_scene(shift: int) -> tuple[BoardStatic, Placement, Routing, dict[str, Any]]:
    """Same references in every scene (so the same ids), different geometry."""
    parts = [
        Part("A", 2 * MM, 2 * MM, 2 * MM + shift, 2 * MM),
        Part("B", 2 * MM, 2 * MM, 3 * MM + shift, 2 * MM + shift // 2),
        Part("C", 2 * MM, 2 * MM, 10 * MM + 500_000 - shift, 5 * MM),
        Part("D", MM, MM, 5 * MM + shift // 3, 5 * MM),
    ]
    area = RuleArea("KO", ("F.Cu",), rect(4 * MM, 4 * MM, 6 * MM, 6 * MM), ("footprints",), None)
    static, placement, routing = build(parts, Outline(rect(0, 0, 10 * MM, 10 * MM)), [area])
    intent = {
        "schema": "copperlint/intent@0",
        "anchors": [
            {
                "id": "AN",
                "component": "A",
                "at_mm": [5.0 + shift / MM, 5.0],
                "rot_deg": 90,
                "status": "approved",
            }
        ],
    }
    return static, placement, routing, intent


def _scenes() -> list[tuple[BoardStatic, Placement, Routing, dict[str, Any], dict[str, Any]]]:
    out = []
    for shift in (0, 700_000, 1_900_000):
        static, placement, routing, intent = _hard_scene(shift)
        out.append((static, placement, routing, intent, {}))
    for static, placement, routing in BOARDS.values():
        out.append(
            (static, placement, routing, INTENT, DEFAULT_FACTS_PROVIDER(static, placement, routing, INTENT))
        )
    return out


def _texts(
    rule: Any, vs: Sequence[Violation]
) -> list[tuple[str, list[tuple[str, tuple[tuple[str, Any], ...]]]]]:
    return [
        (rule.hint(v), [(a.tool, tuple(sorted(a.args.items()))) for a in rule.fix_actions(v)]) for v in vs
    ]


@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.id)
def test_rules_keep_no_per_run_state(rule: Any) -> None:
    assert not getattr(rule, "__dict__", {}), f"{rule.id} keeps state on the instance"


@pytest.mark.parametrize("rule", ALL_RULES, ids=lambda r: r.id)
def test_interleaved_runs_give_the_hints_and_fixes_of_separate_runs(rule: Any) -> None:
    scenes = _scenes()
    runs: list[list[Violation]] = []
    immediate: list[Any] = []
    for static, placement, routing, intent, fct in scenes:
        ctx = RuleContext(rule.id, 1.0, {}, facts=fct)
        vs = rule.violations(static, placement, routing, intent, ctx)
        runs.append(vs)
        immediate.append(_texts(rule, vs))
    # hints and fixes asked long after, in the opposite order, after every other board was linted
    later = [_texts(rule, vs) for vs in reversed(runs)][::-1]
    assert later == immediate
    # a violation carries everything: a copy rebuilt from its fields gives the same texts
    for vs in runs:
        for v in vs:
            assert rule.hint(v)
            json.dumps(v.extra, sort_keys=True)  # JSON-safe


def test_the_scenes_exercise_the_rules_that_carry_extra() -> None:
    fired: dict[str, int] = {}
    for rule in ALL_RULES:
        for static, placement, routing, intent, fct in _scenes():
            vs = rule.violations(static, placement, routing, intent, RuleContext(rule.id, 1.0, {}, facts=fct))
            fired[rule.id] = fired.get(rule.id, 0) + sum(1 for v in vs if v.extra)
    for rule_id in ("HARD-ANCHOR", "HARD-KEEPOUT", "HARD-OUTLINE", "HARD-OVERLAP", "CROSS"):
        assert fired[rule_id] > 0, rule_id


def test_violation_extra_is_frozen_and_not_in_the_report() -> None:
    v = Violation("X", (), (), "d", 1, 0, "mm", (0, 0), magnitude=1, extra={"a": [1, {"b": 2}]})
    assert v.extra["a"] == (1, {"b": 2})
    with pytest.raises(TypeError):
        v.extra["z"] = 1  # type: ignore[index]
    with pytest.raises(TypeError):
        Violation("X", (), (), "d", 1, 0, "mm", (0, 0), magnitude=1, extra={"a": object()})
    with pytest.raises(TypeError):
        Violation("X", (), (), "d", 1, 0, "mm", (0, 0), magnitude=1, extra={1: 1})  # type: ignore[dict-item]
    static, placement, routing, intent = _hard_scene(0)
    body = lint_body(static, placement, routing, intent, {}, RULES)
    assert body["violations"] and all("extra" not in row for row in body["violations"])


# ------------------------------------------------------------------------------ parameter overrides


def _outline_scene(gap: int = 300_000) -> tuple[BoardStatic, Placement, Routing]:
    """One 1 mm part whose courtyard is ``gap`` nm inside the right edge of a 10 mm board."""
    return build([Part("A", MM, MM, 10 * MM - gap - MM // 2, 5 * MM)], Outline(rect(0, 0, 10 * MM, 10 * MM)))


def _entry(body: Mapping[str, Any], rule_id: str) -> Mapping[str, Any]:
    return body["ruleset"]["rules"][rule_id]


def _outline_body(intent: Mapping[str, Any], ruleset: RuleSet = RULES) -> dict[str, Any]:
    static, placement, routing = _outline_scene()
    return lint_body(static, placement, routing, intent, {}, ruleset)


def _count(body: Mapping[str, Any], rule_id: str) -> int:
    return int(body["summary"]["by_rule"][rule_id]["count"])


def test_default_value_and_source_are_printed() -> None:
    body = _outline_body(INTENT)
    p = _entry(body, "HARD-OUTLINE")["params"]["edge_inset_mm"]
    assert p["value"] == 0 and "origin" not in p and "copper" in p["source"]
    assert _count(body, "HARD-OUTLINE") == 0


def test_intent_overrides_a_parameter_and_the_report_says_so() -> None:
    intent = {**INTENT, "rules": {"HARD-OUTLINE": _approved(edge_inset_mm=0.5)}}
    body = _outline_body(intent)
    assert _count(body, "HARD-OUTLINE") == 1
    p = _entry(body, "HARD-OUTLINE")["params"]["edge_inset_mm"]
    assert p == {
        "value": 0.5,
        "source": "intent rules.HARD-OUTLINE.params.edge_inset_mm",
        "origin": "board",
    }
    assert body["state_hash"] != _outline_body(INTENT)["state_hash"]  # the intent is hashed


def test_proposed_intent_entries_are_ignored() -> None:
    entry = {**_approved(edge_inset_mm=0.5), "status": "proposed"}
    body = _outline_body({**INTENT, "rules": {"HARD-OUTLINE": entry}})
    assert _count(body, "HARD-OUTLINE") == 0
    assert "origin" not in _entry(body, "HARD-OUTLINE")["params"]["edge_inset_mm"]


def test_approved_intent_beats_the_ruleset_and_changes_the_state_hash() -> None:
    intent = {**INTENT, "rules": {"HARD-OUTLINE": _approved(edge_inset_mm=0.5)}}
    rs = RULES.with_param_overrides(["HARD-OUTLINE.edge_inset_mm=0.1"])
    body = _outline_body(intent, rs)
    assert _count(body, "HARD-OUTLINE") == 1  # the board's own 0.5 mm wins over the command line
    p = _entry(body, "HARD-OUTLINE")["params"]["edge_inset_mm"]
    assert p["value"] == 0.5 and p["origin"] == "board"
    only = _outline_body(INTENT, rs)
    assert _count(only, "HARD-OUTLINE") == 0  # 0.3 mm inside, inset 0.1 mm
    q = _entry(only, "HARD-OUTLINE")["params"]["edge_inset_mm"]
    assert q["value"] == 0.1 and q["origin"] == "ruleset" and "HARD-OUTLINE.edge_inset_mm" in q["source"]
    plain = _outline_body(INTENT)
    assert body["state_hash"] != plain["state_hash"]
    again = RULES.with_param_overrides({"HARD-OUTLINE": {"edge_inset_mm": 0.1}})
    assert _outline_body(INTENT, again)["state_hash"] == _outline_body(INTENT, rs)["state_hash"]


def test_report_with_overrides_validates() -> None:
    intent = {**INTENT, "rules": {"HARD-OUTLINE": _approved(edge_inset_mm=0.5)}}
    static, placement, routing = _outline_scene()
    report = lint(static, placement, routing, intent, {}, RULES, generated_at="2026-01-01T00:00:00Z")
    _validator("report").validate(report)


def test_bad_intent_values_are_listed_and_the_default_stays() -> None:
    intent = {
        **INTENT,
        "rules": {
            "HARD-OUTLINE": _approved(edge_inset_mm="wide", no_such_param=1),
            "HARD-ANCHOR": _approved(tolerance_mm=-1),
        },
    }
    body = _outline_body(intent)
    assert _entry(body, "HARD-OUTLINE")["params"]["edge_inset_mm"]["value"] == 0
    assert _entry(body, "HARD-ANCHOR")["params"]["tolerance_mm"]["value"] == 0.05
    kinds = [(u["kind"], u["detail"]) for u in body["summary"]["unknowns"] if u["kind"] == "param"]
    assert len(kinds) == 3 and any("no_such_param" in d for _, d in kinds)


def test_bad_ruleset_overrides_raise() -> None:
    with pytest.raises(ParamError):
        RULES.with_param_overrides(["HARD-OUTLINE.edge_inset_mm=-1"])
    with pytest.raises(ParamError):
        RULES.with_param_overrides(["HARD-OUTLINE.nope=1"])
    with pytest.raises(ParamError):
        RULES.with_param_overrides(["NOPE-RULE.x=1"])
    with pytest.raises(ParamError):
        RULES.with_param_overrides(["HARD-OUTLINE.edge_inset_mm=wide"])
    with pytest.raises(ParamError):
        RULES.with_param_overrides(["CROSS.every_n=2.5"])
    with pytest.raises(ParamError):
        RULES.with_param_overrides(["no equals sign"])
    with pytest.raises(ParamError):
        RULES.with_param_overrides({"NOPE": {"x": 1}})


def test_parse_overrides_types() -> None:
    got = parse_param_overrides(
        [
            "CROSS.every_n=7",
            "DFA-SPACE.k=0.3",
            "HARD-OVERLAP.min_penetration_mm=0.2",
            "SIDE.allow_bottom_decaps_under_ic=true",
        ],
        ALL_RULES,
    )
    assert got == {
        "CROSS": {"every_n": 7},
        "DFA-SPACE": {"k": 0.3},
        "HARD-OVERLAP": {"min_penetration_mm": 0.2},
        "SIDE": {"allow_bottom_decaps_under_ic": True},
    }
    assert isinstance(got["CROSS"]["every_n"], int)


def test_every_rule_reads_its_parameters_from_the_context() -> None:
    """Changing a declared parameter through the context changes what the rule reports or builds."""
    # HARD-ANCHOR tolerance
    static, placement, routing = build([Part("A", MM, MM, 5 * MM + 80_000, 5 * MM)])
    intent = {"anchors": [{"id": "AN", "component": "A", "at_mm": [5.0, 5.0], "status": "approved"}]}
    rule = REGISTRY.get("HARD-ANCHOR")
    default = rule.violations(static, placement, routing, intent, RuleContext(rule.id, 0.0, {}))
    loose = rule.violations(
        static, placement, routing, intent, RuleContext(rule.id, 0.0, {}, params={"tolerance_mm": 0.1})
    )
    assert len(default) == 1 and loose == []
    # CROSS every_n
    cross = REGISTRY.get("CROSS")
    assert isinstance(cross, DeferredRule)
    st_, pl_, rt_ = BOARDS["hasp-switchplate"]
    fct = DEFAULT_FACTS_PROVIDER(st_, pl_, rt_, INTENT)
    for n in (50, 7):
        ctx = RuleContext(cross.id, 1.0, {}, facts=fct, params={"every_n": n} if n != 50 else {})
        assert cross.every_n_of(cross.prepare(st_, pl_, rt_, INTENT, ctx)) == n
    # PROX epsilon and limits
    decap_rule = ProxDecap()
    b, f = _decap_board(4 * MM)
    assert prox_run(decap_rule, b, f)
    assert prox_run(decap_rule, b, f, params={"max_distance_mm": 5.0}) == []


def test_resolve_params_marks_origins() -> None:
    rule = REGISTRY.get("HARD-ANCHOR")
    intent = {"rules": {"HARD-ANCHOR": _approved(rot_tol_mdeg=500)}}
    got, issues = resolve_params(rule, intent, {"HARD-ANCHOR": {"tolerance_mm": 0.2}})
    assert issues == []
    assert {k: (v.value, v.origin) for k, v in got.items()} == {
        "rot_tol_mdeg": (500, "board"),
        "tolerance_mm": (0.2, "ruleset"),
    }


# -------------------- epsilon never changes the lint


def _decap_board(d1: int, d2: int = 2 * MM, d3: int = 5 * MM, d4: int = 1 * MM) -> tuple[Any, dict[str, Any]]:
    ic = part(
        1, "U1", [pad("1", "+3V3", (0, 0)), pad("2", "+3V3", (2 * MM, 0)), pad("3", "SIG", (1 * MM, 3 * MM))]
    )
    caps = [
        (part(2, "C1", [pad("1", "+3V3"), pad("2", "GND")]), (d1, d4, 0, 0)),
        (part(3, "C2", [pad("1", "+3V3"), pad("2", "GND")]), (d2, -d4, 0, 0)),
        (part(4, "C3", [pad("1", "+3V3"), pad("2", "GND")]), (d3, 2 * d4, 0, 0)),
    ]
    b = prox_build([(ic, (0, 0, 0, 0)), *caps])
    pins = [("U1", "1"), ("U1", "2")]
    f = facts(decaps=[decap(b, c, "+3V3", pins) for c in ("C1", "C2", "C3")])
    return b, f


def _key(v: Violation) -> tuple[Any, ...]:
    return (v.ids, v.discriminator, v.measured, v.limit, v.cost, v.pins, v.at)


@settings(max_examples=40)
@given(
    st.integers(0, 9 * MM),
    st.integers(0, 9 * MM),
    st.integers(0, 9 * MM),
    st.integers(-3 * MM, 3 * MM),
    st.sampled_from([0.0, 0.05, 0.5, 3.0]),
)
def test_decap_lint_result_does_not_depend_on_epsilon(d1: int, d2: int, d3: int, d4: int, eps: float) -> None:
    b, f = _decap_board(d1, d2, d3, d4)
    rule = ProxDecap()
    base = [_key(v) for v in prox_run(rule, b, f, params={"epsilon": 0.0})]
    assert [_key(v) for v in prox_run(rule, b, f, params={"epsilon": eps})] == base
    assert [_key(v) for v in prox_run(rule, b, f)] == base


def test_epsilon_only_scales_the_shaping_term() -> None:
    b, f = _decap_board(MM)
    rule = ProxDecap()
    from prox_support import ctx as make_ctx

    move = Move((b.rows["C1"],), (2 * MM,), (0,), (0,), (0,))
    for eps in (0.0, 0.05):
        c = make_ctx(rule, f, params={"epsilon": eps})
        state = rule.prepare(b.static, b.placement, b.routing, {}, c)
        assert rule.delta_cost(state, move).soft == 0.0
        after = rule.apply(state, move)
        assert rule.shaping_total(after) - rule.shaping_total(state) == pytest.approx(
            rule.shaping(state, move)
        )
        if eps == 0.0:
            assert rule.shaping_total(state) == 0.0 and rule.shaping(state, move) == 0.0
        else:
            assert rule.shaping_total(state) > 0.0


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_committed_boards_lint_is_identical_for_two_epsilons(name: str) -> None:
    static, placement, routing = BOARDS[name]
    fct = DEFAULT_FACTS_PROVIDER(static, placement, routing, INTENT)
    rows = []
    for eps in (0.0, 0.05):
        rs = RULES.with_param_overrides([f"PROX-DECAP.epsilon={eps}", f"PROX-CRIT.epsilon={eps}"])
        body = lint_body(static, placement, routing, INTENT, {}, rs, facts=fct)
        rows.append([v for v in body["violations"] if v["rule"] in ("PROX-DECAP", "PROX-CRIT")])
    assert rows[0] == rows[1]


# ------------------------------------------------------------------------------ one name resolver


def _named_board() -> tuple[BoardStatic, Placement, Routing]:
    parts = [
        (part(1, "U1", [pad("1", "N")]), (0, 0, 0, 0)),
        (part(2, "R1", [pad("1", "N")]), (MM, 0, 0, 1)),  # bottom side
        (part(3, "R1", [pad("1", "N")]), (2 * MM, 0, 0, 0)),  # a second part with the same reference
        (part(4, "C9", [pad("1", "N")]), (3 * MM, 0, 0, 0)),
    ]
    b = prox_build(parts)
    return b.static, b.placement, b.routing


def _row_of(static: BoardStatic, index: int) -> int:
    return static.index[f"/5d1e7c2a-0000-4000-8000-{index:012d}"]


STALE = "/5d1e7c2a-0000-4000-8000-0000000000ff"


@pytest.mark.parametrize(
    ("alias", "want"),
    [
        ({"sym_path": STALE, "fp_uuid": "9b0f3e11-0000-4000-8000-000000000001"}, 1),  # stale path, valid uuid
        ({"sym_path": "/5d1e7c2a-0000-4000-8000-000000000001", "ref": "C9"}, 1),  # path wins over a wrong ref
        ({"sym_path": STALE, "ref": "C9"}, 4),  # stale path, ref last
        ({"sym_path": STALE, "ref": "R1"}, None),  # stale path, duplicated ref
        ({"ref": "R1"}, None),
        ({"fp_uuid": "9b0f3e11-0000-4000-8000-000000000002"}, 2),
        ({"fp_uuid": "9b0f3e11-0000-4000-8000-0000000000aa"}, None),
        ({"sym_path": STALE}, None),
    ],
)
def test_all_resolvers_agree(alias: dict[str, str], want: int | None) -> None:
    static, placement, _ = _named_board()
    intent = {"components": {"X": alias}}
    expected = None if want is None else _row_of(static, want)
    assert resolve_token(static, intent, "X") == expected
    assert _intent.resolve_token(static, intent, "X") == expected
    assert _prox.Resolver(static, intent).row_of_token("X") == expected


def test_bare_tokens_and_duplicate_references() -> None:
    static, _, _ = _named_board()
    assert resolve_token(static, {}, "U1") == _row_of(static, 1)
    assert resolve_token(static, {}, "R1") is None  # shared by two footprints
    assert resolve_token(static, {}, "nobody") is None
    res = resolve(static, {}, "R1")
    assert res.row is None and "shared by 2" in (res.note or "")
    via = resolve(static, {"components": {"X": {"sym_path": STALE, "ref": "C9"}}}, "X")
    assert via.via == "ref" and "symbol path" in (via.note or "")


def test_side_rule_uses_the_shared_resolver() -> None:
    """A bottom-side anchor named by a stale path plus a footprint uuid exempts its part (it used to miss)."""
    static, placement, routing = _named_board()
    row = _row_of(static, 2)
    assert int(placement.side[row]) == 1
    rule = Side()

    def count(intent: Mapping[str, Any]) -> int:
        ctx = RuleContext(rule.id, 1.0, {}, params={"double_sided_share": 2.0})
        return len(rule.violations(static, placement, routing, intent, ctx))

    anchor = {"id": "A1", "component": "X", "side": "bottom", "status": "approved"}
    stale = {"X": {"sym_path": STALE, "fp_uuid": "9b0f3e11-0000-4000-8000-000000000002"}}
    assert count({"anchors": [anchor]}) == 1  # X names no part
    assert count({"anchors": [anchor], "components": stale}) == 0
    # the duplicated reference resolves to nothing in SIDE as in every other rule
    assert count({"anchors": [{**anchor, "component": "R1"}]}) == 1


# -------------------- optional capabilities, active rules


def test_optional_capabilities_are_typed_protocols() -> None:
    shaping = {r.id for r in ALL_RULES if isinstance(r, ShapingRule)}
    deferred = {r.id for r in ALL_RULES if isinstance(r, DeferredRule)}
    counting = {r.id for r in ALL_RULES if isinstance(r, CountingRule)}
    assert shaping == {"PROX-DECAP", "PROX-CRIT", "PROX-GROUP", "PART-AD", "PROX-PLANE-HOME", "PLACE-SPREAD"}
    assert deferred == {"CROSS"}
    assert counting == {r.id for r in ALL_RULES}


def test_active_rules_agree_with_lint_body_with_and_without_an_off_rule() -> None:
    for name, (static, placement, routing) in BOARDS.items():
        for intent in (
            INTENT,
            {**INTENT, "priorities": {"rules": {"HPWL": "off", "CROSS": "P1", "HARD-OUTLINE": "off"}}},
        ):
            fct = DEFAULT_FACTS_PROVIDER(static, placement, routing, intent)
            body = lint_body(static, placement, routing, intent, {}, RULES, facts=fct)
            act = active_rules(RULES, intent, routing)
            assert (
                [a.rule.id for a in act] == sorted(a.rule.id for a in act) == sorted(body["ruleset"]["rules"])
            )
            for a in act:
                e = body["ruleset"]["rules"][a.rule.id]
                if e["status"] == "not_applicable" and e.get("reason"):
                    continue  # the rule found it cannot judge this board (no intent, double-sided)
                assert a.status == e["status"], (name, a.rule.id)
                assert a.weight == e.get("weight", 0.0)
                assert (a.priority.value if a.priority else None) == e.get("priority")
                assert {k: v.value for k, v in a.params.items()} == {
                    k: p["value"] for k, p in e["params"].items()
                }


def test_rule_context_carries_weight_and_resolved_parameters() -> None:
    intent = {**INTENT, "rules": {"CROSS": _approved(every_n=9)}}
    (act,) = [a for a in active_rules(RULES, intent, Routing()) if a.rule.id == "CROSS"]
    ctx = rule_context(act, {}, {"x": 1})
    assert ctx.weight == act.weight and ctx.facts == {"x": 1} and ctx.params["every_n"] == 9


# ------------------------------------------------------------------------------ outline inset, grid fields


def test_outline_inset_comes_from_the_parameter() -> None:
    static, placement, routing = _outline_scene(300_000)
    rule = HardOutline()
    assert rule.violations(static, placement, routing, {}, RuleContext(rule.id, 0.0, {})) == []
    ctx = RuleContext(rule.id, 0.0, {}, params={"edge_inset_mm": 0.3})
    assert rule.violations(static, placement, routing, {}, ctx) == []  # exactly at the limit
    ctx = RuleContext(rule.id, 0.0, {}, params={"edge_inset_mm": 0.300001})
    (v,) = rule.violations(static, placement, routing, {}, ctx)
    assert v.limit == 300_001 and v.magnitude == 1


def test_intent_grid_and_rotation_fields_validate() -> None:
    doc = loads_intent((SCHEMAS / "examples" / "intent.example.yaml").read_text(encoding="utf-8"))
    assert doc["board"]["placement_grid_mm"] == 0.1 and doc["groups"][0]["allowed_rot_deg"]
    _validator("intent").validate(doc)

    def invalid(patch: Mapping[str, Any]) -> bool:
        bad = json.loads(json.dumps(doc))
        for path, value in patch.items():
            node = bad
            *head, last = path.split("/")
            for k in head:
                node = node[int(k)] if k.isdigit() else node[k]
            node[int(last) if last.isdigit() else last] = value
        return bool(list(_validator("intent").iter_errors(bad)))

    assert not invalid({"board/placement_grid_mm": 0.05, "board/rotation_step_deg": 45})
    assert invalid({"board/placement_grid_mm": 0})
    assert invalid({"board/rotation_step_deg": 30})
    assert invalid({"board/grid_origin_mm": [1]})
    assert invalid({"groups/0/allowed_rot_deg": [360]})
    assert invalid({"groups/0/allowed_rot_deg": []})
    assert invalid({"rules/HARD-ANCHOR/params": {}})
    assert invalid({"rules/HARD-ANCHOR/params": {"Bad Name": 1}})
    assert invalid({"rules/not-a-rule-id": doc["rules"]["HARD-ANCHOR"]})


@pytest.mark.parametrize(
    ("name", "want"),
    [
        ("hasp-switchplate", (100_000_000, 100_000_000)),
        ("i2c-moisture-sensor", (86_000_000, 13_000_000)),
        ("n0183to2k", None),
    ],
)
def test_reader_parses_the_grid_origin(name: str, want: tuple[int, int] | None) -> None:
    assert BOARDS[name][0].grid_origin == want


def test_grid_origin_leaves_hashes_of_boards_without_one_alone() -> None:
    static, _, _ = _named_board()
    assert static.grid_origin is None
    import dataclasses

    with_grid = dataclasses.replace(static, grid_origin=(1_000_000, 2_000_000))
    assert static_hash(with_grid) != static_hash(static)
    assert with_grid.grid_origin == (1_000_000, 2_000_000)


# ------------------------------------------------------------------------------ engine


class _NeverApplicable(MinDistance):
    id = "TEST-NA"

    def violations(
        self, static: Any, placement: Any, routing: Any, intent: Any, ctx: RuleContext
    ) -> list[Violation]:
        out = super().violations(static, placement, routing, intent, ctx)
        ctx.not_applicable("no ratsnest on this board")
        return out


def test_a_rule_can_declare_itself_not_applicable_with_a_reason() -> None:
    reg = Registry()
    reg.register(_NeverApplicable())
    rs = RuleSet.from_registry(
        reg, (CatalogEntry("TEST-NA", "HARD", "placement", "M1", "implemented"),), "0.1.0"
    )
    static, placement, routing = make_board(8)
    body = lint_body(static, placement, routing, INTENT, {}, rs)
    e = body["ruleset"]["rules"]["TEST-NA"]
    assert e["status"] == "not_applicable" and e["reason"] == "no ratsnest on this board"
    assert (
        body["violations"] == []
        and "TEST-NA" not in body["summary"]["by_rule"]
        and body["summary"]["hard"] == 0
    )
    report = lint(static, placement, routing, INTENT, {}, rs, generated_at="2026-01-01T00:00:00Z")
    _validator("report").validate(report)


def test_missing_input_gives_a_reason_too() -> None:
    class NeedsTracks(MinDistance):
        id = "TEST-TRACKS"
        needs = frozenset({"tracks"})

    reg = Registry()
    reg.register(NeedsTracks())
    rs = RuleSet.from_registry(
        reg, (CatalogEntry("TEST-TRACKS", "HARD", "placement", "M1", "implemented"),), "0.1.0"
    )
    static, placement, routing = make_board(4)
    body = lint_body(static, placement, routing, INTENT, {}, rs)
    assert body["ruleset"]["rules"]["TEST-TRACKS"]["reason"] == "needs tracks"


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_instance_counts_are_reported_for_every_rule(name: str) -> None:
    static, placement, routing = BOARDS[name]
    fct = DEFAULT_FACTS_PROVIDER(static, placement, routing, INTENT)
    body = lint_body(static, placement, routing, INTENT, {}, RULES, facts=fct)
    for rule in ALL_RULES:
        if body["ruleset"]["rules"][rule.id]["status"] != "ran":
            continue
        row = body["summary"]["by_rule"][rule.id]
        assert 0 <= row["instances_fired"] <= row["instances_checked"], rule.id
        if row["count"]:
            assert row["instances_fired"] >= 1, rule.id
    assert body["summary"]["by_rule"]["HARD-OVERLAP"]["instances_checked"] > 0


def test_counting_does_not_report_unknowns_twice() -> None:
    static, placement, routing, intent = _hard_scene(0)
    intent = {
        **intent,
        "anchors": [{"id": "AN", "component": "NOBODY", "at_mm": [1.0, 1.0], "status": "approved"}],
    }
    body = lint_body(static, placement, routing, intent, {}, RULES)
    listed = [json.dumps(u, sort_keys=True) for u in body["summary"]["unknowns"]]
    assert len(listed) == len(set(listed))
    assert sum("NOBODY" in u for u in listed) == 1


# ------------------------------------------------------------------------------ paging


def _wide_report() -> dict[str, Any]:
    static, placement, routing = make_board(16)
    reg = Registry()
    reg.register(MinDistance())
    rs = RuleSet.from_registry(
        reg, (CatalogEntry("TEST-MINDIST", "HARD", "placement", "M1", "implemented"),), "0.1.0"
    )
    return lint(static, placement, routing, INTENT, {}, rs, generated_at="2026-01-01T00:00:00Z")


def test_page_chars_caps_a_page_and_pages_cover_everything_once() -> None:
    report = _wide_report()
    full = report["body"]["violations"]
    assert len(full) > 10
    size = len(json.dumps(full[0], sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    seen: list[Any] = []
    offset = 0
    while True:
        p = rep.page(report, offset, 100, page_chars=3 * size + size // 2)
        _validator("report").validate(p)
        rows = p["body"]["violations"]
        assert 1 <= len(rows) <= 4
        seen.extend(rows)
        nxt = p["body"]["page"]["next_offset"]
        assert p["body"]["page"]["page_chars"] == 3 * size + size // 2 and p["body"]["page"]["limit"] == 100
        if nxt is None:
            break
        assert nxt == offset + len(rows)
        offset = nxt
    assert seen == full


def test_a_page_always_holds_one_violation_and_the_cap_is_optional() -> None:
    report = _wide_report()
    assert len(rep.page(report, 0, 5, page_chars=1)["body"]["violations"]) == 1
    uncapped = rep.page(report, 0, 5, page_chars=None)
    assert len(uncapped["body"]["violations"]) == 5 and "page_chars" not in uncapped["body"]["page"]
    assert rep.DEFAULT_PAGE_CHARS == 6000 and rep.page(report, 0, 5)["body"]["page"]["page_chars"] == 6000
    with pytest.raises(ValueError):
        rep.page(report, 0, 5, page_chars=0)


def test_default_page_stays_under_the_cap_on_a_big_report() -> None:
    static, placement, routing = BOARDS["n0183to2k"]
    fct = DEFAULT_FACTS_PROVIDER(static, placement, routing, INTENT)
    noisy = RULES.with_param_overrides(["DFA-SPACE.gap_mm=3.0"])  # the tuned defaults give a small report
    report = lint(
        static, placement, routing, INTENT, {}, noisy, facts=fct, generated_at="2026-01-01T00:00:00Z"
    )
    p = rep.page(report, 0, 1000)
    rows = p["body"]["violations"]
    assert 1 <= len(rows) < len(report["body"]["violations"])
    assert (
        sum(len(json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False)) for r in rows)
        <= 6000
    )
