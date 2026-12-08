"""``copperlint place``: separate copy only, result file, reader round trip, hash-seed independence."""

from __future__ import annotations

import difflib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from copperlint.cli import main
from copperlint.core.model import static_hash
from copperlint.io.kicad_file.reader import load_board
from copperlint.pipeline import PipelineError
from copperlint.placing import check_output_path, place_board
from copperlint.solver.place import PlaceConfig

ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"
SCHEMA = json.loads((ROOT / "schemas" / "place.schema.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def outcome(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    d = tmp_path_factory.mktemp("place")
    before = (BOARD.read_bytes(), BOARD.stat().st_mtime_ns)
    out = d / "copy.kicad_pcb"
    res = place_board(
        BOARD, out, config=PlaceConfig(move_routed=True, max_candidates=2500, polish_max_passes=2)
    )
    return {"res": res, "out": out, "before": before}


def test_input_board_is_untouched(outcome: dict[str, Any]) -> None:
    assert (BOARD.read_bytes(), BOARD.stat().st_mtime_ns) == outcome["before"]


def test_result_validates_against_the_schema(outcome: dict[str, Any]) -> None:
    doc = outcome["res"].result
    Draft202012Validator.check_schema(SCHEMA)
    errors = sorted(Draft202012Validator(SCHEMA, format_checker=FormatChecker()).iter_errors(doc), key=str)
    assert not errors, "\n".join(f"{list(e.absolute_path)}: {e.message}" for e in errors)
    assert doc["body"]["moved"] and doc["body"]["stages"][-1]["name"] == "polish"
    body = doc["body"]
    for r in body["by_rule"]:
        assert r["verdict"] in ("improved", "same", "worsened")
    assert body["score_after"]["hard"] <= body["score_before"]["hard"]


def test_copy_reads_back_to_the_result_poses(outcome: dict[str, Any]) -> None:
    out: Path = outcome["out"]
    a, b = load_board(BOARD), load_board(out)
    assert static_hash(a.static) == static_hash(b.static)  # pads and courtyards unchanged in footprint frame
    moved = {m["ref"]: m["to"] for m in outcome["res"].result["body"]["moved"]}
    assert moved
    ox, oy = a.static.origin
    for i, fp in enumerate(a.static.footprints):
        if fp.ref in moved:
            to = moved[fp.ref]
            assert abs((int(b.placement.x[i]) + ox) / 1e6 - to["x_mm"]) < 1e-6
            assert abs((int(b.placement.y[i]) + oy) / 1e6 - to["y_mm"]) < 1e-6
            assert int(b.placement.rot[i]) / 1000 == to["rot_deg"]
        else:
            assert (int(b.placement.x[i]), int(b.placement.y[i]), int(b.placement.rot[i])) == (
                int(a.placement.x[i]),
                int(a.placement.y[i]),
                int(a.placement.rot[i]),
            )


def test_only_position_lines_differ(outcome: dict[str, Any]) -> None:
    old = BOARD.read_text(encoding="utf-8").splitlines()
    new = Path(outcome["out"]).read_text(encoding="utf-8").splitlines()
    assert len(old) == len(new)
    changed = [
        line
        for line in difflib.unified_diff(old, new, lineterm="", n=0)
        if line[:1] in "+-" and line[:3] not in ("+++", "---")
    ]
    assert changed and all("(at " in line for line in changed)


def test_refusals(tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="input"):
        check_output_path(BOARD, BOARD, False)
    existing = tmp_path / "x.kicad_pcb"
    existing.write_text("x", encoding="utf-8")
    with pytest.raises(PipelineError, match="exists"):
        check_output_path(BOARD, existing, False)
    check_output_path(BOARD, existing, True)
    with pytest.raises(PipelineError, match="input"):
        check_output_path(BOARD, BOARD, True)
    with pytest.raises(PipelineError, match="private"):
        check_output_path(BOARD, ROOT / "private" / "a.kicad_pcb", False)
    with pytest.raises(PipelineError, match="private"):
        check_output_path(BOARD, ROOT / "docs" / "private" / "a.kicad_pcb", False)


def test_cli_refuses_the_input_path(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["place", str(BOARD), "-o", str(BOARD)]) == 2
    assert "refusing" in capsys.readouterr().err


def test_keep_routing_in_scratch_needs_move_routed(tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="move-routed"):
        place_board(BOARD, tmp_path / "o.kicad_pcb", config=PlaceConfig(mode="scratch"), keep_routing=True)


def test_scratch_strips_old_copper_of_moved_nets_in_the_copy_only(tmp_path: Path) -> None:
    before = BOARD.read_bytes()
    cfg = PlaceConfig(mode="scratch", max_candidates=6000, polish_max_passes=1)
    res = place_board(BOARD, tmp_path / "s.kicad_pcb", config=cfg)
    assert BOARD.read_bytes() == before
    info = res.result["body"]["routing"]
    assert info["stripped"] and info["removed_by_net"]
    assert sum(info["removed"].values()) > 0
    a, b = load_board(BOARD).routing, load_board(res.out).routing
    assert len(b.tracks) + len(b.arcs) + len(b.vias) < len(a.tracks) + len(a.arcs) + len(a.vias)
    assert len(b.zones) == len(a.zones)
    for net, c in info["removed_by_net"].items():
        assert not any(t.net == net for t in b.tracks)
        assert not any(v.net == net for v in b.vias)
        assert c["tracks"] + c["vias"] + c["zone_fills"] > 0


def _cli(out: Path, hash_seed: str) -> tuple[bytes, bytes, str]:
    env = {**os.environ, "PYTHONHASHSEED": hash_seed}
    moves = out.with_suffix(".jsonl")
    args = [sys.executable, "-m", "copperlint", "place", str(BOARD), "-o", str(out), "--move-routed"]
    args += ["--budget", "1500", "--seed", "2", "--moves", str(moves), "--overwrite-copy"]
    done = subprocess.run(args, capture_output=True, env=env, cwd=ROOT)
    assert done.returncode in (0, 1), done.stderr  # 1: HARD findings remain
    doc = json.loads(Path(str(out) + ".place.json").read_text(encoding="utf-8"))
    return out.read_bytes(), moves.read_bytes(), json.dumps(doc["body"], sort_keys=True)


def test_result_is_identical_across_hash_seeds(tmp_path: Path) -> None:
    runs = [_cli(tmp_path / f"h{h}.kicad_pcb", h) for h in ("0", "1", "12345")]
    assert runs[0] == runs[1] == runs[2]
    assert runs[0][1]  # the move log is not empty


def test_lock_packed_groups_writes_locks_only_on_request(tmp_path: Path) -> None:
    cfg = {"mode": "scratch", "move_routed": True, "max_candidates": 1500, "polish_max_passes": 1}
    plain = place_board(BOARD, tmp_path / "a.kicad_pcb", config=PlaceConfig(**cfg))  # type: ignore[arg-type]
    locking = place_board(
        BOARD,
        tmp_path / "b.kicad_pcb",
        config=PlaceConfig(lock_packed_groups=True, **cfg),  # type: ignore[arg-type]
    )
    assert plain.result["body"]["locked"] == [] and "(locked yes)" not in plain.text
    locked = locking.result["body"]["locked"]
    assert locked and locking.text.count("(locked yes)") >= len(locked)
    a, b = load_board(BOARD), load_board(tmp_path / "b.kicad_pcb")
    refs = {x["ref"] for x in locked}
    for i, fp in enumerate(a.static.footprints):
        was = bool(a.placement.locked[i])
        assert bool(b.placement.locked[i]) == (was or fp.ref in refs)
    assert not any(r in {u["ref"] for u in locking.result["body"]["frozen"]} for r in refs)
