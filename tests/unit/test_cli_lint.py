"""``copperlint lint`` and ``copperlint facts``: output shapes and exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from golden_slices import committed_boards

from copperlint.cli import main
from copperlint.pipeline import PipelineError, load_fab, load_intent

BOARD = str(committed_boards()["n0183to2k"])


def test_lint_json_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["lint", BOARD])
    out = capsys.readouterr().out
    report = json.loads(out)
    assert report["schema"] == "copperlint/report@0"
    assert code == (1 if report["body"]["summary"]["hard"] else 0)


def test_lint_summary_and_output_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "report.json"
    code = main(["lint", BOARD, "--summary", "-o", str(target)])
    text = capsys.readouterr().out
    assert text.startswith("HARD ")
    assert "Coverage:" in text
    report = json.loads(target.read_text(encoding="utf-8"))
    assert code == (1 if report["body"]["summary"]["hard"] else 0)


def test_missing_board_is_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["lint", "no-such-board.kicad_pcb"]) == 2
    assert "error:" in capsys.readouterr().err


def test_usage_error_is_exit_2() -> None:
    assert main(["lint"]) == 2
    assert main(["lint", BOARD, "--bogus"]) == 2


def test_unknown_fab_is_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["lint", BOARD, "--fab", "nope"]) == 2
    assert "unknown fab profile" in capsys.readouterr().err


def test_fab_by_name_and_by_profile_name() -> None:
    assert load_fab("jlcpcb_2l_standard")["name"] == "jlcpcb_2l_std@2026-12"
    assert load_fab("jlcpcb_2l_std@2026-12")["name"] == "jlcpcb_2l_std@2026-12"


def test_fab_is_recorded_in_fab_hash(capsys: pytest.CaptureFixture[str]) -> None:
    main(["lint", BOARD])
    plain = json.loads(capsys.readouterr().out)["body"]["inputs"]["fab_hash"]
    main(["lint", BOARD, "--fab", "jlcpcb_2l_standard"])
    with_fab = json.loads(capsys.readouterr().out)["body"]["inputs"]["fab_hash"]
    assert plain != with_fab


def test_intent_is_validated(tmp_path: Path) -> None:
    bad = tmp_path / "intent.yaml"
    bad.write_text("schema: copperlint/intent@0\n", encoding="utf-8")
    with pytest.raises(PipelineError):
        load_intent(bad)
    assert main(["lint", BOARD, "--intent", str(bad)]) == 2


def test_intent_example_loads() -> None:
    root = Path(__file__).resolve().parents[2]
    doc = load_intent(root / "schemas" / "examples" / "intent.example.yaml")
    assert doc["schema"] == "copperlint/intent@0"


def test_facts_prints_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["facts", BOARD]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), dict)
