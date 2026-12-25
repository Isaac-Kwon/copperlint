"""The I-9 table of router terms against the registered rules (no rule implements a term yet)."""

from __future__ import annotations

import sys
from typing import Any

import pytest
from routed_path_support import BoardSpec, PadSpec, PartSpec

import copperlint.rules.builtin  # noqa: F401  (registers the rules)
from copperlint.core.model import BoardStatic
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
    ROUTER_BUILT,
    TERM_RULE_IDS,
    TermLink,
    check_registry,
    check_table,
    check_terms,
    crossing_limit,
    default_margin_nm,
    field_roles,
    margin_floor_nm,
    rows_for,
    term_band_nm,
    term_kind,
)
from copperlint.rules.registry import REGISTRY, Registry, RegistryError
from copperlint.solver.route import key
from copperlint.solver.route.copper_shaping import check_rule_terms

W = 65536
WA, WB = 200_000, 250_000
PITCH = 100_000
MODS = {"MS-DIG-AWAY": ms_dig_away, "MS-CLK-ADC": ms_clk_adc, "NOISE-3W": noise_3w}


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
        "margin_nm": margin_floor_nm(1000, PITCH),
        "allow_nm": 0,
        "den_nm": 1_000_000,
        "scale_q16": W,
        "w_payer_nm": WA,
        "w_source_nm": WB,
        "axis_only": rule == "NOISE-3W",
    }
    base.update(kw)
    return FieldSpec(**base)  # type: ignore[arg-type]


def _check(rid: str, link: TermLink | None = None, **kw: object) -> list[str]:
    return check_terms(REGISTRY.get(rid), [_field(rid, **kw)], pitch_nm=PITCH, link=link)


def test_term_kinds_and_validation() -> None:
    f = _field("NOISE-3W")
    p = PathSpec("ROUTE-VIA", 65536, "vias", ("A",), 2, 65536)
    n = NetSpec("TIMING-LEN", 65536, "hard", "skew", (("A", "B"),), 1000, 0)
    assert [term_kind(t) for t in (f, p, n)] == ["field:at_least", "path:vias", "net:skew"]
    assert check_terms(REGISTRY.get("NOISE-3W"), [f], pitch_nm=PITCH) == []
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
    for rid, mod in MODS.items():
        (row,) = [r for r in rows_for(rid) if r.kind.startswith("field:")]
        assert getattr(mod, row.band_fn) is mod.band_nm
        assert getattr(mod, row.cost_fn) is mod._cost  # pyright: ignore[reportPrivateUsage]
        assert callable(getattr(mod, row.keys_fn))
        assert row.allow_param in mod.PARAMS
        assert not row.limit_params
    assert [r.band_form for r in I9_TERMS if r.band_fn] == ["diameter", "diameter", "radius"]
    assert [r.keys_fn for r in I9_TERMS if r.band_fn] == ["pair_keys", "link_keys", "pair_keys"]
    assert [r.rule for r in I9_TERMS if r.axis_only] == ["NOISE-3W"]


def test_field_term_shape_checks_without_context() -> None:
    assert _check("MS-DIG-AWAY") == []
    assert _check("MS-DIG-AWAY", nets=())  # no payer resolves: no term
    assert _check("MS-DIG-AWAY", source_nets=())
    assert _check("MS-DIG-AWAY", nets=("A",))  # pays and sources
    assert _check("MS-DIG-AWAY", axis_only=True)
    assert _check("MS-DIG-AWAY", den_nm=0)
    assert _check("MS-DIG-AWAY", w_payer_nm=0)
    # one source net per term: the lint reports per (victim, aggressor) pair
    assert any("per source net" in p for p in _check("MS-DIG-AWAY", source_nets=("A", "A2")))
    assert _check("MS-DIG-AWAY", nets=("B", "B2")) == []  # several payers of one source


def test_area_copper_is_no_source() -> None:
    """None of the three field rules judges pad or pour copper (they measure tracks, arcs and vias)."""
    for rid in MODS:
        (row,) = [r for r in rows_for(rid) if r.kind.startswith("field:")]
        assert not row.area_sources
        link = TermLink("CLK1", ("B",)) if rid == "MS-CLK-ADC" else None
        assert _check(rid, link) == []
        assert any("area copper" in p for p in _check(rid, link, source="cells"))


