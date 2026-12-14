"""The KiCad custom-rule compiler: what it emits, how the managed block merges into a user's file."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from routed_path_support import BoardSpec

from copperlint.cli import main
from copperlint.core.model import BoardStatic
from copperlint.intent.dru import (
    CANARY_NAME,
    DruError,
    DruOptions,
    check_syntax,
    compile_dru,
    find_block,
    fmt_mm,
    merge_block,
    pair_base,
    remove_block,
    with_canary,
)
from copperlint.io.kicad_file.reader import load_board
from copperlint.pipeline import load_fab

ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"
FAB2 = "jlcpcb_2l_std@2026-12"


@pytest.fixture(scope="module")
def static() -> BoardStatic:
    return load_board(BOARD).static


def _prov() -> dict[str, Any]:
    return {"by": "human"}


def _intent(**sections: Any) -> dict[str, Any]:
    return {"schema": "copperlint/intent@0", "project": {"name": "t"}, **sections}


def _nc(eid: str, nets: list[str], amps: float, status: str = "approved") -> dict[str, Any]:
    return {"id": eid, "nets": nets, "max_current_a": amps, "provenance": _prov(), "status": status}


# --------------------------------------------------------------------------- formatting


@pytest.mark.parametrize(
    ("nm", "text"),
    [(0, "0mm"), (100_000, "0.1mm"), (150_000, "0.15mm"), (1_000_000, "1mm"), (2_540_001, "2.540001mm")],
)
def test_fmt_mm(nm: int, text: str) -> None:
    assert fmt_mm(nm) == text


@pytest.mark.parametrize(
    ("p", "n", "base"),
    [
        ("/CAN+", "/CAN-", "/CAN"),
        ("/CAN_P", "/CAN_N", "/CAN_"),
        ("/CANP", "/CANN", "/CAN"),
        ("/CAN1+", "/CAN1-", "/CAN1"),
        ("/CAN+1", "/CAN-1", "/CAN"),
        ("USB_D+", "USB_D-", "USB_D"),
        ("/CAN-", "/CAN+", "/CAN"),
        ("/CANH", "/CANL", None),
        ("/CANp", "/CANn", None),
        ("/CAN+", "/CAN-1", None),
        ("/AP", "/BN", None),
    ],
)
def test_pair_base_matches_kicad(p: str, n: str, base: str | None) -> None:
    assert pair_base(p, n) == base


# --------------------------------------------------------------------------- compiler


def test_fab_only_is_deterministic_and_loadable_text(static: BoardStatic) -> None:
    fab = load_fab(FAB2)
    a = compile_dru({}, fab, static)
    b = compile_dru({}, fab, static)
    assert a.block == b.block
    assert a.block.startswith("# copperlint:begin 1 body-sha256=")
    assert check_syntax(a.block) == []
    names = a.rule_names
    assert len(names) == len(set(names)) and "copperlint_fab_track_width" in names
    assert "(constraint track_width (min 0.1mm))" in a.block
    assert find_block(a.block) is not None


def test_only_approved_entries_compile(static: BoardStatic) -> None:
    intent = _intent(net_classes=[_nc("A", ["+12V"], 2.0), _nc("B", ["+5V"], 2.0, "proposed")])
    res = compile_dru(intent, None, static)
    assert "+12V" in res.block and "+5V" not in res.block
    assert res.ignored == ("net_classes/B",)


def test_current_width_is_ipc_and_never_below_fab(static: BoardStatic) -> None:
    fab = load_fab(FAB2)
    low = compile_dru(_intent(net_classes=[_nc("A", ["+12V"], 0.001)]), fab, static)
    assert "(min 0.1mm)" in next(r.text for r in low.rules if r.name.startswith("copperlint_current_outer"))
    big = compile_dru(_intent(net_classes=[_nc("A", ["+12V"], 3.0)]), fab, static)
    outer = next(r.text for r in big.rules if "current_outer" in r.name)
    inner_present = any("current_inner" in r.name for r in big.rules)
    assert "(severity warning) (layer outer)" in outer
    assert not inner_present  # a 2-layer board has no inner layer
    # 3 A, 10 C rise, 35 um copper, external: IPC-2221 gives 1.1 mm to 1.3 mm
    width = float(outer.split("(min ")[1].split("mm")[0])
    assert 1.0 < width < 1.4


def test_unknown_net_and_bad_chars_are_skipped_not_emitted(static: BoardStatic) -> None:
    intent = _intent(net_classes=[_nc("A", ["+12V", "NOPE", "a'b"], 1.0)])
    res = compile_dru(intent, None, static)
    assert "NOPE" not in res.block and "a'b" not in res.block
    assert {s.origin for s in res.skipped} == {"net_classes/A"} and len(res.skipped) == 2


def test_current_path_resolves_pins_to_a_net(static: BoardStatic) -> None:
    fp = next(f for f in static.footprints if any(p.net == "+12V" for p in f.pads))
    pad = next(p for p in fp.pads if p.net == "+12V")
    token = f"{fp.ref}.{pad.number}"
    intent = _intent(
        current_paths=[
            {
                "id": "CP",
                "from": token,
                "to": token,
                "current_a": 2.0,
                "provenance": _prov(),
                "status": "approved",
            }
        ]
    )
    res = compile_dru(intent, None, static)
    assert "A.NetName == '+12V'" in res.block


def test_pair_rules_need_a_pair_name_and_skew_works_with_net_names(static: BoardStatic) -> None:
    dp = {
        "id": "DP",
        "p": "/CANH",
        "n": "/CANL",
        "gap_mm": 0.2,
        "max_skew_mm": 0.5,
        "max_uncoupled_mm": 3,
        "provenance": _prov(),
        "status": "approved",
    }
    res = compile_dru(_intent(diff_pairs=[dp]), None, static)
    assert res.rule_names == ("copperlint_pair_DP_skew",)
    assert any("not a pair name KiCad recognises" in s.reason for s in res.skipped)
    # a recognised pair name (no board: net existence is not checked)
    plus = {**dp, "p": "CLK+", "n": "CLK-"}
    res2 = compile_dru(_intent(diff_pairs=[plus]), None, None)
    assert "diff_pair_gap (min 0.18mm) (max 0.3mm)" in res2.block
    assert "A.inDiffPair('" in res2.block and "diff_pair_uncoupled (max 3mm)" in res2.block


def test_matched_group_chain_is_skipped_and_strictest_limit_comes_last(static: BoardStatic) -> None:
    groups = [
        {
            "id": "G1",
            "nets": ["/CANH", "/CANL"],
            "max_skew_mm": 2.0,
            "provenance": _prov(),
            "status": "approved",
        },
        {
            "id": "G2",
            "nets": ["/CANH", "/CANL"],
            "max_skew_mm": 0.1,
            "provenance": _prov(),
            "status": "approved",
        },
        {
            "id": "G3",
            "nets": ["/CANH", "/CANL"],
            "max_skew_mm": 1.0,
            "provenance": _prov(),
            "status": "approved",
        },
    ]
    res = compile_dru(_intent(matched_groups=groups), None, static)
    skews = [n for n in res.rule_names if n.endswith("_skew")]
    assert skews == ["copperlint_group_G1_skew", "copperlint_group_G3_skew", "copperlint_group_G2_skew"]


def test_unmapped_sections_are_listed(static: BoardStatic) -> None:
    anchors = [{"id": "A", "component": "J1", "edge": "W", "provenance": _prov(), "status": "approved"}]
    res = compile_dru(_intent(anchors=anchors), None, static)
    assert [s.origin for s in res.skipped] == ["anchors"]


def test_copper_weight_selects_fab_keys(static: BoardStatic) -> None:
    fab = load_fab(FAB2)
    two = compile_dru({}, fab, static, DruOptions(copper_oz=2.0))
    assert "(constraint track_width (min 0.16mm))" in two.block


def test_rule_names_are_unique_even_when_ids_collide(static: BoardStatic) -> None:
    mk = lambda i: {  # noqa: E731
        "id": i,
        "nets": ["/CANH", "/CANL"],
        "max_length_mm": 50,
        "provenance": _prov(),
        "status": "approved",
    }
    res = compile_dru(_intent(matched_groups=[mk("A-B"), mk("A_B")]), None, static)
    assert len(set(res.rule_names)) == len(res.rule_names) == 2
    assert all(f"(rule {r.name} " in r.text for r in res.rules)


def _cls(eid: str, nets: list[str], **fields: Any) -> dict[str, Any]:
    return {"id": eid, "nets": nets, "provenance": _prov(), "status": "approved", **fields}


def test_class_width_and_clearance_compile_per_net_class(static: BoardStatic) -> None:
    intent = _intent(net_classes=[_cls("PWR", ["+12V", "+5V"], track_width_mm=0.5, clearance_mm=0.3)])
    res = compile_dru(intent, load_fab(FAB2), static)
    by = {r.name: r.text for r in res.rules}
    w, c = by["copperlint_class_PWR_track_width"], by["copperlint_class_PWR_clearance"]
    assert "track_width (min 0.5mm)" in w and "A.NetName == '+12V'" in w and "A.NetName == '+5V'" in w
    assert "clearance (min 0.3mm)" in c
    assert next(r.origin for r in res.rules if r.name.endswith("PWR_clearance")) == "net_classes/PWR"


def test_class_values_below_the_fab_minimum_are_raised_and_noted(static: BoardStatic) -> None:
    fab = load_fab(FAB2)
    res = compile_dru(_intent(net_classes=[_cls("P", ["+12V"], track_width_mm=0.01)]), fab, static)
    glob = next(r.text for r in res.rules if r.name == "copperlint_fab_track_width")
    fab_w = glob.split("(min ")[1].split(")")[0]
    mine = next(r.text for r in res.rules if r.name == "copperlint_class_P_track_width")
    assert f"(min {fab_w})" in mine
    assert any("raised to it" in n for n in res.notes)


def test_stricter_class_value_comes_last_and_current_width_never_undercuts_it(static: BoardStatic) -> None:
    intent = _intent(
        net_classes=[
            _cls("BIG", ["+12V"], track_width_mm=2.0, max_current_a=0.01),
            _cls("SMALL", ["+12V"], track_width_mm=0.4),
        ]
    )
    res = compile_dru(intent, load_fab(FAB2), static)
    names = res.rule_names
    assert names.index("copperlint_class_SMALL_track_width") < names.index("copperlint_class_BIG_track_width")
    outer = next(r.text for r in res.rules if "current_outer" in r.name)
    assert "(min 2mm)" in outer and names.index("copperlint_class_BIG_track_width") < names.index(
        next(r.name for r in res.rules if "current_outer" in r.name)
    )


def test_unapproved_class_values_are_not_compiled(static: BoardStatic) -> None:
    nc = _cls("P", ["+12V"], track_width_mm=0.5)
    nc["status"] = "proposed"
    res = compile_dru(_intent(net_classes=[nc]), None, static)
    assert "class_P" not in res.block and res.ignored == ("net_classes/P",)


def _area_board(static: BoardStatic) -> BoardStatic:
    import dataclasses

    from copperlint.core.model import Polygon, RuleArea

    ring = Polygon(np.array([[0, 0], [1_000_000, 0], [1_000_000, 1_000_000], [0, 1_000_000]]))
    area = RuleArea("kz1", ("B.Cu", "F.Cu"), ring, ("tracks",))
    return dataclasses.replace(static, rule_areas=(area,))


def _ko(eid: str, **fields: Any) -> dict[str, Any]:
    return {"id": eid, "provenance": _prov(), "status": "approved", "forbid": ["via", "track"], **fields}


def test_keepout_rule_area_and_courtyard_compile(static: BoardStatic) -> None:
    board = _area_board(static)
    intent = _intent(
        keepouts=[_ko("A", rule_area="kz1", layers=["F.Cu", "B.Cu"]), _ko("C", courtyard_of="J1")]
    )
    res = compile_dru(intent, None, board)
    by = {r.name: r.text for r in res.rules}
    assert by["copperlint_keepout_A_B_Cu"] == (
        '(rule copperlint_keepout_A_B_Cu (layer "B.Cu") (constraint disallow track via) '
        "(condition \"(A.Type == 'Track' || A.Type == 'Via') && A.intersectsArea('kz1')\"))"
    )
    assert '(layer "F.Cu")' in by["copperlint_keepout_A_F_Cu"]
    assert by["copperlint_keepout_C"].endswith("&& A.intersectsCourtyard('J1')\"))")
    one = compile_dru(_intent(keepouts=[_ko("S", rule_area="kz1", forbid=["zone"])]), None, board)
    assert "(condition \"A.Type == 'Zone' && A.intersectsArea('kz1')\")" in one.rules[0].text
    assert compile_dru(intent, None, board).block == res.block  # deterministic


def test_keepouts_that_cannot_be_judged_are_skipped_with_a_reason(static: BoardStatic) -> None:
    board = _area_board(static)
    intent = _intent(
        keepouts=[
            _ko("MISSING", rule_area="nosuch"),
            _ko("SELF", courtyard_of="J1", forbid=["pad"]),
            _ko("NOPART", courtyard_of="ZZ99"),
            _ko("LAYER", rule_area="kz1", layers=["In9.Cu"]),
            _ko("OK", rule_area="kz1"),
        ]
    )
    res = compile_dru(intent, None, board)
    assert res.rule_names == ("copperlint_keepout_OK",)
    assert {s.origin for s in res.skipped} == {
        f"keepouts/{x}" for x in ("MISSING", "SELF", "NOPART", "LAYER")
    }
    nb = compile_dru(_intent(keepouts=[_ko("A", rule_area="kz1")]), None, None)
    assert nb.rules == () and "no board" in nb.skipped[0].reason


# --------------------------------------------------------------------------- the managed block in a file

USER = "(version 1)\n# mine\n(rule mine (constraint clearance (min 0.3mm)) (condition \"A.Type == 'Via'\"))\n"


def _block(tag: str = "x") -> str:
    from copperlint.intent.dru import wrap_block

    return wrap_block(f"(rule {tag} (constraint track_width (min 0.2mm)))\n")


def test_new_file_and_insert_after_version_line() -> None:
    assert merge_block(None, _block()) == "(version 1)\n" + _block()
    out = merge_block(USER, _block())
    assert out.startswith("(version 1)\n# copperlint:begin")
    assert out.endswith(
        "# mine\n(rule mine (constraint clearance (min 0.3mm)) (condition \"A.Type == 'Via'\"))\n"
    )
    assert remove_block(out) == USER


def test_replace_in_place_keeps_every_byte_outside() -> None:
    first = merge_block(USER + "# after\n", _block("a"))
    second = merge_block(first, _block("b"))
    assert "(rule b " in second and "(rule a " not in second
    assert remove_block(second) == USER + "# after\n"
    assert merge_block(second, _block("b")) == second  # idempotent


def test_crlf_files_keep_their_line_ends() -> None:
    user = USER.replace("\n", "\r\n")
    out = merge_block(user, _block())
    assert "\n" not in out.replace("\r\n", "")
    assert remove_block(out) == user
    again = merge_block(out, _block("z"))
    assert remove_block(again) == user and "\n" not in again.replace("\r\n", "")


def test_leading_comments_before_the_version_line_are_kept() -> None:
    user = "# header\n\n(version 1)\n(rule r (constraint clearance (min 1mm)))\n"
    out = merge_block(user, _block())
    assert out.index("(version 1)") < out.index("copperlint:begin")
    assert remove_block(out) == user


def test_hand_edited_block_is_refused_unless_forced() -> None:
    out = merge_block(USER, _block())
    edited = out.replace("0.2mm", "0.9mm")
    with pytest.raises(DruError, match="edited by hand"):
        merge_block(edited, _block("n"))
    forced = merge_block(edited, _block("n"), force=True)
    assert remove_block(forced) == USER


@pytest.mark.parametrize(
    "bad",
    [
        "(version 1)\n# copperlint:begin 1 body-sha256=0000000000000000\n",
        "(version 1)\n# copperlint:end\n",
        "(version 1)\n# copperlint:end\n# copperlint:begin 1\n",
        "(version 1)\n" + "# copperlint:begin 1\n# copperlint:end\n" * 2,
    ],
)
def test_broken_markers_are_refused(bad: str) -> None:
    with pytest.raises(DruError):
        merge_block(bad, _block())


def test_file_without_version_header_is_refused() -> None:
    with pytest.raises(DruError, match="version 1"):
        merge_block("(rule r (constraint clearance (min 1mm)))\n", _block())


def test_canary_is_appended_on_its_own_line() -> None:
    assert with_canary("(version 1)").splitlines()[1].startswith(f"(rule {CANARY_NAME} ")
    assert check_syntax(with_canary(USER)) == []
    assert check_syntax("(rule a (b)") != [] and check_syntax('(rule "a)') != []


_user_rule = st.sampled_from(
    [
        "(rule a (constraint clearance (min 1mm)))\n",
        "# comment\n",
        "\n",
        "(rule b (constraint track_width (min 0.2mm)) (condition \"A.NetName == 'X'\"))\n",
    ]
)


@settings(max_examples=50, deadline=None)
@given(
    before=st.lists(_user_rule, max_size=4),
    after=st.lists(_user_rule, max_size=4),
    crlf=st.booleans(),
)
def test_merge_then_remove_is_the_identity(before: list[str], after: list[str], crlf: bool) -> None:
    user = "(version 1)\n" + "".join(before) + "".join(after)
    if crlf:
        user = user.replace("\n", "\r\n")
    merged = merge_block(user, _block())
    assert remove_block(merged) == user
    assert merge_block(merged, _block()) == merged
    assert hashlib.sha256(remove_block(merge_block(merged, _block("q"))).encode()).hexdigest() == (
        hashlib.sha256(user.encode()).hexdigest()
    )


# --------------------------------------------------------------------------- CLI


def _copy_board(tmp: Path) -> Path:
    dst = tmp / "b.kicad_pcb"
    dst.write_bytes(BOARD.read_bytes())
    return dst


def test_cli_prints_the_block_and_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    board = _copy_board(tmp_path)
    before = board.read_bytes()
    assert main(["dru", str(board), "--fab", FAB2, "--quiet"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# copperlint:begin") and out.endswith("# copperlint:end\n")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["b.kicad_pcb"]
    assert board.read_bytes() == before


def test_cli_write_makes_a_new_file_next_to_the_board(tmp_path: Path) -> None:
    board = _copy_board(tmp_path)
    before = board.read_bytes()
    assert main(["dru", str(board), "--fab", FAB2, "--write", "--quiet"]) == 0
    out = tmp_path / "b.copperlint.kicad_dru"
    assert out.read_text(encoding="utf-8").startswith("(version 1)\n# copperlint:begin")
    assert not (tmp_path / "b.kicad_dru").exists()
    assert board.read_bytes() == before
    assert main(["dru", str(board), "--fab", FAB2, "--write", "--quiet"]) == 0  # second run: same file


def test_cli_in_place_backs_up_and_keeps_user_rules(tmp_path: Path) -> None:
    board = _copy_board(tmp_path)
    dru = tmp_path / "b.kicad_dru"
    dru.write_bytes(USER.encode())
    before_board = board.read_bytes()
    assert main(["dru", str(board), "--fab", FAB2, "--in-place", "--quiet"]) == 0
    assert (tmp_path / "b.kicad_dru.copperlint.bak").read_bytes() == USER.encode()
    assert remove_block(dru.read_text(encoding="utf-8")) == USER
    assert board.read_bytes() == before_board
    assert main(["dru", str(board), "--fab", FAB2, "--in-place", "--quiet"]) == 0
    assert (tmp_path / "b.kicad_dru.copperlint.bak2").read_bytes() != b""
    assert remove_block(dru.read_text(encoding="utf-8")) == USER


def test_cli_in_place_refuses_an_edited_block(tmp_path: Path) -> None:
    board = _copy_board(tmp_path)
    assert main(["dru", str(board), "--fab", FAB2, "--in-place", "--quiet"]) == 0
    dru = tmp_path / "b.kicad_dru"
    dru.write_text(dru.read_text(encoding="utf-8").replace("0.1mm", "0.7mm"), encoding="utf-8")
    assert main(["dru", str(board), "--fab", FAB2, "--in-place", "--quiet"]) == 2
    assert main(["dru", str(board), "--fab", FAB2, "--in-place", "--quiet", "--force-block"]) == 0


def test_cli_never_writes_the_board_file(tmp_path: Path) -> None:
    board = _copy_board(tmp_path)
    before = board.read_bytes()
    assert main(["dru", str(board), "--fab", FAB2, "--out", str(board), "--quiet"]) == 2
    assert board.read_bytes() == before
    pro = tmp_path / "b.kicad_pro"
    assert main(["dru", str(board), "--fab", FAB2, "--out", str(pro), "--quiet"]) == 2
    assert not pro.exists()


def test_layout_patterns_are_reported_as_having_no_drc_equivalent(static: BoardStatic) -> None:
    entries = [{"id": "LP", "status": "approved"}, {"id": "LQ", "status": "proposed"}]
    res = compile_dru(_intent(layout_patterns=entries), None, static)
    assert res.rule_names == ()
    assert [(s.origin, s.reason) for s in res.skipped] == [
        ("layout_patterns", "1 approved entries: no KiCad DRC equivalent")
    ]
    assert res.ignored == ("layout_patterns/LQ",)


# --------------------------------------------------------------------------- voltage spacing (HV-SPACE)


def _hv_class(eid: str, nets: list[str], volts: float, status: str = "approved") -> dict[str, Any]:
    return {"id": eid, "nets": nets, "voltage_v": volts, "provenance": _prov(), "status": status}


def _hv_rules(res: Any) -> list[str]:
    return [r.text for r in res.rules if r.name.startswith("copperlint_hv_")]


def test_hv_spacing_rules_text_two_layers(static: BoardStatic) -> None:
    intent = _intent(net_classes=[_hv_class("HV", ["+12V"], 48.0)])
    res = compile_dru(intent, None, static)
    # +3V3 and +5V come from the net names, GND is 0 V; the board has two copper layers: one rule per pair
    assert _hv_rules(res) == [
        "(rule copperlint_hv_0_3p3 (constraint clearance (min 0.1mm)) "
        "(condition \"(A.NetName == 'GND') && (B.NetName == '+3V3')\"))",
        "(rule copperlint_hv_0_5 (constraint clearance (min 0.1mm)) "
        "(condition \"(A.NetName == 'GND') && (B.NetName == '+5V')\"))",
        "(rule copperlint_hv_0_48 (constraint clearance (min 0.6mm)) "
        "(condition \"(A.NetName == 'GND') && (B.NetName == '+12V')\"))",
        "(rule copperlint_hv_3p3_5 (constraint clearance (min 0.1mm)) "
        "(condition \"(A.NetName == '+3V3') && (B.NetName == '+5V')\"))",
        "(rule copperlint_hv_3p3_48 (constraint clearance (min 0.6mm)) "
        "(condition \"(A.NetName == '+3V3') && (B.NetName == '+12V')\"))",
        "(rule copperlint_hv_5_48 (constraint clearance (min 0.6mm)) "
        "(condition \"(A.NetName == '+5V') && (B.NetName == '+12V')\"))",
    ]
    assert check_syntax(res.block) == [] and find_block(res.block) is not None
    assert compile_dru(intent, None, static).block == res.block


def test_hv_spacing_is_dropped_at_or_below_the_fab_minimum(static: BoardStatic) -> None:
    fab = load_fab(FAB2)  # smallest clearance 0.1 mm
    res = compile_dru(_intent(net_classes=[_hv_class("HV", ["+12V"], 48.0)]), fab, static)
    texts = _hv_rules(res)
    assert len(texts) == 3 and all("(min 0.6mm)" in t for t in texts)


def test_hv_spacing_takes_the_coating_of_the_approved_lint_param(static: BoardStatic) -> None:
    classes = [_hv_class("HV", ["+12V"], 48.0)]

    def rules(status: str) -> dict[str, Any]:
        return {"HV-SPACE": {"provenance": _prov(), "status": status, "params": {"coating": "conformal"}}}

    coated = _hv_rules(compile_dru(_intent(net_classes=classes, rules=rules("approved")), None, static))
    # A5 (conformal) gives 0.13 mm for 31-100 V where B2 (uncoated) gives 0.6 mm
    assert "(rule copperlint_hv_0_48 (constraint clearance (min 0.13mm))" in "\n".join(coated)
    proposed = _hv_rules(compile_dru(_intent(net_classes=classes, rules=rules("proposed")), None, static))
    assert "(rule copperlint_hv_0_48 (constraint clearance (min 0.6mm))" in "\n".join(proposed)


def test_hv_spacing_needs_two_voltage_groups_and_approval(static: BoardStatic) -> None:
    only = _intent(net_classes=[_hv_class("HV", ["+12V"], 48.0, "proposed")])
    # a proposed voltage is not an opt-in: nothing is compiled
    assert _hv_rules(compile_dru(only, None, static)) == []
    assert _hv_rules(compile_dru({}, None, static)) == []
    # no board: only the class voltages are known, one voltage group is no pair
    assert _hv_rules(compile_dru(_intent(net_classes=[_hv_class("HV", ["+12V"], 48.0)]), None)) == []


def test_hv_spacing_splits_outer_and_inner_on_a_four_layer_board(static: BoardStatic) -> None:
    import dataclasses

    stack = BoardSpec(copper=("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")).build()[0].stackup
    four = dataclasses.replace(static, stackup=stack)
    res = compile_dru(_intent(net_classes=[_hv_class("HV", ["+12V"], 48.0)]), None, four)
    by_name = {r.name: r.text for r in res.rules}
    assert (
        by_name["copperlint_hv_0_48_outer"]
        == "(rule copperlint_hv_0_48_outer (layer outer) (constraint clearance (min 0.6mm)) "
        "(condition \"(A.NetName == 'GND') && (B.NetName == '+12V')\"))"
    )
    assert "(layer inner) (constraint clearance (min 0.1mm))" in by_name["copperlint_hv_0_48_inner"]
    coated = compile_dru(
        _intent(net_classes=[_hv_class("HV", ["+12V"], 48.0)]), None, four, DruOptions(coating="conformal")
    )
    assert "(layer outer) (constraint clearance (min 0.13mm))" in next(
        r.text for r in coated.rules if r.name == "copperlint_hv_0_48_outer"
    )


def test_hv_spacing_goes_before_class_clearance_and_stays_in_the_block(static: BoardStatic) -> None:
    intent = _intent(
        net_classes=[
            _hv_class("HV", ["+12V"], 48.0),
            {"id": "CL", "nets": ["+12V"], "clearance_mm": 0.8, "provenance": _prov(), "status": "approved"},
        ]
    )
    res = compile_dru(intent, None, static)
    names = res.rule_names
    assert names.index("copperlint_hv_0_48") < names.index("copperlint_class_CL_clearance")
    user = "(version 1)\n(rule mine (constraint clearance (min 1mm)))\n"
    merged = merge_block(user, res.block)
    assert remove_block(merged) == user
