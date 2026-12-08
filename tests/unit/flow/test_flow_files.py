"""The flow's skip file, the inputs it reads from a board, and ``copperlint flow``."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from unit.io.boards import OUTLINE, board, footprint

from copperlint.cli import main
from copperlint.flow.inputs import assembly_inputs, build, edge_tabs, intent_counts, off_board
from copperlint.flow.model import evaluate
from copperlint.flow.state import STATE_SCHEMA, StateError, dumps, load, parse, set_skip, state_path
from copperlint.io.kicad_file.reader import parse_board

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"

TAB = (
    '(fp_line (start -2 -1) (end -2 2) (layer "Edge.Cuts"))'
    '(fp_line (start -2 2) (end 2 2) (layer "Edge.Cuts"))'
    '(fp_line (start 2 2) (end 2 -1) (layer "Edge.Cuts"))'
    '(pad "A1" smd rect (at 0 1) (size 1 1.5) (layers "F.Cu") (net "N1"))'
)
SPLIT = OUTLINE.replace(
    '(gr_line (start 120 120) (end 100 120) (layer "Edge.Cuts") (uuid "e3"))',
    '(gr_line (start 120 120) (end 112 120) (layer "Edge.Cuts") (uuid "e3a"))'
    '(gr_line (start 108 120) (end 100 120) (layer "Edge.Cuts") (uuid "e3b"))',
)


# --------------------------------------------------------------------------- skip file


def test_the_skip_file_round_trips(tmp_path: Path) -> None:
    b = tmp_path / "b.kicad_pcb"
    skips = set_skip(b, "datasheets", by=" A. Designer ", note="known parts", at="2026-12-08T10:00:00Z")
    assert state_path(b) == tmp_path / "copperlint" / "flow.yaml"
    assert load(b) == skips
    assert skips["datasheets"].by == "A. Designer"
    assert parse(dumps(skips)) == skips
    assert set_skip(b, "datasheets", by=None, skip=False) == {}
    assert STATE_SCHEMA in state_path(b).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("stage", "by", "match"),
    [("place", "A", "cannot be skipped"), ("nope", "A", "unknown stage"), ("plan", "", "who skipped")],
)
def test_a_skip_must_be_a_skippable_stage_with_a_name(
    tmp_path: Path, stage: str, by: str, match: str
) -> None:
    with pytest.raises(StateError, match=match):
        set_skip(tmp_path / "b.kicad_pcb", stage, by=by)
    assert not state_path(tmp_path / "b.kicad_pcb").exists()


def test_a_foreign_file_is_refused() -> None:
    with pytest.raises(StateError):
        parse("schema: copperlint/intent@0\n")
    assert parse("") == {}


# --------------------------------------------------------------------------- inputs


def test_parts_outside_the_outline_are_off_board_and_locked_ones_are_not() -> None:
    body = footprint("R1", "110 110", uuid="a") + footprint("R2", "150 110", uuid="b")
    body += footprint("R3", "150 150", uuid="c").replace("(at 150 150)", "(at 150 150) (locked yes)")
    r = parse_board(board(body))
    assert off_board(r.static, r.placement) == ["R2"]


def test_an_edge_tab_is_judged_by_where_it_sits() -> None:
    off = parse_board(board(footprint("J1", "110 135", extra=TAB, uuid="a")))
    (t,) = edge_tabs(off.static, off.placement)
    assert (t.ref, t.on_edge, t.joined) == ("J1", False, False)
    on = parse_board(board(footprint("J1", "110 121", extra=TAB, uuid="a")))
    (t,) = edge_tabs(on.static, on.placement)
    assert (t.on_edge, t.joined) == (True, False)
    assert t.ends_mm == ((108.0, 120.0), (112.0, 120.0))
    cut = parse_board(board(footprint("J1", "110 121", extra=TAB, uuid="a"), outline=SPLIT))
    (t,) = edge_tabs(cut.static, cut.placement)
    assert (t.on_edge, t.joined) == (True, True)


def test_intent_counts_read_the_entry_statuses() -> None:
    doc = {
        "schema": "copperlint/intent@0",
        "groups": [{"id": "A", "status": "proposed"}, {"id": "B", "status": "approved"}],
        "anchors": [{"ref": "J1", "status": "proposed"}],
        "priorities": {"status": "proposed"},
    }
    assert intent_counts(doc) == (3, 1)


def test_inputs_from_a_board_without_an_outline() -> None:
    r = parse_board(board(footprint("R1", "110 110", uuid="a", path="/x/y"), outline=""))
    fi = build(
        mode="file",
        board_path="b.kicad_pcb",
        intent_path=None,
        static=r.static,
        placement=r.placement,
        warnings=[w.kind for w in r.warnings],
        report_body={"summary": {"hard": 0, "soft_cost": 0.0, "by_rule": {}}},
        intent_doc=None,
        intent_errors=0,
        records=[],
        drc_hard=None,
        skipped={},
    )
    assert not fi.outline and fi.footprints == 1 and fi.nets == 1
    assert evaluate(fi)["current"] == "outline"


def _inputs(body: str, **extra: object) -> object:
    r = parse_board(board(body))
    return build(
        mode="file",
        board_path="b.kicad_pcb",
        intent_path=None,
        static=r.static,
        placement=r.placement,
        warnings=[w.kind for w in r.warnings],
        report_body={"summary": {"hard": 0, "soft_cost": 0.0, "by_rule": {}}},
        intent_doc=None,
        intent_errors=0,
        records=[],
        drc_hard=None,
        skipped={},
        **extra,  # type: ignore[arg-type]
    )


def _parts(n: int, dx: int = 0) -> str:
    return "".join(
        footprint(f"R{i}", f"{101 + dx + i % 18} {101 + i // 18}", uuid=f"u{i}", path=f"/x/r{i}")
        for i in range(n)
    )


def test_a_placed_big_board_does_not_stay_on_assemble() -> None:
    """Only movable parts still off the board count (contract 5.3)."""
    fi = _inputs(_parts(85))
    assert fi.movable == 0  # type: ignore[attr-defined]
    st = {s["id"]: s["status"] for s in evaluate(fi)["stages"]}  # type: ignore[arg-type]
    assert st["assemble"] == "optional"


def test_a_synthetic_big_board_shows_assemble_as_the_current_stage() -> None:
    fi = _inputs(
        _parts(85, dx=200)
        + footprint("R999", "150 110", uuid="far").replace("(at 150 110)", "(at 150 110) (locked yes)")
    )
    assert fi.movable == 85  # type: ignore[attr-defined]
    out = evaluate(fi)  # type: ignore[arg-type]
    st = {s["id"]: s["status"] for s in out["stages"]}
    assert st["assemble"] == "todo" and st["plan"] == "todo"
    small = evaluate(_inputs(_parts(20)))  # type: ignore[arg-type]
    assert {s["id"]: s["status"] for s in small["stages"]}["assemble"] == "optional"


def test_the_plan_file_feeds_the_flow_and_its_param_sets_the_threshold() -> None:
    from copperlint.intent.assembly.model import loads

    doc = loads((ROOT / "schemas" / "examples" / "assembly.example.yaml").read_text(encoding="utf-8"))
    doc["params"]["assemble_min_parts"] = 10
    fi = _inputs(_parts(20), assembly_path="copperlint/assembly.yaml", assembly_doc=doc)
    assert fi.assemble_min_parts == 10  # type: ignore[attr-defined]
    a = fi.assembly  # type: ignore[attr-defined]
    assert a.exists and sum(a.counts.values()) == len(doc["clusters"])
    assert assembly_inputs(None, None) is None
    assert not assembly_inputs("p.yaml", None).exists  # type: ignore[union-attr]
    out = evaluate(fi)  # type: ignore[arg-type]
    assert {s["id"]: s["status"] for s in out["stages"]}["assemble"] in ("todo", "done")


# --------------------------------------------------------------------------- command line


@pytest.fixture
def fixture_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("COPPERLINT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("COPPERLINT_AGENT", raising=False)
    dst = tmp_path / "proj" / FIXTURE.name
    dst.parent.mkdir()
    shutil.copyfile(FIXTURE, dst)
    return dst


def test_the_command_prints_the_flow_and_records_a_skip(
    fixture_copy: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = fixture_copy.read_bytes()
    assert main(["flow", str(fixture_copy), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["schema"] == "copperlint/flow@0" and out["current"] == "plan"
    assert main(["flow", str(fixture_copy), "--skip", "plan", "--by", "A. Designer"]) == 0
    text = capsys.readouterr().out
    assert "> [todo] 11. DRC check" in text
    assert "skipped by A. Designer" in text
    assert fixture_copy.read_bytes() == before


def test_an_agent_session_cannot_skip(
    fixture_copy: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COPPERLINT_AGENT", "1")
    assert main(["flow", str(fixture_copy), "--skip", "plan", "--by", "bot"]) == 2
    assert "person's action" in capsys.readouterr().err
    assert not state_path(fixture_copy).exists()
