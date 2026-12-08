"""Interface profiles: every packaged profile expands into valid, proposed, cited entries."""

from __future__ import annotations

from typing import Any

import pytest

from copperlint.intent.lint import schema_findings
from copperlint.intent.merge import merge_proposal
from copperlint.intent.profiles import ProfileError, expand, parse_ref
from copperlint.io.profile_loader import list_profiles, load_profile

NETS = frozenset({"DP", "DM", "TXP", "TXN", "SCK", "MOSI", "OTHER"})
PROV = {"by": "human"}


def iface(profile: str, **kw: Any) -> dict[str, Any]:
    return {"id": "i1", "profile": profile, "status": "approved", "provenance": PROV, **kw}


def test_every_profile_loads_with_version_and_citations() -> None:
    refs = list_profiles()
    assert len(refs) >= 8
    for ref in refs:
        p = load_profile(ref)
        assert p["schema"] == "copperlint/profile@0" and f"builtin:{p['name']}@{p['version']}" == ref
        for key, v in p.get("values", {}).items():
            assert v["confidence"] in ("primary", "secondary", "practice"), (ref, key)
            assert v["citations"], (ref, key)
            for c in v["citations"]:
                assert len(c["quote"]) >= 12 and len(c["ref_text"]) <= 200


def test_usb2_expands_to_proposed_entries_with_citations() -> None:
    e = expand(
        load_profile("builtin:usb2@1"),
        iface(
            "builtin:usb2@1",
            bind={"pairs": [{"p": "DP", "n": "DM"}]},
            params={"max_skew_mm": 1.0, "max_esd_distance_mm": 8},
        ),
        known_nets=NETS,
    )
    (nc,) = e.entries["net_classes"]
    assert (nc["diff_impedance_ohm"], nc["impedance_tol_pct"], nc["kind"]) == (90, 15, "high_speed")
    assert nc["status"] == "proposed" and nc["provenance"]["by"] == "policy" and nc["citations"]
    assert [d["status"] for d in e.entries["diff_pairs"]] == ["proposed"]
    lims = {(x["rule"], x["param"], x["on"]["net"]) for x in e.entries["limits"]}
    assert ("DIFF-COUPLE", "max_skew_mm", "DP") in lims and ("ESD-FIRST", "max_dist_mm", "DM") in lims
    assert e.incomplete == ()
    assert schema_findings(e.draft("t")) == []


def test_missing_implementation_values_are_listed_not_guessed() -> None:
    e = expand(
        load_profile("builtin:usb2@1"),
        iface("builtin:usb2@1", bind={"pairs": [{"p": "DP", "n": "DM"}]}),
        known_nets=NETS,
    )
    assert len(e.incomplete) == 2 and "max_skew_mm" in e.incomplete[0]
    assert {x["param"] for x in e.entries.get("limits", [])} <= {"check_unprotected"}  # nothing guessed


def test_disputed_tolerance_is_a_required_input_not_shipped() -> None:
    p = load_profile("builtin:usb3@1")
    e = expand(p, iface("builtin:usb3@1", bind={"pairs": [{"p": "TXP", "n": "TXN"}]}), known_nets=NETS)
    (nc,) = e.entries["net_classes"]
    assert nc["diff_impedance_ohm"] == 90 and "impedance_tol_pct" not in nc
    assert any("impedance_tol_pct" in s for s in e.incomplete)
    e2 = expand(
        p,
        iface(
            "builtin:usb3@1",
            bind={"pairs": [{"p": "TXP", "n": "TXN"}]},
            params={"impedance_tol_pct": 10, "max_skew_mm": 0.2},
        ),
        known_nets=NETS,
    )
    assert e2.entries["net_classes"][0]["impedance_tol_pct"] == 10 and e2.incomplete == ()


@pytest.mark.parametrize(("gen", "lo", "hi"), [(2, 75, 200), (3, 176, 265)])
def test_pcie_cap_window_follows_the_generation(gen: int, lo: int, hi: int) -> None:
    e = expand(
        load_profile("builtin:pcie@1"),
        iface("builtin:pcie@1", bind={"pairs": [{"p": "TXP", "n": "TXN"}]}, params={"gen": gen}),
        known_nets=NETS,
    )
    got = {
        x["param"]: x["value"]
        for x in e.entries["limits"]
        if x["rule"] == "ACCAP-POS" and x["on"]["net"] == "TXP"
    }
    assert got == {"min_cap_nf": lo, "max_cap_nf": hi}
    assert all(x["citations"] for x in e.entries["limits"] if x["rule"] == "ACCAP-POS")
    assert schema_findings(e.draft("t")) == []


def test_pcie_without_generation_is_incomplete() -> None:
    e = expand(
        load_profile("builtin:pcie@1"),
        iface("builtin:pcie@1", bind={"pairs": [{"p": "TXP", "n": "TXN"}]}),
        known_nets=NETS,
    )
    assert any("needs gen" in s for s in e.incomplete)


def test_spi_makes_length_constraints_only_from_given_values() -> None:
    p = load_profile("builtin:spi@1")
    e = expand(
        p,
        iface("builtin:spi@1", bind={"nets": ["SCK", "MOSI"]}, params={"max_length_mm": 60}),
        known_nets=NETS,
    )
    assert [c["net"] for c in e.entries["constraints"]] == ["MOSI", "SCK"]
    assert "diff_impedance_ohm" not in e.entries["net_classes"][0]
    assert schema_findings(e.draft("t")) == []


