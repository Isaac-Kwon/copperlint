"""The plan's ``place.part_gap_mm``: the steps keep room for a track between parts; reports stay."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from assembly_support import FAST_PARAMS, stripped_board

from copperlint.assemble_cli import OfflineBackend
from copperlint.assembling import Assembler
from copperlint.part_gap import assembled_gap, board_gap
from copperlint.placing import _assembled_gap, place_board
from copperlint.rules.engine import lint
from copperlint.solver.place import PlaceConfig

BOARD = "i2c-moisture-sensor"


def _run(tmp_path: Path, name: str, place: dict[str, Any], intent_gap: float | None = None) -> OfflineBackend:
    be = OfflineBackend(stripped_board(tmp_path, BOARD), tmp_path / name / "assembly.yaml", None, None)
    if intent_gap is not None:
        entry = {
            "params": {"gap_mm": intent_gap},
            "status": "approved",
            "provenance": {"source": "user", "citation": "test"},
        }
        be.intent = {**be.intent, "rules": {"DFA-SPACE": entry}}
    asm = Assembler(be)
    params = {**FAST_PARAMS["params"], "place": {**FAST_PARAMS["params"].get("place", {}), **place}}
    asm.propose(start="proposal", replace=False, ops=[{**FAST_PARAMS, "params": params}], expected=None,
                dry_run=False)  # fmt: skip
    assert asm.auto(400)["stopped"] == "done"
    return be


def _tight(be: OfflineBackend, gap_mm: float) -> int:
    """Pairs of parts closer than ``gap_mm``, courtyard to courtyard."""
    rs = be.ruleset.with_param_overrides({"DFA-SPACE": {"gap_mm": gap_mm}})
    rep = lint(be.static, be.placement, be.routing, {}, be.fab, rs, facts=be.facts)
    return int(rep["body"]["summary"]["by_rule"]["DFA-SPACE"]["count"])


def _poses(be: OfflineBackend) -> list[int]:
    return [*be.placement.x.tolist(), *be.placement.y.tolist(), *be.placement.rot.tolist()]


def test_parts_keep_room_for_a_track(tmp_path: Path) -> None:
    packed, spaced = _run(tmp_path, "a", {"part_gap_mm": 0}), _run(tmp_path, "b", {})
    assert _tight(spaced, 0.3) < _tight(packed, 0.3)
    # the board's lint keeps its own limit
    params = spaced.lint_body()["ruleset"]["rules"]["DFA-SPACE"]["params"]
    assert params["gap_mm"]["value"] == 0.0


def test_a_gap_of_the_intent_wins(tmp_path: Path) -> None:
    by_intent = _run(tmp_path, "a", {}, intent_gap=0.0)
    assert _poses(by_intent) == _poses(_run(tmp_path, "b", {"part_gap_mm": 0}))


@pytest.mark.parametrize(("own", "used"), [(None, 0.4), (0.1, 0.1)])
def test_a_gap_of_the_rule_set_wins(tmp_path: Path, own: float | None, used: float) -> None:
    be = OfflineBackend(stripped_board(tmp_path, BOARD), tmp_path / "p" / "assembly.yaml", None, None)
    if own is not None:
        be.ruleset = be.ruleset.with_param_overrides({"DFA-SPACE": {"gap_mm": own}})
    asm = Assembler(be)
    asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
    ctx = asm._load()
    assert ctx is not None and ctx.snap.ruleset.param_overrides["DFA-SPACE"]["gap_mm"] == used
    without = replace(ctx.snap.ruleset, rules=(), param_overrides={})
    assert Assembler._spaced(replace(ctx.snap, ruleset=without), ctx.plan.params).ruleset is without


def _project(board: Path, width: float, clearance: float) -> None:
    cls = {"name": "Default", "track_width": width, "clearance": clearance}
    board.with_suffix(".kicad_pro").write_text(
        json.dumps({"net_settings": {"classes": [cls]}}), encoding="utf-8"
    )


def test_the_gap_is_track_width_plus_clearance_of_the_project(tmp_path: Path) -> None:
    board = stripped_board(tmp_path, BOARD)
    board.with_suffix(".kicad_pro").unlink(missing_ok=True)
    assert board_gap(board) == board_gap(None) == 400_000
    _project(board, 0.15, 0.13)
    assert board_gap(board) == 280_000
    asm = Assembler(OfflineBackend(board, tmp_path / "p" / "assembly.yaml", None, None))
    asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
    ctx = asm._load()
    assert ctx is not None and ctx.snap.ruleset.param_overrides["DFA-SPACE"]["gap_mm"] == 0.28


def test_only_an_assembled_plan_of_this_board_gives_the_placer_a_gap(tmp_path: Path) -> None:
    board = tmp_path / "b.kicad_pcb"
    doc: dict[str, Any] = {"board": {"file": board.name}, "clusters": [{"status": "todo"}]}
    assert assembled_gap(None, board) is None and assembled_gap(doc, board) is None
    doc["clusters"].append({"status": "placed"})
    assert assembled_gap(doc, board) == 400_000
    assert assembled_gap({**doc, "params": {"place": {"part_gap_mm": 0.1}}}, board) == 100_000
    assert assembled_gap({**doc, "board": {"file": "other.kicad_pcb"}}, board) is None


def test_the_placer_keeps_the_gap_on_an_assembled_board(tmp_path: Path) -> None:
    be = _run(tmp_path, "a", {})
    folder = tmp_path / "out"
    (folder / "copperlint").mkdir(parents=True)
    board = Path(shutil.copy(be.board, folder))
    cfg = PlaceConfig(mode="scratch", max_candidates=6_000)
    plain = place_board(board, tmp_path / "plain.kicad_pcb", config=cfg)
    assert "part_gap_mm" not in plain.result["body"]
    plan = folder / "copperlint" / "assembly.yaml"
    shutil.copy(be.plan_out, plan)
    kept = place_board(board, tmp_path / "kept.kicad_pcb", config=cfg)
    assert kept.result["body"]["part_gap_mm"] == 0.4 and not any("gap" in w for w in kept.warnings)

    def tight(path: Path) -> int:
        return _tight(OfflineBackend(path, tmp_path / "x.yaml", None, None), 0.3)

    assert tight(kept.out) < tight(plain.out)
    plan.write_text("clusters: 3\n", encoding="utf-8")
    gap, warnings = _assembled_gap(board)
    assert gap is None and "no gap for tracks" in warnings[0]
