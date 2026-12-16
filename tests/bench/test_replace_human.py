"""The replace_human bench tool: extra manifests and seed reaching the offboard start."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from copperlint.pipeline import ROOT, _load_text_and_board  # pyright: ignore[reportPrivateUsage]


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "replace_human", ROOT / "bench" / "solver" / "replace_human.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load_tool()
BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"


def _write_manifest(path: Path, name: str, holdout: bool) -> Path:
    flag = "holdout = true\n" if holdout else ""
    path.write_text(f'[[board]]\nname = "{name}"\n{flag}', encoding="utf-8")
    return path


def test_extra_manifest_adds_names_and_holdouts(tmp_path: Path) -> None:
    extra = _write_manifest(tmp_path / "extra.toml", "private-extra", holdout=True)
    assert "private-extra" not in tool.manifest_names()
    assert "private-extra" in tool.manifest_names([extra])
    assert "private-extra" in tool.holdout_names([extra])
    # the public manifest is still read when an extra one is given
    assert tool.manifest_names([extra]) > {"glasgow-revc3"}


def test_default_reads_only_public_manifest() -> None:
    assert tool.manifest_names() == tool.manifest_names([])
    assert tool.holdout_names() == tool.holdout_names([])
    assert "glasgow-revc3" in tool.holdout_names()


def test_main_skips_extra_holdout_board_unless_allowed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    extra = _write_manifest(tmp_path / "extra.toml", "my-board", holdout=True)
    board = tmp_path / "my-board.kicad_pcb"  # never read: the holdout check runs first
    out = tmp_path / "out.jsonl"
    base = [str(board), "--out", str(out), "--no-history"]

    tool.main([*base, "--manifest", str(extra)])
    assert "skipping holdout board my-board.kicad_pcb" in capsys.readouterr().out

    tool.main(base)  # without the extra manifest the board is not a holdout
    assert "skipping holdout" not in capsys.readouterr().out


def test_offboard_start_depends_on_seed() -> None:
    _, read = _load_text_and_board(BOARD)
    static, human = read.static, read.placement
    movable = list(range(len(static.footprints)))
    rot_sets = [[0] for _ in movable]

    def starts(seed: int) -> tuple[list[int], list[int]]:
        pl = tool.shuffle(static, human, movable, "offboard", seed, rot_sets)
        return pl.x.tolist(), pl.y.tolist()

    assert starts(1) == starts(1)
    assert starts(1) != starts(2)
