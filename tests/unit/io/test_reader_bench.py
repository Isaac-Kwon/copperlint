import time

import pytest
from boards import board, footprint

from copperlint.io.kicad_file.reader import parse_board

pytestmark = pytest.mark.bench


def test_thousand_footprints_ten_thousand_tracks_under_two_seconds() -> None:
    fps = "".join(
        footprint(f"R{i}", f"{101 + (i % 30) * 0.6} {101 + (i // 30) * 0.5}", uuid=f"u{i}")
        for i in range(1000)
    )
    tracks = "".join(
        f"(segment (start {101 + (i % 100) * 0.1} {101 + i // 100 * 0.1}) (end {101.05 + (i % 100) * 0.1} "
        f'{101 + i // 100 * 0.1}) (width 0.2) (layer "F.Cu") (net "N{i % 50}") (uuid "t{i}"))'
        for i in range(10_000)
    )
    text = board(fps + tracks)
    start = time.perf_counter()
    r = parse_board(text)
    elapsed = time.perf_counter() - start
    assert len(r.static.footprints) == 1000 and len(r.routing.tracks) == 10_000
    assert elapsed < 2.0, f"took {elapsed:.2f}s"