def test_noise_3w_terms_are_per_layer() -> None:
    """The lint applies the allowance per (aggressor, victim, layer): a term over two layers would sum 4 mm
    on F.Cu and 4 mm on B.Cu against one 5 mm allowance where the lint reports nothing."""
    assert [r.rule for r in I9_TERMS if r.per_layer] == ["NOISE-3W"]
    assert any("per layer" in p for p in _check("NOISE-3W", layers=("F.Cu", "B.Cu")))
    assert _check("NOISE-3W", layers=("B.Cu",)) == []
    # the other two rules sum the coupled length over the layers, so their terms may span them
    assert _check("MS-DIG-AWAY", layers=("F.Cu", "B.Cu")) == []


def test_clock_link_term_pays_with_the_whole_link() -> None:
    """MS-CLK-ADC sums the coupled length over the nets of one clock link, so its gap term's payers are
    exactly that link's nets."""
    assert [r.rule for r in I9_TERMS if r.payer_unit == "link"] == ["MS-CLK-ADC"]
    link = TermLink("CLK1", ("CLKO", "CLKI"))
    assert _check("MS-CLK-ADC", link, nets=("CLKO", "CLKI")) == []
    assert any("clock link" in p for p in _check("MS-CLK-ADC", None, nets=("CLKO", "CLKI")))
    assert any("exactly the nets" in p for p in _check("MS-CLK-ADC", link, nets=("CLKI",)))


def test_margin_floor_and_default() -> None:
    assert margin_floor_nm(0, 0) == 1
    assert margin_floor_nm(1000, PITCH) == PITCH + 80
    assert margin_floor_nm(1001, PITCH) == PITCH + 81  # ceil of 8 %
    assert default_margin_nm(1000, PITCH) == PITCH + 80
    assert default_margin_nm(4_000_000, PITCH) == 2_000_000
    rule = REGISTRY.get("MS-DIG-AWAY")
    low = _field("MS-DIG-AWAY", margin_nm=PITCH + 79)
    assert any("grid pitch" in p for p in check_terms(rule, [_field("MS-DIG-AWAY")]))  # no floor without it
    assert any("margin" in p for p in check_terms(rule, [low], pitch_nm=PITCH))
    assert check_terms(rule, [_field("MS-DIG-AWAY", margin_nm=PITCH + 80)], pitch_nm=PITCH) == []


def test_term_band_is_the_lint_band_as_a_radius() -> None:
    assert term_band_nm("diameter", 1001, "nets", WB) == 500
    assert term_band_nm("radius", 1001, "nets", WB) == 1001
    assert term_band_nm("radius", 1_000_000, "cells", WB) == 1_000_000 - WB // 2
    assert term_band_nm("diameter", 100, "cells", WB) == 0


def _board(*nets: str) -> BoardStatic:
    """A board that has the named nets (per-net values resolve against the board's nets)."""
    pads = [PadSpec(str(i + 1), (i, 0), n) for i, n in enumerate(nets)]
    return BoardSpec(parts=[PartSpec("U1", pads, at=(0, 0))]).build()[0]


def _limit(rule: str, param: str, value: float, net: str) -> dict[str, Any]:
    return {
        "id": "L1",
        "rule": rule,
        "param": param,
        "value": value,
        "on": {"net": net},
        "status": "approved",
        "provenance": {"by": "human"},
    }


