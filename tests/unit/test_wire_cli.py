"""``copperlint wire``: separate copy only, result file, determinism, input untouched, clearances re-checked
on the re-read copy with an independent code path. No KiCad needed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from wire_support import strip_copper, too_close

from copperlint.cli import main
from copperlint.io.kicad_file.reader import parse_board
from copperlint.pipeline import PipelineError
from copperlint.solver.wire import WireGroup
from copperlint.wiring import build_rules, select_groups, wire_board

ROOT = Path(__file__).resolve().parents[2]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))
SCHEMA = json.loads((ROOT / "schemas" / "wire.schema.json").read_text(encoding="utf-8"))


def stripped(tmp_path: Path, board: Path) -> Path:
    src = tmp_path / f"in_{board.stem}.kicad_pcb"
    src.write_bytes(strip_copper(board.read_bytes().decode("utf-8")).encode("utf-8"))
    return src


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    d = tmp_path_factory.mktemp("wire")
    out: dict[str, dict[str, Any]] = {}
    for board in BOARDS:
        src = stripped(d, board)
        before = (src.read_bytes(), src.stat().st_mtime_ns)
        res = wire_board(src, d / f"out_{board.stem}.kicad_pcb", lint_after=True)
        out[board.stem] = {"src": src, "before": before, "res": res}
    return out


def test_the_input_is_untouched_and_the_copy_only_gains_segments(runs: dict[str, dict[str, Any]]) -> None:
    for r in runs.values():
        src: Path = r["src"]
        assert (src.read_bytes(), src.stat().st_mtime_ns) == r["before"]
        text = r["res"].text
        assert r["res"].out.read_bytes().decode("utf-8") == text
        assert strip_copper(text) == src.read_bytes().decode("utf-8")
        assert text.count("(segment") == len(r["res"].plan.tracks)


def test_result_validates_and_counts_add_up(runs: dict[str, dict[str, Any]]) -> None:
    Draft202012Validator.check_schema(SCHEMA)
    total = 0
    for name, r in runs.items():
        doc = r["res"].result
        errors = sorted(
            Draft202012Validator(SCHEMA, format_checker=FormatChecker()).iter_errors(doc), key=str
        )
        assert not errors, name + "\n" + "\n".join(f"{list(e.absolute_path)}: {e.message}" for e in errors)
        b = doc["body"]
        assert b["counts"]["routed"] == len(b["routed"])
        assert b["counts"]["tracks"] == sum(len(x["tracks"]) for x in b["routed"])
        assert b["counts"]["unrouted"] == len(b["unrouted"]) and all(u["reason"] for u in b["unrouted"])
        assert b["lint_after"]["prox_decap_topo"]["status"] in ("ran", "not_applicable")
        total += b["counts"]["routed"]
    assert total > 0  # the fixtures hold decap and crystal groups that can be wired


def test_every_new_track_keeps_its_clearance_on_the_reread_copy(runs: dict[str, dict[str, Any]]) -> None:
    checked = 0
    for r in runs.values():
        res = r["res"]
        read = parse_board(res.text)
        new = {t.uuid for t in res.plan.tracks}
        rules = build_rules(res.out, res.text, read.static, read.routing, {})
        for t in read.routing.tracks:
            if t.uuid in new:
                clearance = max(rules.for_net(t.net).clearance, 200_000)
                assert too_close(read.static, read.placement, read.routing, t, clearance) == []
                checked += 1
    assert checked > 0


def test_same_input_gives_the_same_bytes(tmp_path: Path) -> None:
    src = stripped(tmp_path, BOARDS[0])
    a = wire_board(src, tmp_path / "a.kicad_pcb")
    b = wire_board(src, tmp_path / "b.kicad_pcb")
    assert a.out.read_bytes() == b.out.read_bytes()
    assert a.result["body"] == b.result["body"]
    assert a.result["envelope"]["body_hash"] == b.result["envelope"]["body_hash"]


def test_output_path_guards(tmp_path: Path) -> None:
    src = stripped(tmp_path, BOARDS[0])
    with pytest.raises(PipelineError, match="input board"):
        wire_board(src, src)
    out = tmp_path / "copy.kicad_pcb"
    wire_board(src, out)
    with pytest.raises(PipelineError, match="exists"):
        wire_board(src, out)
    wire_board(src, out, overwrite_copy=True)
    with pytest.raises(PipelineError, match="private"):
        wire_board(src, ROOT / "private" / "x.kicad_pcb")


def test_group_selection() -> None:
    groups = tuple(
        WireGroup(i, i.split(":")[0], 0, (0, 1)) for i in ("decap:/a", "decap:/b", "xtal:/c", "plan")
    )
    assert [g.id for g in select_groups(groups, ["all"])] == ["decap:/a", "decap:/b", "plan", "xtal:/c"]
    assert [g.id for g in select_groups(groups, ["decap:*"])] == ["decap:/a", "decap:/b"]
    assert [g.id for g in select_groups(groups, ["xtal:/c", "plan"])] == ["plan", "xtal:/c"]
    with pytest.raises(PipelineError, match="available"):
        select_groups(groups, ["nope"])
    with pytest.raises(PipelineError, match="no groups"):
        select_groups(groups, [])


def test_net_class_width_and_clearance_come_from_the_project(tmp_path: Path) -> None:
    src = stripped(tmp_path, BOARDS[0])
    read = parse_board(src.read_bytes().decode("utf-8"))
    net = read.static.nets[0].name
    project = {
        "net_settings": {
            "classes": [
                {"name": "Default", "track_width": 0.25, "clearance": 0.3},
                {"name": "Power", "track_width": 0.5, "clearance": 0.4},
            ],
            "netclass_patterns": [{"pattern": net, "netclass": "Power"}],
        },
        "board": {
            "design_settings": {"rules": {"min_copper_edge_clearance": 0.8, "min_hole_clearance": 0.3}}
        },
    }
    rules = build_rules(src, src.read_text(encoding="utf-8"), read.static, read.routing, {}, project)
    assert (rules.for_net(net).width, rules.for_net(net).clearance, rules.for_net(net).source) == (
        500_000,
        400_000,
        "netclass",
    )
    other = next(n.name for n in read.static.nets if n.name != net)
    assert (rules.for_net(other).width, rules.for_net(other).clearance) == (250_000, 300_000)
    assert (rules.edge_clearance, rules.hole_clearance) == (800_000, 300_000)
    fab = {"values": {"min_clearance_1oz": {"hard_min": 0.45}, "min_track_width_1oz": {"hard_min": 0.3}}}
    floored = build_rules(src, "", read.static, read.routing, fab, project)
    assert floored.for_net(other).clearance == 450_000 and floored.for_net(other).width == 300_000


def test_cli_prints_a_summary_and_reports_bad_groups(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = stripped(tmp_path, BOARDS[0])
    out = tmp_path / "cli.kicad_pcb"
    assert main(["wire", str(src), "-o", str(out), "--groups", "all"]) == 0
    text = capsys.readouterr().out
    assert "routed" in text and out.is_file() and out.with_name(out.name + ".wire.json").is_file()
    assert main(["wire", str(src), "-o", str(tmp_path / "bad.kicad_pcb"), "--groups", "nope"]) == 2
    assert "no group matches" in capsys.readouterr().err
    assert main(["wire", str(src), "-o", str(src), "--groups", "all"]) == 2


def test_an_approved_intent_group_is_wired_and_an_unapproved_one_is_not(tmp_path: Path) -> None:
    src = stripped(tmp_path, next(b for b in BOARDS if b.stem == "n0183to2k"))
    entry = {"provenance": {"by": "human"}, "id": "pair", "components": ["C1", "U2"]}
    intent = {
        "schema": "copperlint/intent@0",
        "project": {"name": "t"},
        "groups": [{**entry, "status": "approved"}],
    }
    res = wire_board(src, tmp_path / "a.kicad_pcb", groups=["pair"], intent=intent)
    (g,) = res.result["body"]["groups"]
    assert g["id"] == "pair" and g["kind"] == "intent" and sorted(g["members"]) == ["C1", "U2"]
    assert {p["group"] for p in res.result["body"]["routed"]} <= {"pair"}
    draft = {
        "schema": "copperlint/intent@0",
        "project": {"name": "t"},
        "groups": [{**entry, "status": "proposed"}],
    }
    with pytest.raises(PipelineError, match="no group matches"):
        wire_board(src, tmp_path / "b.kicad_pcb", groups=["pair"], intent=draft)
