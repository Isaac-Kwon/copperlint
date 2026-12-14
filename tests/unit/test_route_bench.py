"""Router bench smoke test (marker ``bench``): one committed fixture board, stripped and routed."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from bench.route.boards import COMMITTED, FIXTURES, BenchBoard  # noqa: E402
from bench.route.run import bench_board, history_entries, table  # noqa: E402


@pytest.mark.bench
@pytest.mark.kicad
def test_route_bench_on_one_fixture(tmp_path: Path) -> None:
    source = FIXTURES / COMMITTED[1]
    project = source.with_suffix(".kicad_pro")  # not every committed board has one
    spec = BenchBoard("i2c-moisture-sensor", "public", source, project if project.is_file() else None)
    before = source.read_bytes()
    record = bench_board(spec, tmp_path, timeout_s=600.0, repeat=1)
    assert "error" not in record, record
    assert record["routed"] <= record["connections"]
    assert record["human"]["routed"] > 0
    assert record["freerouting"]["status"] in ("ok", "skipped", "timeout", "error")
    assert "i2c-moisture-sensor" in table([record])
    assert history_entries([record], "smoke")[0]["mode"] == "route"
    assert source.read_bytes() == before
