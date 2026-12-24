"""Routing preview of a variant: coarse score, RUDY grid, and a full route of a scratch copy that never
touches the board."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from route_cli_support import board_text

from copperlint.io.kicad_file.kicad_cli import ENV_VAR
from copperlint.io.kicad_file.reader import parse_board
from copperlint.oracle.rudy import rudy, rudy_grid
from copperlint.pipeline import PipelineError, _board_provider, load_fab, load_intent  # pyright: ignore
from copperlint.variants_route import (
    PreviewError,
    apply_moves,
    coarse_preview,
    full_preview,
    route_doc,
)

from .helpers import metrics, variant

MM = 1_000_000
VID = "va-0123456789"
BASE = {
    "state_hash": "sha256:" + "a" * 64,
    "plan_hash": None,
    "intent_hash": "sha256:" + "b" * 64,
    "fab_hash": "sha256:" + "c" * 64,
    "kernel_version": "0.2.0",
}


@pytest.fixture(autouse=True)
def no_kicad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "missing" / "kicad-cli.exe"))


@pytest.fixture
def board(tmp_path: Path) -> Path:
    d = tmp_path / "in"
    d.mkdir()
    p = d / "board.kicad_pcb"
    p.write_bytes(board_text().encode("utf-8"))
    return p


def _plain():  # type: ignore[no-untyped-def]
    read = parse_board(board_text())
    return read.static, read.placement


def test_rudy_grid_matches_rudy() -> None:
    static, p = _plain()
    r = rudy(static, p, plane_nets={"GND"})
    g = rudy_grid(static, p, plane_nets={"GND"})
    assert g["grid"] == [r.nx, r.ny]
    assert g["tile_mm"] == r.tile_nm / 1_000_000
    assert len(g["util_permille"]) == r.nx * r.ny
    assert all(isinstance(v, int) and v >= 0 for v in g["util_permille"])
    assert g["peak_utilisation"] == round(r.peak_utilisation, 4)
    assert max(g["util_permille"]) >= int(r.peak_utilisation * 1000) - 1
    assert rudy_grid(static, p, plane_nets={"GND"}) == g


def test_rudy_grid_caps_the_tile_count() -> None:
    static, p = _plain()
    g = rudy_grid(static, p, tile_nm=MM // 2, max_tiles=100)
    assert g["grid"][0] * g["grid"][1] <= 100
    assert len(g["util_permille"]) == g["grid"][0] * g["grid"][1]


def _model(board: Path):  # type: ignore[no-untyped-def]
    from copperlint.pipeline import _load_text_and_board  # pyright: ignore

    _t, read = _load_text_and_board(board)
    facts = _board_provider(board.read_text(encoding="utf-8"), read, None)(
        read.static, read.placement, read.routing, load_intent(None)
    )
    return read, facts


def test_apply_moves_changes_only_named_rows(board: Path) -> None:
    read, _ = _model(board)
    key = read.static.footprints[0].key
    moved = apply_moves(read.static, read.placement, {key: (1 * MM, 2 * MM, 90_000)})
    assert (int(moved.x[0]), int(moved.y[0]), int(moved.rot[0])) == (1 * MM, 2 * MM, 90_000)
    assert [int(v) for v in moved.x[1:]] == [int(v) for v in read.placement.x[1:]]
    assert int(read.placement.x[0]) != 1 * MM  # the input is untouched
    with pytest.raises(PreviewError):
        apply_moves(read.static, read.placement, {"kicad:nope": (0, 0, 0)})


def test_coarse_preview_is_deterministic(board: Path) -> None:
    read, facts = _model(board)
    key = read.static.footprints[2].key
    moves = {key: (9 * MM, 11 * MM, 0)}
    args = (read.static, read.placement, read.routing, load_intent(None), load_fab(None), facts, moves)
    a, b = coarse_preview(*args), coarse_preview(*args)
    assert a == b
    assert a.connections > 0 and 0 <= a.open <= a.connections
    assert a.pitch_nm == 500_000 and a.budget == 500_000
    assert a.rudy["grid"][0] * a.rudy["grid"][1] == len(a.rudy["util_permille"])


def test_full_preview_writes_only_in_the_scratch_folder(board: Path, tmp_path: Path) -> None:
    read, _ = _model(board)
    key = read.static.footprints[2].key
    before = (board.read_bytes(), board.stat().st_mtime_ns)
    scratch = tmp_path / "session-tmp"
    full = full_preview(board, {key: (9 * MM, 11 * MM, 0)}, scratch, VID, refill=False)
    assert (board.read_bytes(), board.stat().st_mtime_ns) == before
    assert list(board.parent.iterdir()) == [board]
    folder = scratch / "variants" / VID
    assert folder.is_dir() and sorted(p.parent for p in folder.iterdir()) == [folder] * len(
        list(folder.iterdir())
    )
    # the scratch copy carries the move
    moved = parse_board((folder / f"{VID}.kicad_pcb").read_text(encoding="utf-8"))
    assert int(moved.placement.x[2]) == 9 * MM
    m = full.metrics
    assert set(m) == {"completion", "vias", "open", "length_mm", "route_open", "routed_key", "force_closed"}
    assert m["force_closed"] == 0  # nothing on this board is closed by breaking a HARD rule
    assert len(m["routed_key"]) == 3 and m["completion"] <= 1
    assert full.doc["tracks"] and all(len(t) == 6 for t in full.doc["tracks"])
    assert full.doc["route_hash"].startswith("sha256:")
    again = full_preview(board, {key: (9 * MM, 11 * MM, 0)}, tmp_path / "second", VID, refill=False)
    assert again.doc == full.doc and again.metrics == m


def test_full_preview_uses_the_session_text_not_the_file(board: Path, tmp_path: Path) -> None:
    """The base of the copy is the text the session gives, whatever the file on disk holds."""
    read, _ = _model(board)
    key = read.static.footprints[2].key
    session_text = board.read_text(encoding="utf-8")
    board.write_text("(kicad_pcb (version 0))\n", encoding="utf-8")  # a stale, unreadable file
    before = board.read_bytes()
    scratch = tmp_path / "session-tmp"
    full = full_preview(
        board, {key: (9 * MM, 11 * MM, 0)}, scratch, VID, refill=False, source_text=session_text
    )
    assert board.read_bytes() == before
    moved = parse_board((scratch / "variants" / VID / f"{VID}.kicad_pcb").read_text(encoding="utf-8"))
    assert int(moved.placement.x[2]) == 9 * MM
    assert full.doc["tracks"]


def test_full_preview_routes_with_the_boards_net_classes(board: Path, tmp_path: Path) -> None:
    """The project files beside the board go beside the scratch copy, so the preview routes with the
    project's net class widths, not the defaults; the board's own folder is left as it was."""
    pro = board.with_suffix(".kicad_pro")
    pro.write_text(
        json.dumps(
            {"net_settings": {"classes": [{"name": "Default", "track_width": 0.5, "clearance": 0.4}]}}
        ),
        encoding="utf-8",
    )
    dru = board.with_suffix(".kicad_dru")
    dru.write_text("(version 1)\n", encoding="utf-8")
    before = sorted((p.name, p.read_bytes()) for p in board.parent.iterdir())
    full = full_preview(board, {}, tmp_path / "s", VID, refill=False)
    assert sorted((p.name, p.read_bytes()) for p in board.parent.iterdir()) == before
    folder = tmp_path / "s" / "variants" / VID
    assert (folder / f"{VID}.kicad_pro").read_bytes() == pro.read_bytes()
    assert (folder / f"{VID}.kicad_dru").read_bytes() == dru.read_bytes()
    assert full.doc["tracks"] and {t[5] for t in full.doc["tracks"]} == {0.5}
    result = json.loads((folder / f"{VID}.route-result.json").read_text(encoding="utf-8"))
    assert [(c["width_mm"], c["clearance_mm"]) for c in result["body"]["params"]["classes"]] == [(0.5, 0.4)]
    # a later preview of a board with no project file routes with the defaults again
    pro.unlink()
    dru.unlink()
    plain = full_preview(board, {}, tmp_path / "s", VID, refill=False)
    assert not (folder / f"{VID}.kicad_pro").exists() and not (folder / f"{VID}.kicad_dru").exists()
    assert {t[5] for t in plain.doc["tracks"]} != {0.5}


def test_a_route_doc_carries_the_reason_when_not_routed(board: Path) -> None:
    read, _ = _model(board)
    cp = coarse_preview(read.static, read.placement, read.routing, load_intent(None), load_fab(None), {}, {})
    doc = route_doc("vs-" + "0" * 10, VID, BASE, cp, None, "no copy could be written")
    assert doc["full"] is None and doc["full_note"] == "no copy could be written"
    assert "full_note" not in route_doc("vs-" + "0" * 10, VID, BASE, cp, None)


def test_full_preview_refuses_a_locked_footprint(board: Path, tmp_path: Path) -> None:
    text = board.read_text(encoding="utf-8").replace(
        '(layer "F.Cu")\n', '(layer "F.Cu")\n\t\t(locked yes)\n', 1
    )
    board.write_text(text, encoding="utf-8")
    read, _ = _model(board)
    locked = [fp.key for i, fp in enumerate(read.static.footprints) if bool(read.placement.locked[i])]
    assert locked
    with pytest.raises(PreviewError):
        full_preview(board, {locked[0]: (0, 0, 0)}, tmp_path / "t", VID, refill=False)


def test_scratch_folder_is_never_the_board_folder(board: Path) -> None:
    # tmp_dir such that tmp_dir/variants/<vid> is the board's folder
    d = board.parent
    named = d.parent / "variants"
    named.mkdir()
    folder = named / VID
    folder.mkdir()
    b = folder / "board.kicad_pcb"
    b.write_bytes(board.read_bytes())
    with pytest.raises((PreviewError, PipelineError)):
        full_preview(b, {}, named.parent, VID, refill=False)


def test_route_doc_shape(board: Path, tmp_path: Path) -> None:
    from copperlint.intent.variants.model import validate

    read, facts = _model(board)
    coarse = coarse_preview(
        read.static, read.placement, read.routing, load_intent(None), load_fab(None), facts, {}
    )
    doc = route_doc("vs-0123456789", VID, BASE, coarse, None)
    assert validate(doc) == "route"
    assert doc["full"] is None and doc["coarse"]["pitch_mm"] == 0.5
    full = full_preview(board, {}, tmp_path / "x", VID, refill=False)
    doc = route_doc("vs-0123456789", VID, BASE, coarse, full.doc)
    assert validate(doc) == "route"
    assert set(doc["full"]) >= {"completion", "vias", "open", "length_mm", "route_hash", "layers", "tracks"}
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas" / "variants.schema.json").read_text("utf-8")
    )
    assert not list(Draft202012Validator(schema).iter_errors(doc))
    kept = len(full.doc["force_closed"]) + full.doc.get("force_closed_more", 0)
    assert full.metrics["force_closed"] == kept  # entries, as route@0 counts.force_closed
    placed = variant()
    placed["metrics"] = metrics(route=full.metrics)
    assert validate(placed) == "variant"
    assert not list(Draft202012Validator(schema).iter_errors(placed))


_SIM_ROW = {
    "id": "MS-DIG-AWAY:sim:0123456789ab",
    "rule": "MS-DIG-AWAY",
    "victim": "AIN",
    "aggressor": "CLK",
    "layers": ["F.Cu"],
    "coupled_nm": 4_200_000,
    "allow_nm": 5_000_000,
    "gap_nm": 180_000,
    "widths_nm": [200_000, 200_000],
    "at_nm": [1_000_000, 2_000_000],
    "reasons": ["near_allowance"],
}


def test_a_full_route_document_always_carries_the_needs_sim_list(board: Path, tmp_path: Path) -> None:
    full = full_preview(board, {}, tmp_path / "s", VID, refill=False)
    assert full.doc["needs_sim"] == [] and "needs_sim_more" not in full.doc


def test_needs_sim_rows_have_the_route_result_shape_and_are_capped() -> None:
    from copperlint.routing import sim_rows_nm

    body = {
        "needs_sim": [
            {
                "id": "MS-DIG-AWAY:sim:0123456789ab",
                "rule": "MS-DIG-AWAY",
                "victim": "AIN",
                "aggressor": "CLK",
                "layers": ["F.Cu"],
                "coupled_mm": 4.2,
                "allow_mm": 5.0,
                "gap_mm": 0.18,
                "widths_mm": [0.2, 0.2],
                "at_mm": [1.0, 2.0],
                "reasons": ["near_allowance"],
                "records": ["ns-1"],
            }
        ]
    }
    rows = sim_rows_nm(body)
    assert rows == [{**_SIM_ROW, "records": ["ns-1"]}]
    assert sim_rows_nm({}) == []


def test_the_variants_schema_checks_the_needs_sim_list(board: Path, tmp_path: Path) -> None:
    read, facts = _model(board)
    coarse = coarse_preview(
        read.static, read.placement, read.routing, load_intent(None), load_fab(None), facts, {}
    )
    full = dict(full_preview(board, {}, tmp_path / "y", VID, refill=False).doc)
    schema = json.loads(
        (Path(__file__).resolve().parents[3] / "schemas" / "variants.schema.json").read_text("utf-8")
    )
    check = Draft202012Validator(schema)
    ok = route_doc("vs-0123456789", VID, BASE, coarse, {**full, "needs_sim": [_SIM_ROW], "needs_sim_more": 3})
    assert not list(check.iter_errors(ok))
    bad = route_doc("vs-0123456789", VID, BASE, coarse, {**full, "needs_sim": [{**_SIM_ROW, "extra": 1}]})
    assert list(check.iter_errors(bad))
    many = route_doc("vs-0123456789", VID, BASE, coarse, {**full, "needs_sim": [_SIM_ROW] * 51})
    assert list(check.iter_errors(many))