def test_errors() -> None:
    p = load_profile("builtin:usb2@1")
    with pytest.raises(ProfileError):
        expand(p, iface("builtin:usb2@1", bind={"pairs": [{"p": "DP", "n": "NOPE"}]}), known_nets=NETS)
    with pytest.raises(ProfileError):
        expand(p, iface("builtin:usb2@1", bind={}), known_nets=NETS)
    with pytest.raises(ProfileError):
        parse_ref("usb2")
    with pytest.raises(ProfileError):
        load_profile("builtin:nope@1")
    with pytest.raises(ProfileError):
        load_profile("builtin:usb2@9")


def test_existing_pair_is_not_proposed_again_and_merge_keeps_proposed() -> None:
    e = expand(
        load_profile("builtin:ethernet_mdi@1"),
        iface("builtin:ethernet_mdi@1", bind={"pairs": [{"p": "DP", "n": "DM"}]}, params={"max_skew_mm": 2}),
        known_nets=NETS,
        existing_pairs=frozenset({frozenset(("DP", "DM"))}),
    )
    assert "diff_pairs" not in e.entries
    base = {"schema": "copperlint/intent@0", "project": {"name": "t"}}
    res = merge_proposal(base, e.draft("t"))
    assert res.refused == [] and res.added
    assert all(x["status"] == "proposed" for sec in ("net_classes", "limits") for x in res.doc[sec])


def test_esd_section_proposes_the_unprotected_check_per_bound_net() -> None:
    e = expand(
        load_profile("builtin:usb2@1"),
        iface("builtin:usb2@1", bind={"pairs": [{"p": "DP", "n": "DM"}]}, params={"max_skew_mm": 1.0}),
        known_nets=NETS,
    )
    lims = {
        (x["rule"], x["param"], x["on"]["net"]): x for x in e.entries["limits"] if x["rule"] == "ESD-FIRST"
    }
    assert set(lims) == {("ESD-FIRST", "check_unprotected", "DP"), ("ESD-FIRST", "check_unprotected", "DM")}
    assert all(x["value"] is True and x["status"] == "proposed" for x in lims.values())
    assert schema_findings(e.draft("t")) == []
    # profiles of internal buses do not mark anything external
    e2 = expand(
        load_profile("builtin:spi@1"),
        iface("builtin:spi@1", bind={"nets": ["SCK", "MOSI"]}),
        known_nets=NETS,
    )
    assert not [x for x in e2.entries.get("limits", []) if x["param"] == "check_unprotected"]


def test_optional_esd_capacitance_budget_is_used_when_given_and_never_demanded() -> None:
    p = {"pairs": [{"p": "DP", "n": "DM"}]}
    plain = expand(load_profile("builtin:usb2@1"), iface("builtin:usb2@1", bind=p), known_nets=NETS)
    assert not any("max_esd_cap_pf" in line for line in plain.incomplete)
    given = expand(
        load_profile("builtin:usb2@1"),
        iface("builtin:usb2@1", bind=p, params={"max_skew_mm": 1.0, "max_esd_cap_pf": 3.5}),
        known_nets=NETS,
    )
    caps = [x for x in given.entries["limits"] if x["rule"] == "ESD-CAP"]
    assert {(x["param"], x["value"], x["on"]["net"]) for x in caps} == {
        ("max_cap_pf", 3.5, "DP"),
        ("max_cap_pf", 3.5, "DM"),
    }


def test_hdmi_profile_ships_impedance_and_asks_for_the_disputed_tolerance() -> None:
    e = expand(
        load_profile("builtin:hdmi@1"),
        iface("builtin:hdmi@1", bind={"pairs": [{"p": "TXP", "n": "TXN"}]}),
        known_nets=NETS,
    )
    (nc,) = e.entries["net_classes"]
    assert nc["diff_impedance_ohm"] == 100 and "impedance_tol_pct" not in nc and nc["citations"]
    assert len(e.incomplete) == 2


def test_multi_gigabit_profiles_propose_the_tight_return_via_radius() -> None:
    for name in ("pcie", "usb3", "jesd204"):
        ref = f"builtin:{name}@1"
        e = expand(
            load_profile(ref),
            iface(ref, bind={"pairs": [{"p": "TXP", "n": "TXN"}]}, params={"gen": 3}),
            known_nets=NETS,
        )
        rv = [x for x in e.entries["limits"] if x["rule"] == "RET-VIA"]
        assert {(x["param"], x["value"], x["on"]["net"]) for x in rv} == {
            ("max_return_via_mm", 1.27, "TXP"),
            ("max_return_via_mm", 1.27, "TXN"),
        }
        assert all(x["status"] == "proposed" and x["citations"] for x in rv)
        assert schema_findings(e.draft("t")) == []


def test_other_classes_keep_the_default_radius() -> None:
    for name in ("usb2", "lvds", "spi"):
        ref = f"builtin:{name}@1"
        body = load_profile(ref)
        assert "limit_values" not in body


def test_lane_skew_input_proposes_a_delay_group_over_the_positive_nets() -> None:
    ref = "builtin:jesd204@1"
    e = expand(
        load_profile(ref),
        iface(
            ref,
            bind={"pairs": [{"p": "DP", "n": "DM"}, {"p": "TXP", "n": "TXN"}]},
            params={"max_lane_skew_ps": 12.5},
        ),
        known_nets=NETS,
    )
    (g,) = e.entries["matched_groups"]
    assert g["nets"] == ["DP", "TXP"] and g["max_delay_skew_ps"] == 12.5 and g["status"] == "proposed"
    assert schema_findings(e.draft("t")) == []
    none = expand(load_profile(ref), iface(ref, bind={"pairs": [{"p": "DP", "n": "DM"}]}), known_nets=NETS)
    assert "matched_groups" not in none.entries
