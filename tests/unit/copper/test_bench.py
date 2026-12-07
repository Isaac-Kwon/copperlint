"""Build and query time of the copper model on a 300-part, 5 000-segment synthetic board."""

from __future__ import annotations

import time

import pytest
from synth import BoardSpec, PadSpec, PartSpec, nm, poly, trk, via, zone

from copperlint.copper import CopperModel

pytestmark = pytest.mark.bench

COLS, ROWS = 20, 15
PITCH_X, PITCH_Y = 6.0, 5.0


def big_board() -> BoardSpec:
    """300 two-pad parts in a grid. Part i's pad 2 is joined to part i + 1's pad 1 by a 16-piece zigzag
    (every fifth net changes layer through a via); every part also has a GND pad with a via to a B.Cu pour
    whose ring has a slot per via."""
    parts: list[PartSpec] = []
    tracks = []
    vias = []
    n = COLS * ROWS
    for i in range(n):
        cx, cy = (i % COLS) * PITCH_X, (i // COLS) * PITCH_Y
        parts.append(
            PartSpec(
                f"R{i}",
                [
                    PadSpec("1", (0, 0), f"N{i - 1}" if i else None),
                    PadSpec("2", (1, 0), f"N{i}" if i < n - 1 else None),
                    PadSpec("3", (0.5, 1.2), "GND"),
                ],
                at=(cx + 1, cy + 1),
            )
        )
        vias.append(via(cx + 1.5, cy + 2.2 + 0.7, "GND"))
        tracks.append(trk(cx + 1.5, cy + 2.2, cx + 1.5, cy + 2.9, net="GND"))
    for i in range(n - 1):
        x0, y0 = (i % COLS) * PITCH_X + 2, (i // COLS) * PITCH_Y + 1
        x1, y1 = ((i + 1) % COLS) * PITCH_X + 1, ((i + 1) // COLS) * PITCH_Y + 1
        pts = [
            (
                x0 + (x1 - x0) * k / 16,
                y0 + (y1 - y0) * k / 16 + (0.3 if k % 2 and 0 < k < 16 else 0.0),
            )
            for k in range(17)
        ]
        for k in range(16):
            layer = "B.Cu" if i % 5 == 0 and 5 <= k < 11 else "F.Cu"
            tracks.append(trk(*pts[k], *pts[k + 1], net=f"N{i}", layer=layer))
        if i % 5 == 0:
            vias.append(via(*pts[5], f"N{i}"))
            vias.append(via(*pts[11], f"N{i}"))
    # B.Cu pour: outer rectangle with a thin slot cut in from the top edge for every part
    w, h = COLS * PITCH_X, ROWS * PITCH_Y
    ring_pts = [(-2.0, -2.0), (w + 2, -2.0), (w + 2, h + 2)]
    for i in reversed(range(n)):
        x = -1.0 + 0.4 * i * (w / (0.4 * n))
        ring_pts += [(x + 0.2, h + 2), (x + 0.2, h), (x, h), (x, h + 2)]
    ring_pts.append((-2.0, h + 2))
    ring = poly(*ring_pts)
    return BoardSpec(
        parts=parts,
        tracks=tracks,
        vias=vias,
        zones=[zone("B.Cu", "GND", ring)],
        plane_nets=("GND",),
    )


def test_build_and_query_time(capsys: pytest.CaptureFixture[str]) -> None:
    spec = big_board()
    t0 = time.perf_counter()
    static, placement, routing = spec.build()
    t1 = time.perf_counter()
    m = CopperModel(static, placement, routing)
    t2 = time.perf_counter()
    nets = m.build_all()
    t3 = time.perf_counter()
    segs = len(routing.tracks)
    # queries: one shortest path per signal net, all cached afterwards
    q0 = time.perf_counter()
    done = 0
    for name in m.net_names:
        g = m.net(name)
        if len(g.pads) >= 2:
            a, b = g.pads[0], g.pads[-1]
            if g.shortest_path(a, b) is not None:
                done += 1
    q1 = time.perf_counter()
    gnd = m.net("GND")
    states = m.routing_summary()
    q2 = time.perf_counter()
    msg = (
        f"parts={len(static.footprints)} segments={segs} vias={len(routing.vias)} nets={nets}\n"
        f"construct board {t1 - t0:.3f}s  model init {t2 - t1:.3f}s  build all nets {t3 - t2:.3f}s\n"
        f"shortest path per net ({done} nets) {q1 - q0:.3f}s  summary {q2 - q1:.3f}s"
        f"  gnd nodes {gnd.node_count}"
    )
    with capsys.disabled():
        print("\n" + msg)
    assert segs >= 4500
    assert (t2 - t1) + (t3 - t2) < 1.0, msg
    assert len(states["fully_connected"]) >= 250
    assert nm(1) == 1_000_000
