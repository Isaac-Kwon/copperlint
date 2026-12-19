"""``copperlint route`` with kicad-cli: the refill reads the join rules (canary) and changes the fill."""

from __future__ import annotations

from pathlib import Path

import pytest
from route_cli_support import board_text

from copperlint.routing import route_file
from copperlint.solver.route import RouteOptions

pytestmark = pytest.mark.kicad


def test_refill_verifies_the_copy(tmp_path: Path) -> None:
    src = tmp_path / "in.kicad_pcb"
    src.write_bytes(board_text().encode("utf-8"))
    res = route_file(
        src,
        tmp_path / "o.kicad_pcb",
        options=RouteOptions(pour_layers=("F.Cu",)),
        verify_drc=True,
        lint_after=True,
    )
    b = res.result["body"]
    assert {n["status"] for n in b["nets"]} <= {"routed", "poured"}
    assert b["drc"]["clean"], b["drc"]
    assert "after" in b["tombstone"]  # computed on every refilled run, not only with --lint


def test_pads_the_pour_does_not_reach_are_joined(tmp_path: Path) -> None:
    src = tmp_path / "in.kicad_pcb"
    src.write_bytes(board_text().encode("utf-8"))
    res = route_file(src, tmp_path / "o.kicad_pcb", options=RouteOptions(pour_layers=("F.Cu",)))
    assert all(n["routed_connections"] == n["connections"] for n in res.result["body"]["nets"])
