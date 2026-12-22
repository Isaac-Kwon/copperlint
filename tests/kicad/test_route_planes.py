"""A 4-layer copy routed with inner planes: planes reported, fanout vias counted, DRC clean on new items."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.route.four_layer import to_four_layer  # noqa: E402
from copperlint.routing import route_file  # noqa: E402
from copperlint.solver.route import RouteOptions  # noqa: E402

pytestmark = pytest.mark.kicad

N0183 = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


def test_four_layer_copy_routes_with_planes_and_clean_drc(tmp_path: Path) -> None:
    src = tmp_path / "n0183to2k-4l.kicad_pcb"
    src.write_text(to_four_layer(N0183.read_text(encoding="utf-8")), encoding="utf-8")
    res = route_file(src, tmp_path / "out.kicad_pcb", options=RouteOptions(), verify_drc=True)
    b = res.result["body"]

    planes = b["planes"]
    assert {p["layer"] for p in planes} <= {"In1.Cu", "In2.Cu"}
    assert {p["role"] for p in planes} <= {"ground", "power"}
    known = {"board_zone", "layer_usage", "default"}
    assert all(p["source"].startswith("intent:") or p["source"] in known for p in planes)

    assert b["drc"]["findings_on_new_tracks"] == []
    assert b["drc"]["worse_types"] == []
    assert b["counts"]["fanout_vias"] == sum(n["fanout_vias"] for n in b["nets"])
    assert all(n["routed_connections"] == n["connections"] for n in b["nets"] if n["connections"])
