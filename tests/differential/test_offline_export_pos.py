"""An offline session's exported copy, read by ``kicad-cli pcb export pos``, holds the session's poses."""

from __future__ import annotations

import csv
import io
import shutil
import subprocess
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

import pytest

from copperlint.daemon.board import BoardOptions, BoardSession
from copperlint.daemon.jobs import JobRegistry
from copperlint.io.kicad_file.kicad_cli import locate_kicad_cli

pytestmark = pytest.mark.kicad

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


def _nm(text: str, scale: int) -> int:
    return int((Decimal(text) * scale).to_integral_value(rounding=ROUND_HALF_EVEN))


def test_exported_copy_positions_match_the_session(tmp_path: Path) -> None:
    cli = locate_kicad_cli()
    if cli is None:
        pytest.skip("kicad-cli not found")
    board = tmp_path / "src" / FIXTURE.name
    board.parent.mkdir()
    shutil.copyfile(FIXTURE, board)
    s = BoardSession("s1", "offline", board_path=board, options=BoardOptions(), job_registry=JobRegistry())
    try:
        actions = [
            {"tool": "nudge", "args": {"ref": "C1", "dx_mm": 1.234567, "dy_mm": -0.5}},
            {"tool": "rotate", "args": {"ref": "R1", "rot_deg": 270}},
            {"tool": "nudge", "args": {"ref": "R2", "dx_mm": -0.75, "dy_mm": 0.3}},
        ]
        out = s.apply(actions, "pos check", None, True, "agent:t")
        assert out["step"]["moved_refs"]
        copy = Path(s.export_copy(tmp_path / "out")["path"])
        comps = {c["ref"]: c for c in s.components()}
    finally:
        s.close()
    pos = tmp_path / "pos.csv"
    proc = subprocess.run(
        [str(cli), "pcb", "export", "pos", "--units", "mm", "--format", "csv", "--side", "both"]
        + ["-o", str(pos), str(copy)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    rows = list(csv.DictReader(io.StringIO(pos.read_text(encoding="utf-8"))))
    assert rows
    for r in rows:
        c = comps[r["Ref"]]
        # the export negates Y; the session reports KiCad board coordinates
        assert _nm(r["PosX"], 10**6) == _nm(str(c["x_mm"]), 10**6), r["Ref"]
        assert -_nm(r["PosY"], 10**6) == _nm(str(c["y_mm"]), 10**6), r["Ref"]
        assert _nm(r["Rot"], 1000) % 360000 == _nm(str(c["rot_deg"]), 1000) % 360000, r["Ref"]


def test_drc_job_runs_on_a_copy_and_merges_into_the_report(tmp_path: Path) -> None:
    import time

    if locate_kicad_cli() is None:
        pytest.skip("kicad-cli not found")
    board = tmp_path / "src" / FIXTURE.name
    board.parent.mkdir()
    shutil.copyfile(FIXTURE, board)
    before = board.read_bytes()
    s = BoardSession(
        "s1",
        "offline",
        board_path=board,
        tmp_dir=tmp_path / "run" / "tmp",
        options=BoardOptions(),
        job_registry=JobRegistry(),
    )
    try:
        job = s.run_drc()
        end = time.monotonic() + 240
        while s.job(job)["status"] in ("queued", "running") and time.monotonic() < end:
            time.sleep(0.2)
        view = s.job(job)
        assert view["status"] == "done", view
        assert view["result"]["state_hash"] == s.info()["state_hash"]
        assert s.info()["drc"]["state"] == "current"
        merged = s.report(drc=True)
        assert merged["body"]["state_hash"] == s.info()["state_hash"]
        assert not list((tmp_path / "run" / "tmp").iterdir())  # the copy is removed
    finally:
        s.close()
    assert board.read_bytes() == before
    assert sorted(p.name for p in board.parent.iterdir()) == [FIXTURE.name]
