"""Intent linter: every check on a synthetic board, plus determinism and scoped attestations."""

from __future__ import annotations

from typing import Any

import pytest
from intent_support import (
    MM,
    SYM,
    board,
    clone,
    doc,
    entry,
    fake_rules,
    moved,
    row_of,
)

from copperlint.intent.entries import Finding
from copperlint.intent.lint import (
    CheckContext,
    attestation_state,
    check,
    dumps_intent,
    loads_intent,
    make_scope,
    scope_hash,
)

STATIC, PLACEMENT = board()


def ctx(**kw: Any) -> CheckContext:
    base: dict[str, Any] = {
        "static": STATIC,
        "placement": PLACEMENT,
        "rules": fake_rules(),
        "catalog_ids": {"PROX-DECAP", "LOOP-AREA"},
        "manual_items": {"MANUAL-ESD"},
    }
    base.update(kw)
    return CheckContext(**base)


def codes(findings: list[Finding], severity: str | None = None) -> list[str]:
    return sorted(f.code for f in findings if severity in (None, f.severity))


def test_clean_document_has_only_the_priorities_note() -> None:
    assert codes(check(doc(), ctx())) == ["priorities-missing"]


def test_clean_document_without_a_board_is_clean_too() -> None:
    assert codes(check(doc(), CheckContext())) == ["priorities-missing"]


def test_schema_errors_stop_the_semantic_checks() -> None:
    d = doc()
    d["groups"][0]["components"] = []
    f = check(d, ctx())
    assert codes(f) == ["schema"]
    assert "groups[0].components" in f[0].path


def test_unknown_top_level_key_is_a_schema_error() -> None:
    d = doc()
    d["surprise"] = 1
    assert codes(check(d, ctx())) == ["schema"]


def test_stale_symbol_path_found_by_ref() -> None:
    d = doc()
    d["components"]["C_DEC"]["sym_path"] = "/ffffffff-0000-0000-0000-000000000000"
    f = check(d, ctx())
    assert "ref-only-identity" in codes(f)


def test_removed_part_is_an_error_when_an_approved_entry_uses_it() -> None:
    d = doc()
    d["components"]["J_IN"] = {"sym_path": "/ffffffff-0000-0000-0000-000000000000", "ref": "J9"}
    f = check(d, ctx())
    errs = [x for x in f if x.code == "unresolved-alias"]
    assert len(errs) == 1 and errs[0].severity == "error" and errs[0].path == "components.J_IN"


def test_removed_part_used_only_by_a_proposed_entry_is_a_warning() -> None:
    d = doc()
    d["components"]["C_DEC"] = {"sym_path": "/ffffffff-0000-0000-0000-000000000000", "ref": "C9"}
    f = [x for x in check(d, ctx()) if x.code == "unresolved-alias"]
    assert [x.severity for x in f] == ["warning"]


def test_unknown_bare_reference_token() -> None:
    d = doc()
    d["groups"][0]["components"].append("C77")
    f = check(d, ctx())
    assert [x.code for x in f if x.severity != "info"] == ["unknown-name"]


def test_ambiguous_reference_names_nothing() -> None:
    d = doc()
    d["groups"][0]["components"].append("X1")
    assert "ambiguous-ref" in codes(check(d, ctx()))


def test_duplicate_ref_between_a_ref_only_alias_and_another() -> None:
    d = doc()
    d["components"]["C_DEC"] = {"ref": "C1"}
    d["components"]["C_COPY"] = {"sym_path": SYM[5], "ref": "C1"}
    assert "duplicate-ref" in codes(check(d, CheckContext()), "error")


def test_two_aliases_for_one_symbol_path_warn() -> None:
    d = doc()
    d["components"]["C_AGAIN"] = {"sym_path": SYM[2]}
    assert "duplicate-alias" in codes(check(d, CheckContext()), "warning")


def test_duplicate_entry_id_is_an_error() -> None:
    d = doc()
    d["groups"].append(entry("G1", components=["R_ONE"]))
    assert "duplicate-id" in codes(check(d, ctx()), "error")


def test_unknown_pin() -> None:
    d = doc()
    d["current_paths"][0]["to"] = "C_DEC.9"
    assert "unknown-pin" in codes(check(d, ctx()))


def test_pin_by_function_name_resolves() -> None:
    d = doc()
    d["current_paths"][0] = entry("CP2", **{"from": "U_MCU.DP", "to": "R_ONE.1"}, current_a=0.1)
    assert codes(check(d, ctx())) == ["priorities-missing"]


