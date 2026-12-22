"""The I-9 table of router terms against the registered rules (no rule implements a term yet)."""

from __future__ import annotations

import pytest

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.units import mm_to_nm
from copperlint.rules.base import (
    CopperMove,
    CopperShapingRule,
    FieldSpec,
    InstanceKey,
    NetSpec,
    PathSpec,
    RuleContext,
)
from copperlint.rules.builtin import ms_clk_adc, ms_dig_away, noise_3w
from copperlint.rules.copper_terms import (
    FIELD_PAYER,
    I9_TERMS,
    PAYER_DEFAULT,
    TERM_RULE_IDS,
    check_registry,
    check_table,
    check_terms,
    default_margin_nm,
    field_roles,
    margin_floor_nm,
    rows_for,
    term_band_nm,
    term_kind,
)
from copperlint.rules.params import net_key
from copperlint.rules.registry import REGISTRY, Registry, RegistryError
from copperlint.solver.route import key
from copperlint.solver.route.copper_shaping import check_rule_terms

W = 65536
WA, WB = 200_000, 250_000
PITCH = 100_000


def test_table_matches_registered_rules() -> None:
    assert check_table(REGISTRY.rules()) == []


def test_no_rule_without_a_row_declares_terms() -> None:
    assert check_registry(REGISTRY.rules()) == []


def test_key_fields_are_not_terms() -> None:
    assert "ROUTE-OPEN" not in TERM_RULE_IDS
    assert len({(r.rule, r.kind) for r in I9_TERMS}) == len(I9_TERMS)


def _field(rule: str, **kw: object) -> FieldSpec:
    """A field term that passes the checks without a context: band 1000 nm, margin at its floor."""
    base: dict[str, object] = {
        "rule": rule,
        "w_q16": W,
        "kind": "at_least",
        "layers": ("F.Cu",),
        "source": "nets",
        "source_nets": ("A",),
        "nets": ("B",),
        "band_nm": 1000,
        "margin_nm": margin_floor_nm(1000, 0),
        "allow_nm": 0,
        "den_nm": 1_000_000,
        "scale_q16": W,
        "w_payer_nm": WA,
        "w_source_nm": WB,
        "axis_only": rule == "NOISE-3W",
    }
    base.update(kw)
    return FieldSpec(**base)  # type: ignore[arg-type]


def test_term_kinds_and_validation() -> None:
    f = _field("NOISE-3W")
    p = PathSpec("ROUTE-VIA", 65536, "vias", ("A",), 2, 65536)
    n = NetSpec("TIMING-LEN", 65536, "hard", "skew", (("A", "B"),), 1000, 0)
    assert [term_kind(t) for t in (f, p, n)] == ["field:at_least", "path:vias", "net:skew"]
    assert check_terms(REGISTRY.get("NOISE-3W"), [f]) == []
    assert check_terms(REGISTRY.get("ROUTE-VIA"), [p]) == []
    assert check_terms(REGISTRY.get("TIMING-LEN"), [n]) == []
    assert check_terms(REGISTRY.get("ROUTE-VIA"), [f])  # wrong rule and wrong kind
    assert check_terms(REGISTRY.get("DIFF-COUPLE"), [p])  # vias term on a skew rule


def test_bend_row_is_out_and_fields_without_a_band_build_no_term() -> None:
    assert not rows_for("HS-BEND")
    for rid in ("HIZ-UNDER", "HV-SPACE"):
        (row,) = rows_for(rid)
        assert row.kind == "field:at_least"
        assert not row.band_fn
        assert any("builds no term" in p for p in check_terms(REGISTRY.get(rid), [_field(rid)]))


def test_field_rows_name_the_rule_functions_not_a_copy() -> None:
    mods = {"MS-DIG-AWAY": ms_dig_away, "MS-CLK-ADC": ms_clk_adc, "NOISE-3W": noise_3w}
    for rid, mod in mods.items():
        (row,) = [r for r in rows_for(rid) if r.kind.startswith("field:")]
        assert getattr(mod, row.band_fn) is mod.band_nm
        assert getattr(mod, row.cost_fn) is mod._cost  # pyright: ignore[reportPrivateUsage]
        assert row.allow_param in mod.PARAMS
        assert not row.limit_params
    assert [r.band_form for r in I9_TERMS if r.band_fn] == ["diameter", "diameter", "radius"]
    assert [r.rule for r in I9_TERMS if r.axis_only] == ["NOISE-3W"]


