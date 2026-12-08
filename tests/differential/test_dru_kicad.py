"""Compiled KiCad rules against the real kicad-cli: they load, and a violation of each kind is reported.

kicad-cli drops a whole rules file silently on a syntax error, so every check here asserts the canary rule
fired (the file was read) before it looks at any other rule.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from copperlint.intent.dru import compile_dru, merge_block, remove_block
from copperlint.io.kicad_file.kicad_cli import KicadCli, locate_kicad_cli
from copperlint.io.kicad_file.reader import load_board
from copperlint.pipeline import load_fab
from copperlint.tools.dru_cli import CheckResult, check_rules

pytestmark = pytest.mark.kicad

ROOT = Path(__file__).resolve().parents[2]
BOARDS = {
    "hasp-switchplate": "HASwitchPlate",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "n0183to2k": "n0183to2k",
}
FAB2 = "jlcpcb_2l_std@2026-12"

if locate_kicad_cli() is None:
    pytest.skip("kicad-cli not found", allow_module_level=True)


def _board(name: str) -> Path:
    return ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb"


@pytest.fixture(scope="module")
def cli() -> KicadCli:
    return KicadCli()


def _prov() -> dict[str, Any]:
    return {"by": "human"}


def _intent(**sections: Any) -> dict[str, Any]:
    return {"schema": "copperlint/intent@0", "project": {"name": "t"}, **sections}


def _run(
    cli: KicadCli, board: Path, intent: dict[str, Any], fab: Any, user: str | None = None
) -> CheckResult:
    static = load_board(board).static
    res = compile_dru(intent, fab, static)
    text = merge_block(user, res.block)
    cr = check_rules(board, text, cli=cli)
    assert cr.syntax == ()
    assert cr.loaded, f"KiCad did not read the rules file:\n{text}"
    return cr


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_fab_rules_load_on_the_committed_boards(cli: KicadCli, name: str) -> None:
    _run(cli, _board(name), {}, load_fab(FAB2))


def test_a_syntax_error_drops_the_file_and_the_canary_shows_it(cli: KicadCli) -> None:
    cr = check_rules(_board("n0183to2k"), "(version 1)\n(rule bad (constraint nosuch (min 1mm)))\n", cli=cli)
    assert cr.loaded is False


def _strict_fab(keep: tuple[str, ...] = ()) -> dict[str, Any]:
    """The real profile with every hard minimum raised to 9 mm, except the keys named in ``keep``."""
    fab = copy.deepcopy(load_fab(FAB2))
    for key, row in fab["values"].items():
        if "hard_min" in row and not key.startswith(keep):
            row["hard_min"] = 9.0
    return fab


def test_every_kind_of_fab_rule_reports_a_violation(cli: KicadCli) -> None:
    board = _board("n0183to2k")
    cr = _run(cli, board, {}, _strict_fab())
    expected = {
        "copperlint_fab_track_width",
        "copperlint_fab_clearance",
        "copperlint_fab_pad_clearance",
        "copperlint_fab_via_diameter",
        "copperlint_fab_via_drill",
        "copperlint_fab_annular",
        "copperlint_fab_hole_to_hole",
        "copperlint_fab_via_hole_to_hole",
        "copperlint_fab_edge_clearance",
        "copperlint_fab_silk_text_height",
        "copperlint_fab_silk_text_thickness",
    }
    missing = expected - set(cr.hits)
    assert not missing, f"no violation reported for {sorted(missing)}; got {sorted(cr.hits)}"


def test_hole_to_track_rules_report_a_violation(cli: KicadCli) -> None:
    # a global 9 mm clearance would report every pair as a clearance violation first, so keep those real
    fab = _strict_fab(keep=("min_clearance", "min_smd_pad", "min_pad_hole", "min_via_hole_to_hole"))
    cr = _run(cli, _board("n0183to2k"), {}, fab)
    for name in ("via_hole_to_track", "pth_to_track", "npth_to_track"):
        assert cr.hits.get(f"copperlint_fab_{name}", 0) > 0, (name, sorted(cr.hits))


def test_intent_rules_report_violations(cli: KicadCli) -> None:
    intent = _intent(
        net_classes=[
            {
                "id": "PWR",
                "nets": ["+12V"],
                "max_current_a": 8.0,
                "provenance": _prov(),
                "status": "approved",
            }
        ],
        matched_groups=[
            {
                "id": "CAN",
                "nets": ["/CANH", "/CANL"],
                "max_skew_mm": 0.01,
                "max_length_mm": 5,
                "provenance": _prov(),
                "status": "approved",
            }
        ],
    )
    cr = _run(cli, _board("n0183to2k"), intent, load_fab(FAB2))
    assert cr.hits.get("copperlint_current_outer_2870um", 0) > 0 or any(
        n.startswith("copperlint_current_outer") for n in cr.hits
    )
    assert cr.hits.get("copperlint_group_CAN_skew", 0) >= 1
    assert cr.hits.get("copperlint_group_CAN_length", 0) >= 1


def test_diff_pair_rules_fire_on_a_recognised_pair(cli: KicadCli, tmp_path: Path) -> None:
    src = _board("n0183to2k").read_text(encoding="utf-8")
    board = tmp_path / "pair.kicad_pcb"
    board.write_text(src.replace('"/CANH"', '"/CAN+"').replace('"/CANL"', '"/CAN-"'), encoding="utf-8")
    intent = _intent(
        diff_pairs=[
            {
                "id": "CAN",
                "p": "/CAN+",
                "n": "/CAN-",
                "gap_mm": 5.0,
                "max_uncoupled_mm": 0.001,
                "max_skew_mm": 0.001,
                "provenance": _prov(),
                "status": "approved",
            }
        ]
    )
    cr = _run(cli, board, intent, None)
    assert cr.hits.get("diff_pair_gap_out_of_range", 0) > 0
    assert cr.hits.get("diff_pair_uncoupled_length_too_long", 0) > 0
    assert cr.hits.get("copperlint_pair_CAN_skew", 0) >= 1


def test_the_users_own_rules_still_run_beside_the_block(cli: KicadCli) -> None:
    cond = "A.Type == 'Pad' && B.Type == 'Pad'"
    user = "(version 1)\n" + f'(rule mine (constraint clearance (min 5mm)) (condition "{cond}"))\n'
    cr = _run(cli, _board("n0183to2k"), {}, load_fab(FAB2), user)
    assert cr.hits.get("mine", 0) > 0
    static = load_board(_board("n0183to2k")).static
    merged = merge_block(user, compile_dru({}, load_fab(FAB2), static).block)
    assert remove_block(merged) == user


def _board_with_rule_area(tmp: Path, name: str = "kz1") -> Path:
    """A copy of n0183to2k with a rule area (every flag allowed, so only copperlint rules judge it) over the
    whole board."""
    text = _board("n0183to2k").read_text(encoding="utf-8")
    zone = (
        f'\t(zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (uuid "00000000-0000-0000-0000-00000000k001") '
        f'(name "{name}") (hatch edge 0.5) (connect_pads (clearance 0)) (min_thickness 0.25)'
        " (keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour allowed) (footprints allowed))"
        " (fill (thermal_gap 0.5) (thermal_bridge_width 0.5))"
        " (polygon (pts (xy 90 70) (xy 210 70) (xy 210 170) (xy 90 170))))\n"
    )
    i = text.rstrip().rfind(")")
    out = tmp / "ra.kicad_pcb"
    out.write_text(text[:i] + zone + text[i:], encoding="utf-8")
    return out


def _keepout(eid: str, **kw: Any) -> dict[str, Any]:
    return {"id": eid, "provenance": _prov(), "status": "approved", "forbid": ["track"], **kw}


def test_net_class_width_and_clearance_report_violations(cli: KicadCli) -> None:
    intent = _intent(
        net_classes=[
            {
                "id": "PWR",
                "nets": ["+12V"],
                "track_width_mm": 9.0,
                "clearance_mm": 9.0,
                "provenance": _prov(),
                "status": "approved",
            }
        ]
    )
    cr = _run(cli, _board("n0183to2k"), intent, load_fab(FAB2))
    assert cr.hits.get("copperlint_class_PWR_track_width", 0) >= 1, sorted(cr.hits)
    assert cr.hits.get("copperlint_class_PWR_clearance", 0) >= 1, sorted(cr.hits)


def test_keepout_over_a_rule_area_and_a_courtyard_report_violations(cli: KicadCli, tmp_path: Path) -> None:
    board = _board_with_rule_area(tmp_path)
    intent = _intent(
        keepouts=[
            _keepout("AREA", rule_area="kz1", forbid=["track", "via"]),
            _keepout("AREA_B", rule_area="kz1", layers=["B.Cu"]),
            _keepout("COURT", courtyard_of="J1", forbid=["track", "via", "zone"]),
        ]
    )
    cr = _run(cli, board, intent, load_fab(FAB2))
    for name in ("copperlint_keepout_AREA", "copperlint_keepout_AREA_B_B_Cu", "copperlint_keepout_COURT"):
        assert cr.hits.get(name, 0) >= 1, (name, sorted(cr.hits))


def test_a_keepout_naming_no_rule_area_is_not_emitted(cli: KicadCli, tmp_path: Path) -> None:
    board = _board_with_rule_area(tmp_path)
    intent = _intent(keepouts=[_keepout("GONE", rule_area="nosuch")])
    res = compile_dru(intent, load_fab(FAB2), load_board(board).static)
    assert "keepout" not in res.block
    assert [s.origin for s in res.skipped if "no rule area" in s.reason] == ["keepouts/GONE"]
    _run(cli, board, intent, load_fab(FAB2))