def test_unknown_net_and_matched_group_chain() -> None:
    d = doc()
    d["net_classes"][0]["nets"].append("NOPE")
    d["matched_groups"] = [entry("MG", nets=["USB_P+SIG", "VCC"])]
    f = check(d, ctx())
    assert codes(f).count("unknown-net") == 1


def test_net_glob_must_match_something() -> None:
    d = doc()
    d["net_classes"][1]["nets"] = ["V*", "GND"]
    assert "unknown-net" not in codes(check(d, ctx()))
    d["net_classes"][1]["nets"] = ["Z*"]
    assert "unknown-net" in codes(check(d, ctx()))


def test_same_part_in_two_partitions() -> None:
    d = doc()
    d["partitions"].append(entry("P_ANA", components=["U1", "R_ONE"], ground_policy="split_at_boundary"))
    f = [x for x in check(d, ctx()) if x.code == "part-in-two-partitions"]
    assert len(f) == 1 and "U1" in f[0].message


def test_boundary_component_may_straddle_partitions() -> None:
    d = doc()
    d["partitions"].append(
        entry("P_ANA", components=["R_ONE"], boundary_components=["U_MCU"], ground_policy="split_at_boundary")
    )
    assert "part-in-two-partitions" not in codes(check(d, ctx()))


def test_two_anchors_on_one_part() -> None:
    d = doc()
    d["anchors"].append(entry("A2", component="J1", edge="E"))
    assert "anchor-conflict" in codes(check(d, ctx()), "error")


def test_anchor_inside_keepout() -> None:
    d = doc()
    # keepout is 30..40 x 10..20 board-local; KiCad coordinates add the origin (10, 20)
    d["anchors"].append(entry("A_IN", component="C_DEC", at_mm=[45.0, 35.0]))
    assert "anchor-in-keepout" in codes(check(d, ctx()), "error")


def test_anchor_outside_keepout_is_fine() -> None:
    d = doc()
    d["anchors"].append(entry("A_OUT", component="C_DEC", at_mm=[20.0, 30.0]))
    assert "anchor-in-keepout" not in codes(check(d, ctx()))


def test_keepout_named_after_the_part_is_its_own() -> None:
    d = doc()
    d["anchors"].append(entry("A_IN", component="C_DEC", at_mm=[45.0, 35.0]))
    static, placement = board()
    own = static.rule_areas[0]
    object.__setattr__(static, "rule_areas", (type(own)("C1", own.layers, own.polygon, own.forbids),))
    assert "anchor-in-keepout" not in codes(check(d, CheckContext(static=static, placement=placement)))


def test_diff_pair_nets_of_different_classes() -> None:
    d = doc()
    d["net_classes"][0]["nets"] = ["USB_P"]
    d["net_classes"].append(entry("NC_N", nets=["USB_N"], kind="other"))
    assert "diffpair-class-mismatch" in codes(check(d, ctx()), "error")


def test_diff_pair_board_class_mismatch_is_reported() -> None:
    static, placement = board(usb_n_class="Default")
    f = check(doc(), CheckContext(static=static, placement=placement))
    assert [x.code for x in f if x.code.startswith("diffpair")] == ["diffpair-kicad-class-mismatch"]


def test_net_in_two_pairs() -> None:
    d = doc()
    d["diff_pairs"].append(entry("DP2", p="USB_P", n="SIG"))
    assert "net-in-two-pairs" in codes(check(d, ctx()), "error")


def test_current_path_endpoints_on_different_nets() -> None:
    d = doc()
    d["current_paths"][0]["to"] = "C_DEC.2"
    f = [x for x in check(d, ctx()) if x.code == "current-path-net-mismatch"]
    assert len(f) == 1 and f[0].severity == "error"


def test_lead_must_be_a_member_and_macros_must_not_overlap() -> None:
    d = doc()
    d["groups"][0]["lead"] = "R_ONE"
    d["groups"][0]["macro"] = True
    d["groups"].append(entry("G2", components=["C_DEC", "R_ONE"], macro=True))
    f = codes(check(d, ctx()))
    assert "lead-not-member" in f and "macro-overlap" in f


