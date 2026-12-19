"""A routed and refilled copy has no DRC finding on a new item, and no pour pad is left apart."""

from __future__ import annotations

from pathlib import Path

import pytest
from route_cli_support import board_text

from copperlint.routing import route_file
from copperlint.solver.route import RouteOptions

pytestmark = pytest.mark.kicad


def test_no_finding_on_new_items_and_no_open_pour_pad(tmp_path: Path) -> None:
    src = tmp_path / "in.kicad_pcb"
    src.write_bytes(board_text().encode("utf-8"))
    res = route_file(
        src, tmp_path / "o.kicad_pcb", options=RouteOptions(pour_layers=("F.Cu",)), verify_drc=True
    )
    b = res.result["body"]
    assert b["drc"]["findings_on_new_tracks"] == []
    assert b["drc"]["worse_types"] == []
    assert all(n["routed_connections"] == n["connections"] for n in b["nets"])
    assert not any(j["source"] == "starved" for j in b["joins"]) or b["counts"]["unrouted"] == 0
