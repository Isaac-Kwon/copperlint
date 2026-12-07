"""DRC exclusions in a KiCad project file: parsing, mapping to parts, the lint pipeline, the label miner."""
# ruff: noqa: E501

from __future__ import annotations

import json
import zlib
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from copperlint.io.kicad_file.project_exclusions import (
    SOURCE,
    apply_to_intent,
    find_project_file,
    parse_exclusions,
    resolve_exclusions,
)
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import lint_board
from copperlint.tools.label_miner import mine_board

ROOT = Path(__file__).resolve().parents[3]
INTENT_SCHEMA = json.loads((ROOT / "schemas" / "intent.schema.json").read_text(encoding="utf-8"))
NULL = "00000000-0000-0000-0000-000000000000"


def uid(ref: str) -> str:
    return f"00000000-0000-0000-0000-{zlib.crc32(ref.encode()):012d}"


def fp(ref: str, x: float, y: float, net: str) -> str:
    return f"""(footprint "Lib:Part" (layer "F.Cu") (uuid "{uid(ref)}")
 (at {x} {y})
 (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS"))
 (property "Value" "x" (at 0 0 0) (layer "F.Fab"))
 (attr smd)
 (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask") (net "{net}") (uuid "{ref}-p1"))
 (fp_rect (start -2 -2) (end 2 2) (stroke (width 0.05) (type solid)) (fill no) (layer "F.CrtYd") (uuid "{ref}-c"))
)
"""


OUTLINE = '(gr_rect (start 0 0) (end 40 30) (stroke (width 0.1) (type default)) (fill no) (layer "Edge.Cuts") (uuid "e1"))\n'


def board_text(*parts: str) -> str:
    return (
        '(kicad_pcb (version 20260206) (generator "pcbnew") (general (thickness 1.6)) (paper "A4")\n'
        '(layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n(setup)\n' + OUTLINE + "".join(parts) + ")\n"
    )


# J1 and J2 overlap by 2 mm, U1 and U2 overlap by 1 mm, C1 is alone.
BOARD = board_text(
    fp("J1", 10, 10, "A"),
    fp("J2", 12, 10, "B"),
    fp("U1", 20, 10, "C"),
    fp("U2", 23, 10, "D"),
    fp("C1", 30, 20, "E"),
)


def marker(kind: str, *uuids: str) -> str:
    return "|".join([kind, "11000000", "10000000", *uuids])


def project(*entries: Any) -> str:
    return json.dumps({"board": {"design_settings": {"drc_exclusions": list(entries)}}})


def test_parse_reads_strings_and_comment_pairs_and_counts_bad_entries() -> None:
    text = project(
        marker("courtyards_overlap", uid("J1"), uid("J2")),
        [marker("courtyards_overlap", uid("U1"), NULL.upper()), "keep it"],
        "nonsense",
        "clearance|x|y|a|b",
        [3],
    )
    got = parse_exclusions(text)
    assert got.malformed == 3
    assert [e.type for e in got.exclusions] == ["courtyards_overlap", "courtyards_overlap"]
    first, second = got.exclusions
    assert (first.x_nm, first.y_nm, first.uuids) == (11_000_000, 10_000_000, (uid("J1"), uid("J2")))
    assert second.uuids == (uid("U1"),)  # the null uuid is dropped
    assert second.comment == "keep it"


def test_parse_tolerates_missing_or_broken_project() -> None:
    assert parse_exclusions("not json").exclusions == ()
    assert parse_exclusions("[]").exclusions == ()
    assert parse_exclusions('{"board": {"design_settings": {}}}').exclusions == ()
    assert parse_exclusions('{"board": {"design_settings": {"drc_exclusions": 3}}}').malformed == 0


def test_resolve_maps_footprint_and_pad_uuids_and_counts_the_rest() -> None:
    static = parse_board(BOARD).static
    pro = parse_exclusions(
        project(
            marker("courtyards_overlap", uid("J2"), uid("J1")),
            [marker("courtyards_overlap", "U1-p1", uid("U2")), "stacked on purpose"],
            marker("courtyards_overlap", uid("C1"), "11111111-1111-1111-1111-111111111111"),
            marker("hole_clearance", "J1-p1", "J2-p1"),
            marker("copper_edge_clearance", "C1-p1"),
        )
    )
    out = resolve_exclusions(static, pro)
    assert sorted(tuple(sorted(p.refs)) for p in out.pairs) == [("J1", "J2"), ("U1", "U2")]
    assert {p.comment for p in out.pairs} == {"", "stacked on purpose"}
    assert out.unresolved == 1
    assert out.unmapped_types == {"copper_edge_clearance": 1, "hole_clearance": 1}
    assert out.total == 5
    notes = "\n".join(out.notes())
    assert "J1|J2" in notes and "stacked on purpose" in notes and "hole_clearance x1" in notes