def test_anchor_outside_the_board_and_frame_hint() -> None:
    d = doc()
    # board-local (5, 5) is inside; the same numbers as KiCad coordinates are left of the origin
    d["anchors"].append(entry("A_OUT", component="C_DEC", at_mm=[5.0, 5.0]))
    f = [x for x in check(d, ctx()) if x.code == "position-outside-board"]
    assert len(f) == 1 and "board-local" in f[0].message
    d["anchors"][-1]["at_mm"] = [15.0, 25.0]
    assert "position-outside-board" not in codes(check(d, ctx()))


def test_anchor_far_away_has_no_frame_hint() -> None:
    d = doc()
    d["anchors"].append(entry("A_OUT", component="C_DEC", at_mm=[900.0, 900.0]))
    f = [x for x in check(d, ctx()) if x.code == "position-outside-board"]
    assert len(f) == 1 and "board-local" not in f[0].message


def test_partition_region_wholly_outside() -> None:
    d = doc()
    d["partitions"][0]["region_mm"] = [[500, 500], [510, 500], [510, 510]]
    assert "region-outside-board" in codes(check(d, ctx()), "error")
    d["partitions"][0]["region_mm"] = [[12, 22], [30, 22], [30, 40]]
    assert "region-outside-board" not in codes(check(d, ctx()))


def test_height_zone_outside_board() -> None:
    d = doc()
    d["board"] = {
        "height_zones": [
            {"id": "HZ", "polygon_mm": [[500, 500], [510, 500], [510, 510]], "max_height_mm": 5}
        ],
        "provenance": {"by": "human"},
        "status": "approved",
    }
    assert "region-outside-board" in codes(check(d, ctx()), "error")


def test_a_terms_switch_for_a_rule_the_router_builds_no_term_of_is_a_warning() -> None:
    d = doc()
    row = {"status": "approved", "provenance": {"by": "human"}, "scope": {"nets": "all"}}
    d["routing"] = [
        {**row, "id": "R_ON", "terms": {"PART-CROSS": "off", "RET-VIA": "on"}},
        {**row, "id": "R_NO", "terms": {"TIMING-LEN": "off", "PROX-DECAP": "off"}},
    ]
    found = [f for f in check(d, ctx()) if f.code == "routing-term-no-effect"]
    assert [(f.severity, f.path) for f in found] == [
        ("warning", "routing[1].terms.PROX-DECAP"),
        ("warning", "routing[1].terms.TIMING-LEN"),
    ]
    assert "the rule has no router term" in found[0].message
    assert "the router builds no term of it yet" in found[1].message
    assert all("PART-CROSS" in f.message and "STACK-REF" in f.message for f in found)


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"NOPE-RULE": {"params": {"x": 1}}}, "unknown-rule"),
        ({"PROX-DECAP": {"params": {"nope": 1}}}, "unknown-param"),
        ({"PROX-DECAP": {"params": {"max_distance_mm": -1}}}, "bad-param-value"),
        ({"PROX-DECAP": {"params": {"max_distance_mm": "far"}}}, "bad-param-value"),
        ({"PROX-DECAP": {"params": {"mode": "weird"}}}, "bad-param-value"),
        ({"LOOP-AREA": {"params": {"x": 1}}}, "rule-not-implemented"),
    ],
)
def test_parameter_overrides(patch: dict[str, Any], code: str) -> None:
    d = doc()
    for rid, body in patch.items():
        d["rules"][rid] = {"provenance": {"by": "human"}, "status": "approved", **body}
    f = check(d, ctx())
    assert code in codes(f)
    if code != "rule-not-implemented":
        assert any(x.severity == "error" for x in f if x.code == code)


def test_valid_param_value_passes() -> None:
    d = doc()
    d["rules"]["PROX-DECAP"]["params"]["mode"] = "soft"
    assert codes(check(d, ctx())) == ["priorities-missing"]


def test_proximity_rule_with_unknown_rule_id() -> None:
    d = doc()
    d["proximity_rules"][0]["rule"] = "PROX-NOPE"
    assert "unknown-rule" in codes(check(d, ctx()))


def test_priorities_naming_unknown_rule() -> None:
    d = doc()
    d["priorities"] = {"rules": {"PROX-NOPE": "P1"}, "provenance": {"by": "human"}}
    assert "unknown-rule" in codes(check(d, ctx()))


def test_bad_timestamp() -> None:
    d = doc()
    d["groups"][0]["provenance"]["at"] = "yesterday"
    assert "bad-timestamp" in codes(check(d, ctx()), "error")