def test_field_term_shape_checks_without_context() -> None:
    rule = REGISTRY.get("MS-DIG-AWAY")
    assert check_terms(rule, [_field("MS-DIG-AWAY")]) == []
    assert check_terms(rule, [_field("MS-DIG-AWAY", nets=())])  # no payer resolves: no term
    assert check_terms(rule, [_field("MS-DIG-AWAY", source_nets=())])
    assert check_terms(rule, [_field("MS-DIG-AWAY", nets=("A",))])  # pays and sources
    assert check_terms(rule, [_field("MS-DIG-AWAY", axis_only=True)])
    assert check_terms(rule, [_field("MS-DIG-AWAY", den_nm=0)])
    assert check_terms(rule, [_field("MS-DIG-AWAY", w_payer_nm=0)])
    assert check_terms(REGISTRY.get("NOISE-3W"), [_field("NOISE-3W", source="cells")])  # pads are no source
    assert check_terms(rule, [_field("MS-DIG-AWAY", source="cells")]) == []


def test_margin_floor_and_default() -> None:
    assert margin_floor_nm(0, 0) == 1
    assert margin_floor_nm(1000, PITCH) == PITCH + 80
    assert margin_floor_nm(1001, PITCH) == PITCH + 81  # ceil of 8 %
    assert default_margin_nm(1000, PITCH) == PITCH + 80
    assert default_margin_nm(4_000_000, PITCH) == 2_000_000
    rule = REGISTRY.get("MS-DIG-AWAY")
    low = _field("MS-DIG-AWAY", margin_nm=PITCH + 79)
    assert check_terms(rule, [low]) == []  # without the pitch the floor is the chamfer error only
    assert any("margin" in p for p in check_terms(rule, [low], pitch_nm=PITCH))
    assert check_terms(rule, [_field("MS-DIG-AWAY", margin_nm=PITCH + 80)], pitch_nm=PITCH) == []


def test_term_band_is_the_lint_band_as_a_radius() -> None:
    assert term_band_nm("diameter", 1001, "nets", WB) == 500
    assert term_band_nm("radius", 1001, "nets", WB) == 1001
    assert term_band_nm("radius", 1_000_000, "cells", WB) == 1_000_000 - WB // 2
    assert term_band_nm("diameter", 100, "cells", WB) == 0


def _bound(rid: str, keys: tuple[InstanceKey, ...], **kw: object) -> tuple[FieldSpec, RuleContext]:
    """A term built the way a builder must: band, allowance and denominator from the rule itself."""
    rule = REGISTRY.get(rid)
    mod = {"MS-DIG-AWAY": ms_dig_away, "MS-CLK-ADC": ms_clk_adc, "NOISE-3W": noise_3w}[rid]
    (row,) = [r for r in rows_for(rid) if r.kind.startswith("field:")]
    ctx = RuleContext(rid, 1.0, {})
    band = term_band_nm(row.band_form, mod.band_nm(ctx, keys, WA, WB), "nets", WB)
    allow = mm_to_nm(float(ctx.limit_for(row.allow_param, rule.params, keys).value))
    den = max(allow, 1) if rid == "NOISE-3W" else max(allow, 1_000_000)
    fields: dict[str, object] = {
        "band_nm": band,
        "margin_nm": default_margin_nm(band, PITCH),
        "allow_nm": allow,
        "den_nm": den,
        "source_nets": ("A",),
        "nets": ("D",),
    }
    return _field(rid, **{**fields, **kw}), ctx