def test_apply_to_intent_extends_an_approved_list_and_replaces_an_unapproved_one() -> None:
    static = parse_board(BOARD).static
    out = resolve_exclusions(
        static, parse_exclusions(project(marker("courtyards_overlap", uid("J1"), uid("J2"))))
    )
    own = {
        "rules": {"HARD-OVERLAP": {"status": "approved", "params": {"exempt_pairs": "X|Y"}, "note": "mine"}}
    }
    merged = apply_to_intent(own, out)["rules"]["HARD-OVERLAP"]
    assert merged["params"]["exempt_pairs"].startswith("X|Y,") and "mine" in merged["note"]
    assert own["rules"]["HARD-OVERLAP"]["params"]["exempt_pairs"] == "X|Y"  # input untouched
    dropped = {"rules": {"HARD-OVERLAP": {"status": "proposed", "params": {"exempt_pairs": "X|Y"}}}}
    entry = apply_to_intent(dropped, out)["rules"]["HARD-OVERLAP"]
    assert entry["status"] == "approved" and "X|Y" not in entry["params"]["exempt_pairs"]
    assert apply_to_intent({"a": 1}, resolve_exclusions(static, parse_exclusions(""))) == {"a": 1}


def write_board(tmp_path: Path, pro: str | None) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD, encoding="utf-8")
    if pro is not None:
        (tmp_path / "b.kicad_pro").write_text(pro, encoding="utf-8")
    return pcb


def overlap_pairs(res: Any) -> list[str]:
    return sorted(
        ",".join(sorted(v["refs"])) for v in res.report["body"]["violations"] if v["rule"] == "HARD-OVERLAP"
    )


def test_pipeline_exempts_excluded_pairs_and_reports_why(tmp_path: Path) -> None:
    plain = lint_board(write_board(tmp_path, None), generated_at="t")
    assert overlap_pairs(plain) == ["J1,J2", "U1,U2"]
    assert plain.notes == []

    pro = project([marker("courtyards_overlap", uid("J1"), uid("J2")), "socketed module"])
    res = lint_board(write_board(tmp_path, pro), generated_at="t")
    assert overlap_pairs(res) == ["U1,U2"]
    param = res.report["body"]["ruleset"]["rules"]["HARD-OVERLAP"]["params"]["exempt_pairs"]
    assert param["origin"] == "intent" and SOURCE in param["source"]
    assert param["value"].count("|") == 1
    assert any("J1|J2" in n and "socketed module" in n for n in res.notes)
    assert res.report["body"]["inputs"]["intent_hash"] != plain.report["body"]["inputs"]["intent_hash"]

    off = lint_board(tmp_path / "b.kicad_pcb", generated_at="t", project_exclusions=False)
    assert overlap_pairs(off) == ["J1,J2", "U1,U2"] and off.notes == []


def test_pipeline_is_deterministic_and_ignores_unmapped_types(tmp_path: Path) -> None:
    pro = project(
        marker("copper_edge_clearance", "J1-p1"), marker("courtyards_overlap", uid("U1"), uid("U2"))
    )
    pcb = write_board(tmp_path, pro)
    a = lint_board(pcb, generated_at="t")
    b = lint_board(pcb, generated_at="t")
    assert json.dumps(a.report, sort_keys=True) == json.dumps(b.report, sort_keys=True)
    assert overlap_pairs(a) == ["J1,J2"]
    assert any("copper_edge_clearance x1" in n for n in a.notes)


def test_find_project_file(tmp_path: Path) -> None:
    pcb = write_board(tmp_path, None)
    assert find_project_file(pcb) is None
    write_board(tmp_path, "{}")
    assert find_project_file(pcb) == tmp_path / "b.kicad_pro"


def test_label_miner_proposes_the_exclusions_with_provenance() -> None:
    pro = project(
        [marker("courtyards_overlap", uid("J1"), uid("J2")), "plug-in modules"],
        marker("hole_clearance", "J1-p1", "J2-p1"),
    )
    res = mine_board("t", BOARD, pro_text=pro)
    errs = list(Draft202012Validator(INTENT_SCHEMA, format_checker=FormatChecker()).iter_errors(res.doc))
    assert not errs, [e.message for e in errs]
    entry = res.doc["rules"]["HARD-OVERLAP"]
    assert entry["status"] == "proposed"
    assert entry["provenance"]["source"] == SOURCE
    assert "plug-in modules" in entry["note"]
    tokens = entry["params"]["exempt_pairs"].split("|")
    assert set(tokens) <= set(res.doc["components"])  # aliases resolve through the components table
    assert res.summary["drc_exclusions"] == {
        "total": 2,
        "overlap_pairs": 1,
        "unmapped": {"hole_clearance": 1},
    }
    assert any("hole_clearance" in u for u in res.summary["unmapped"])
    assert "rules" not in mine_board("t", BOARD).doc