def test_approved_by_machine_without_approver_warns() -> None:
    d = doc()
    d["groups"][0]["status"] = "approved"
    assert "approved-without-approver" in codes(check(d, ctx()), "warning")
    d["groups"][0]["provenance"]["approved_by"] = "Ada"
    assert "approved-without-approver" not in codes(check(d, ctx()))


def test_findings_are_deterministic_and_sorted() -> None:
    d = doc()
    d["groups"][0]["lead"] = "R_ONE"
    d["net_classes"][0]["nets"].append("NOPE")
    d["partitions"].append(entry("P2", components=["U1"], ground_policy="split_at_boundary"))
    a = [f.as_dict() for f in check(d, ctx())]
    b = [f.as_dict() for f in check(clone(d), ctx())]
    assert a == b
    sev = [f["severity"] for f in a]
    rank = {"error": 0, "warning": 1, "info": 2}
    assert [rank[x] for x in sev] == sorted(rank[x] for x in sev)


def test_yaml_round_trip_keeps_timestamps_as_strings() -> None:
    d = doc()
    d["groups"][0]["provenance"]["at"] = "2026-12-07T10:00:00Z"
    again = loads_intent(dumps_intent(d))
    assert again == d
    assert codes(check(again, ctx())) == ["priorities-missing"]


# --------------------------------------------------------------------------- attestations


def attested(**scope: Any) -> dict[str, Any]:
    d = doc()
    s = make_scope(STATIC, PLACEMENT, d, scope.get("components", ["C1", "U_MCU"]), scope.get("nets", ["VCC"]))
    d["attestations"] = [
        {
            "item": "MANUAL-ESD",
            "by": "Ada",
            "at": "2026-12-07T10:00:00Z",
            "state_hash": "sha256:" + "a" * 64,
            "verdict": "pass",
            "scope": s,
        }
    ]
    return d


def state(d: dict[str, Any], c: CheckContext) -> str:
    return attestation_state(d["attestations"][0], d, c)[0]


def test_scoped_attestation_survives_an_unrelated_change() -> None:
    d = attested()
    other = moved(PLACEMENT, row_of(STATIC, "R1"), 1 * MM)
    assert state(d, ctx(placement=other)) == "current"
    assert "attestation-stale" not in codes(check(d, ctx(placement=other)))


def test_scoped_attestation_goes_stale_when_a_named_part_moves() -> None:
    d = attested()
    other = moved(PLACEMENT, row_of(STATIC, "C1"), 1)
    assert state(d, ctx(placement=other)) == "stale"
    assert "attestation-stale" in codes(check(d, ctx(placement=other)))


def test_scoped_attestation_goes_stale_when_a_named_net_changes() -> None:
    d = attested()
    static2, placement2 = board()
    # C2 joins VCC pad membership change: give C2 pad 1 a different net
    fps = list(static2.footprints)
    i = row_of(static2, "C2")
    f = fps[i]
    p = f.pads[0]
    new_pad = type(p)(**{**{k: getattr(p, k) for k in p.__slots__}, "net": "GND"})
    fps[i] = type(f)(**{**{k: getattr(f, k) for k in f.__slots__}, "pads": (new_pad, f.pads[1])})
    changed = type(static2)(tuple(fps), static2.nets, static2.stackup, static2.rule_areas, static2.origin)
    assert state(d, ctx(static=changed, placement=placement2)) == "stale"


def test_scoped_attestation_goes_stale_when_a_named_part_is_removed() -> None:
    d = attested(components=["C2"], nets=[])
    static2, _ = board()
    kept = tuple(f for f in static2.footprints if f.ref != "C2")
    smaller = type(static2)(kept, static2.nets, static2.stackup, static2.rule_areas, static2.origin)
    d["components"]["C2"] = {"sym_path": SYM[5]}
    from intent_support import board as make

    _, pl = make()
    pl2 = type(pl)(pl.x[:-1], pl.y[:-1], pl.rot[:-1], pl.side[:-1], pl.locked[:-1], pl.outline)
    assert state(d, ctx(static=smaller, placement=pl2)) == "stale"


def test_scope_hash_ignores_alias_spelling_and_order() -> None:
    d = doc()
    a = scope_hash(STATIC, PLACEMENT, d, ["C1", "U1"], ["VCC", "GND"])
    d2 = doc()
    d2["components"]["C1"] = {"sym_path": SYM[2]}
    b = scope_hash(STATIC, PLACEMENT, d2, ["U_MCU", "C1"], ["GND", "VCC"])
    assert a == b