@pytest.mark.parametrize(
    ("rid", "keys"),
    [
        ("MS-DIG-AWAY", (net_key("A"), net_key("D"))),
        ("MS-CLK-ADC", ()),
        ("NOISE-3W", (net_key("A"), net_key("D"))),
    ],
)
def test_field_term_bound_to_the_rule_band_allowance_and_cost(
    rid: str, keys: tuple[InstanceKey, ...]
) -> None:
    rule = REGISTRY.get(rid)
    good, ctx = _bound(rid, keys)
    assert check_rule_terms(rule, [good], ctx, keys, PITCH, victims={"A"}) == []
    for change, word in (
        ({"band_nm": good.band_nm + 1}, "band"),
        ({"allow_nm": good.allow_nm + 1}, "allowance"),
        ({"den_nm": good.den_nm + good.den_nm // 50}, "F3"),
        ({"w_q16": W + 1}, "weight"),
        ({"w_payer_nm": WA * 3}, "band"),
    ):
        bad, _ = _bound(rid, keys, **change)
        assert any(word in p for p in check_rule_terms(rule, [bad], ctx, keys, PITCH)), (rid, change)
    # who pays: the aggressor by default, so the victim side may not pay
    flipped, _ = _bound(rid, keys, nets=("A",), source_nets=("D",))
    assert any("must pay" in p for p in check_rule_terms(rule, [flipped], ctx, keys, PITCH, victims={"A"}))


def test_f3_probe_runs_only_with_the_formula() -> None:
    rule = REGISTRY.get("MS-DIG-AWAY")
    wrong_den = _field("MS-DIG-AWAY", den_nm=2_000_000)
    assert check_terms(rule, [wrong_den]) == []
    assert any("F3" in p for p in check_terms(rule, [wrong_den], f3=key.f3))
    assert check_terms(rule, [_field("MS-DIG-AWAY")], f3=key.f3) == []


def test_payer_side_default() -> None:
    assert PAYER_DEFAULT == "aggressor"
    assert set(FIELD_PAYER) == {r.rule for r in I9_TERMS if r.band_fn}
    assert field_roles("NOISE-3W", ["V2", "V1"], ["G"]) == (("G",), ("V1", "V2"))


def test_every_row_names_a_rule_with_a_term_kind() -> None:
    for r in I9_TERMS:
        assert rows_for(r.rule)
        assert r.kind.split(":")[0] in ("field", "path", "net")


class _Fake:
    """A rule that declares a term without an I-9 row."""

    id = "ZZ-FAKE"
    tier = "SOFT"
    version = 1
    default_priority = None
    params: dict[str, object] = {}
    needs: frozenset[str] = frozenset()

    def copper_terms(self, *a: object) -> list[object]:
        return []

    def copper_shaping(self, term: object, move: CopperMove) -> int:
        return 0


def test_registry_refuses_rule_with_terms_but_no_row() -> None:
    assert isinstance(_Fake(), CopperShapingRule)
    with pytest.raises(RegistryError):
        Registry().register(_Fake())  # type: ignore[arg-type]


def test_rows_expose_a_separate_measure_callable() -> None:
    """Named callables exist (check_table looks them up); these rules have none apart from ``violations``."""
    assert sorted({r.rule for r in I9_TERMS if not r.measure_fn}) == [
        "CON-NET-VIAS",
        "HV-SPACE",
        "ROUTE-VIA",
        "TIMING-LEN",
    ]


def test_net_term_tier_and_groups() -> None:
    soft_as_hard = NetSpec("DIFF-COUPLE", 65536, "hard", "skew", (("A", "B"),), 1000, 0)
    assert any("priced HARD" in p for p in check_terms(REGISTRY.get("DIFF-COUPLE"), [soft_as_hard]))
    lone = NetSpec("DIFF-COUPLE", 65536, "soft", "skew", (("A",),), 1000, 0)
    assert any("groups" in p for p in check_terms(REGISTRY.get("DIFF-COUPLE"), [lone]))
    ok = NetSpec("DIFF-COUPLE", 65536, "soft", "skew", (("A", "B"),), 1000, 0)
    assert check_terms(REGISTRY.get("DIFF-COUPLE"), [ok]) == []


def test_hiz_under_is_a_distance_field_at_least() -> None:
    assert [r.kind for r in rows_for("HIZ-UNDER")] == ["field:at_least"]
