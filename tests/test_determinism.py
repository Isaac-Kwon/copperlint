"""Same board, different hash seeds, separate processes: byte-identical report bodies."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from golden_slices import committed_boards

SCRIPT = """
import sys
from copperlint.io.component_loader import ComponentKnowledge
from copperlint.pipeline import lint_board
from copperlint.rules.report import body_bytes
knowledge = ComponentKnowledge(read_heights=False)
report = lint_board(sys.argv[1], generated_at="2026-01-01T00:00:00Z", knowledge=knowledge).report
sys.stdout.buffer.write(body_bytes(report["body"]))
"""


def _body(board: str, seed: str) -> bytes:
    env = {**os.environ, "PYTHONHASHSEED": seed}
    res = subprocess.run(
        [sys.executable, "-c", SCRIPT, board], env=env, capture_output=True, check=True, timeout=300
    )
    return res.stdout


@pytest.mark.parametrize("name", sorted(committed_boards()))
def test_body_bytes_do_not_depend_on_hash_seed(name: str) -> None:
    board = str(committed_boards()[name])
    a, b = _body(board, "1"), _body(board, "4242")
    assert a and a == b
