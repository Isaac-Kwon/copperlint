"""Same inputs and seed: byte-identical placement, move log and result body (same platform, same lockfile)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from place_boards import synth
from placer_helpers import run, same_bytes

from copperlint.placing import place_board
from copperlint.solver.place import PlaceConfig

ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"


@pytest.mark.parametrize("anneal", [False, True])
def test_scratch_run_repeats_exactly(anneal: bool) -> None:
    static, pl, rt, facts = synth(14, 3, off_board=True)
    kw = {"mode": "scratch", "seed": 5, "anneal": anneal, "log_level": "accepted", "anneal_levels": 3}
    a = run(static, pl, rt, facts, **kw)
    b = run(static, pl, rt, facts, **kw)
    assert same_bytes(a.placement, b.placement) and a.moved == b.moved
    assert a.recorder.move_log_bytes() == b.recorder.move_log_bytes() and a.recorder.move_log_bytes()
    assert [s.as_dict() for s in a.stages] == [s.as_dict() for s in b.stages]


def test_another_seed_may_differ_but_each_seed_repeats() -> None:
    static, pl, rt, facts = synth(14, 3, off_board=True)
    logs = {
        s: run(
            static, pl, rt, facts, mode="scratch", seed=s, anneal=True, anneal_levels=3, log_level="accepted"
        ).recorder.move_log_bytes()
        for s in (1, 2)
    }
    again = run(
        static, pl, rt, facts, mode="scratch", seed=2, anneal=True, anneal_levels=3, log_level="accepted"
    ).recorder.move_log_bytes()
    assert again == logs[2]


def test_output_copy_result_body_and_move_log_repeat(tmp_path: Path) -> None:
    def once(name: str) -> tuple[bytes, bytes, str]:
        out = tmp_path / f"{name}.kicad_pcb"
        moves = tmp_path / f"{name}.jsonl"
        res = place_board(
            BOARD,
            out,
            config=PlaceConfig(seed=3, move_routed=True, max_candidates=1500, polish_max_passes=2),
            moves_path=moves,
        )
        return out.read_bytes(), moves.read_bytes(), json.dumps(res.result["body"], sort_keys=True)

    assert once("a") == once("b")