def _bound(rid: str, keys: tuple[InstanceKey, ...], **kw: object) -> tuple[FieldSpec, RuleContext]:
    """A term built the way a builder must: band, allowance and denominator from the rule itself."""
    rule = REGISTRY.get(rid)
    (row,) = [r for r in rows_for(rid) if r.kind.startswith("field:")]
    ctx = RuleContext(rid, 1.0, {})
    band = term_band_nm(row.band_form, MODS[rid].band_nm(ctx, keys, WA, WB), "nets", WB)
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
        ("MS-DIG-AWAY", ms_dig_away.pair_keys("A", "D")),
        ("MS-CLK-ADC", ms_clk_adc.link_keys("CLK1", "D")),
        ("NOISE-3W", noise_3w.pair_keys("A", "D")),
    ],
)
def test_field_term_bound_to_the_rule_band_allowance_and_cost(
    rid: str, keys: tuple[InstanceKey, ...]
) -> None:
    rule = REGISTRY.get(rid)
    static = _board("A", "D")
    link = TermLink("CLK1", ("D",)) if rid == "MS-CLK-ADC" else None
    good, ctx = _bound(rid, keys)
    assert check_rule_terms(rule, [good], ctx, static, {}, PITCH, victims={"A"}, link=link) == []
    for change, word in (
        ({"band_nm": good.band_nm + 1}, "band"),
        ({"allow_nm": good.allow_nm + 1}, "allowance"),
        ({"den_nm": good.den_nm + good.den_nm // 50}, "F3"),
        ({"w_q16": W + 1}, "weight"),
        ({"w_payer_nm": WA * 3}, "band"),
    ):
        bad, _ = _bound(rid, keys, **change)
        problems = check_rule_terms(rule, [bad], ctx, static, {}, PITCH, link=link)
        assert any(word in p for p in problems), (rid, change)
    # who pays: the aggressor by default, so the victim side may not pay
    flipped, _ = _bound(rid, keys, nets=("A",), source_nets=("D",))
    flip_link = TermLink("CLK1", ("A",)) if link else None
    problems = check_rule_terms(rule, [flipped], ctx, static, {}, PITCH, victims={"A"}, link=flip_link)
    assert any("must pay" in p for p in problems)


@pytest.mark.parametrize(
    ("rid", "param"), [("MS-DIG-AWAY", "max_coupled_mm"), ("NOISE-3W", "max_parallel_mm")]
)
def test_allowance_is_checked_for_every_pair_of_the_term(rid: str, param: str) -> None:
    """An approved per-net value on one of two payers: a term built with the other payer's allowance does
    not pass for it. The check resolves on its own context with the run's overrides."""
    rule = REGISTRY.get(rid)
    static = _board("A", "D1", "D2")
    intent = {"limits": [_limit(rid, param, 10.0, "D1")]}
    keys = MODS[rid].pair_keys("A", "D2")
    both, ctx = _bound(rid, keys, nets=("D1", "D2"))
    problems = check_rule_terms(rule, [both], ctx, static, intent, PITCH, victims={"A"})
    assert any("allowance" in p and "A|D1" in p for p in problems), problems
    assert not any("A|D2" in p for p in problems)
    # split per payer: D2 keeps the declared allowance, D1 takes the approved value
    d2, _ = _bound(rid, keys, nets=("D2",))
    assert check_rule_terms(rule, [d2], ctx, static, intent, PITCH, victims={"A"}) == []
    d1, _ = _bound(rid, keys, nets=("D1",))
    assert any("allowance" in p for p in check_rule_terms(rule, [d1], ctx, static, intent, PITCH))
    ten = mm_to_nm(10.0)
    d1_ok, _ = _bound(rid, keys, nets=("D1",), allow_nm=ten, den_nm=ten)
    assert check_rule_terms(rule, [d1_ok], ctx, static, intent, PITCH, victims={"A"}) == []
    # without the intent the approved value is not seen, so the bare context cannot pass d1_ok
    assert any("allowance" in p for p in check_rule_terms(rule, [d1_ok], ctx, static, {}, PITCH))
    # the caller's collectors stay untouched
    assert not ctx.used and not ctx.matched and not ctx.unknowns


def test_f3_probe_runs_only_with_the_formula() -> None:
    rule = REGISTRY.get("MS-DIG-AWAY")
    wrong_den = _field("MS-DIG-AWAY", den_nm=2_000_000)
    assert check_terms(rule, [wrong_den], pitch_nm=PITCH) == []
    assert any("F3" in p for p in check_terms(rule, [wrong_den], pitch_nm=PITCH, f3=key.f3))
    assert check_terms(rule, [_field("MS-DIG-AWAY")], pitch_nm=PITCH, f3=key.f3) == []


def test_payer_side_default() -> None:
    assert PAYER_DEFAULT == "aggressor"
    assert set(FIELD_PAYER) == {r.rule for r in I9_TERMS if r.band_fn}
    assert field_roles("NOISE-3W", ["V2", "V1"], ["G"]) == (("G",), ("V1", "V2"))


def test_every_row_names_a_rule_with_a_term_kind() -> None:
    for r in I9_TERMS:
        assert rows_for(r.rule)
        assert r.kind.split(":")[0] in ("field", "path", "net", "zone", "ref")


def test_the_zone_rows_name_the_rules_the_router_zones_read() -> None:
    """The zone cost in the router's key is PART-AD's and AN-DIG-UNDER's reported cost, through their own
    limits, and PART-CROSS's count of crossings outside the windows, which has no allowance."""
    rows = {r.rule: r for r in I9_TERMS if r.kind.startswith("zone:")}
    assert {k: r.kind for k, r in rows.items()} == {
        "AN-DIG-UNDER": "zone:inside",
        "PART-AD": "zone:inside",
        "PART-CROSS": "zone:cross",
    }
    assert rows["PART-AD"].limit_params == ("min_net_inside_mm",)
    assert rows["AN-DIG-UNDER"].limit_params == ("max_under_mm",)
    assert not [
        p for p in check_table(REGISTRY.rules()) if p.startswith(("PART-AD/", "AN-DIG-UNDER/", "PART-CROSS/"))
    ]


def test_the_crossing_row_gives_crossings_outside_the_windows_no_allowance() -> None:
    """PART-CROSS's ``max_crossings`` limits crossings inside the windows; the router's term is about the
    crossings outside them, where the rule allows none. The row says so and the router reads the limit from
    it (``crossing_limit``), so a limit parameter cannot slip into the wall or the key."""
    (row,) = rows_for("PART-CROSS")
    assert row.kind == "zone:cross" and row.tier == REGISTRY.get("PART-CROSS").tier
    assert "max_crossings" not in row.limit_params and row.limit_params == ("min_excursion_mm",)
    assert not row.limit_check and "the limit is 0" in row.limit_note
    assert callable(getattr(sys.modules[type(REGISTRY.get("PART-CROSS")).__module__], row.measure_fn))
    assert crossing_limit("PART-CROSS") == 0
    assert crossing_limit("PART-AD") is None and crossing_limit("NO-SUCH-RULE") is None


def test_the_rules_the_router_builds_a_term_for_are_the_zone_and_reference_rows() -> None:
    """A routing entry's ``terms`` switch acts on these rules and on no other."""
    assert sorted(ROUTER_BUILT) == [
        "AN-DIG-UNDER",
        "PART-AD",
        "PART-CROSS",
        "RET-PATH",
        "RET-VIA",
        "STACK-REF",
    ]
    assert ROUTER_BUILT <= TERM_RULE_IDS


def test_the_gap_row_tells_a_split_from_a_void() -> None:
    """RET-PATH's row describes the cost as the key takes it: the weight is added only for a run between two
    plane islands; a void run costs from ``min_void_run_mm`` on."""
    (row,) = rows_for("RET-PATH")
    assert "every run counted as a split" not in row.limit_note
    assert "void" in row.limit_note and "from min_void_run_mm on" in row.limit_note
    assert "escape_mm" in row.limit_note


def test_the_ref_rows_name_the_return_path_rules_the_router_prices() -> None:
    """The reference-plane prices of a detour are RET-PATH's, RET-VIA's and STACK-REF's, through their own
    scopes and limits; STACK-REF is priced but not in soft."""
    rows = {r.rule: r for r in I9_TERMS if r.kind.startswith("ref:")}
    assert {k: r.kind for k, r in rows.items()} == {
        "RET-PATH": "ref:gap",
        "RET-VIA": "ref:via",
        "STACK-REF": "ref:layer",
    }
    assert rows["RET-VIA"].limit_params == ("max_return_via_mm", "min_return_vias")
    assert all(r.measure_fn == "judged_nets" for r in rows.values())
    assert not [p for p in check_table(REGISTRY.rules()) if p.startswith(("RET-", "STACK-REF/"))]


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
