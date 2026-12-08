"""Board sessions honour the KiCad project's DRC exclusions like ``lint_board``, with the same opt-out."""

from __future__ import annotations

import importlib.util
from dataclasses import replace
from pathlib import Path
from typing import Any

from copperlint.bridge.model_backend import ModelBackend
from copperlint.daemon.board import BoardSession
from copperlint.daemon.jobs import JobRegistry
from copperlint.pipeline import lint_board

from .boards import FAST

_SRC = Path(__file__).resolve().parents[1] / "io" / "test_project_exclusions.py"
_spec = importlib.util.spec_from_file_location("_io_project_exclusions", _SRC)
assert _spec is not None and _spec.loader is not None
_io: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_io)


def _overlap(report: Any) -> list[str]:
    return sorted(
        ",".join(sorted(v["refs"])) for v in report["body"]["violations"] if v["rule"] == "HARD-OVERLAP"
    )


def _board(tmp_path: Path) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_io.BOARD, encoding="utf-8")
    pro = _io.project(_io.marker("courtyards_overlap", _io.uid("J1"), _io.uid("J2")), "socketed")
    (tmp_path / "b.kicad_pro").write_text(pro, encoding="utf-8")
    return pcb


def _session(pcb: Path, tmp_path: Path, mode: str, **opt: Any) -> BoardSession:
    options = replace(FAST, **opt)
    kw: dict[str, Any] = {"board_path": pcb}
    if mode == "live":
        kw = {"backend_factory": lambda: ModelBackend(pcb)}
    s = BoardSession(
        "s1",
        mode,
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "tmp",
        options=options,
        job_registry=JobRegistry(),
        **kw,
    )
    return s


def test_offline_and_live_sessions_exempt_excluded_pairs(tmp_path: Path) -> None:
    pcb = _board(tmp_path)
    want = lint_board(pcb, generated_at="t")
    assert _overlap(want.report) == ["U1,U2"]
    for mode in ("offline", "live"):
        s = _session(pcb, tmp_path, mode)
        try:
            body = s.report()
            assert _overlap(body) == ["U1,U2"], mode
            assert body["body"]["inputs"]["intent_hash"] == want.report["body"]["inputs"]["intent_hash"]
            assert any("J1|J2" in n for n in s.exclusion_notes)
        finally:
            s.close()


def test_opt_out_keeps_every_overlap(tmp_path: Path) -> None:
    pcb = _board(tmp_path)
    s = _session(pcb, tmp_path, "offline", project_exclusions=False)
    try:
        assert _overlap(s.report()) == ["J1,J2", "U1,U2"]
        assert s.exclusion_notes == []
    finally:
        s.close()