def test_full_board_attestation_needs_the_state_hash() -> None:
    d = doc()
    d["attestations"] = [
        {
            "item": "MANUAL-ESD",
            "by": "Ada",
            "at": "2026-12-07T10:00:00Z",
            "state_hash": "sha256:" + "a" * 64,
            "verdict": "pass",
        }
    ]
    assert state(d, ctx()) == "unknown"
    assert state(d, ctx(state_hash="sha256:" + "a" * 64)) == "current"
    assert state(d, ctx(state_hash="sha256:" + "b" * 64)) == "stale"


def test_attestation_by_a_tool_and_unknown_item() -> None:
    d = attested()
    d["attestations"][0]["by"] = "claude"
    d["attestations"][0]["item"] = "MANUAL-NOPE"
    f = codes(check(d, ctx()), "error")
    assert "attestation-by-ai" in f and "unknown-manual-item" in f


def test_proposed_priorities_are_noted_and_approved_machine_priorities_need_an_approver() -> None:
    d = doc()
    d["priorities"] = {"rules": {}, "provenance": {"by": "ai"}, "status": "proposed"}
    assert codes(check(d, ctx())) == ["priorities-proposed"]
    d["priorities"]["status"] = "approved"
    assert codes(check(d, ctx())) == ["approved-without-approver"]
    d["priorities"]["provenance"]["approved_by"] = "Ada"
    assert codes(check(d, ctx())) == []


def _with(section: str, *entries: dict[str, Any]) -> dict[str, Any]:
    d = doc()
    d[section] = [*d.get(section, []), *entries]
    return d


def test_net_class_width_and_clearance_are_schema_checked() -> None:
    ok = _with("net_classes", entry("NC_W", nets=["VCC"], track_width_mm=0.4, clearance_mm=0.2))
    assert "schema" not in codes(check(ok, ctx()))
    bads: list[dict[str, Any]] = [{"track_width_mm": 0}, {"clearance_mm": -1}, {"track_width_mm": "wide"}]
    for bad in bads:
        found = check(_with("net_classes", entry("NC_W", nets=["VCC"], **bad)), ctx())
        key = next(iter(bad))
        assert any(f.code == "schema" and f.path.endswith(f".{key}") for f in found), bad


def test_clean_keepouts_have_no_findings() -> None:
    d = _with(
        "keepouts",
        entry("KO_A", rule_area="KO", forbid=["track", "via"], layers=["F.Cu"]),
        entry("KO_B", courtyard_of="J_IN", forbid=["track", "zone"]),
    )
    assert codes(check(d, ctx())) == ["priorities-missing"]


def test_keepout_needs_exactly_one_area_and_something_to_forbid() -> None:
    cases: list[dict[str, Any]] = [
        {"forbid": ["track"]},
        {"rule_area": "KO", "courtyard_of": "J_IN", "forbid": ["track"]},
        {"rule_area": "KO", "forbid": []},
        {"rule_area": "KO", "forbid": ["copper"]},
        {"rule_area": "it's", "forbid": ["track"]},
        {"rule_area": "KO", "forbid": ["track"], "extra": 1},
    ]
    for fields in cases:
        found = check(_with("keepouts", entry("KO_X", **fields)), ctx())
        assert "schema" in codes(found), fields


def test_keepout_semantic_checks() -> None:
    d = _with(
        "keepouts",
        entry("KO_MISS", "approved", rule_area="NOPE", forbid=["track"]),
        entry("KO_SELF", courtyard_of="J_IN", forbid=["pad", "track"]),
        entry("KO_PART", courtyard_of="NOBODY", forbid=["track"]),
        entry("KO_SAME", rule_area="KO", forbid=["footprint"]),
    )
    found = {(f.code, f.entry) for f in check(d, ctx())}
    assert ("unknown-rule-area", "keepouts/KO_MISS") in found
    assert ("keepout-forbid-self", "keepouts/KO_SELF") in found
    assert ("unknown-name", "keepouts/KO_PART") in found
    assert ("keepout-redundant", "keepouts/KO_SAME") in found
    sev = {f.code: f.severity for f in check(d, ctx()) if f.entry == "keepouts/KO_MISS"}
    assert sev["unknown-rule-area"] == "error"  # approved entries are errors, proposed ones warnings
