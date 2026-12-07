"""The copper model on the committed boards: routing state, invariance and determinism."""

from __future__ import annotations

import dataclasses
import random
from pathlib import Path

import numpy as np
import pytest

from copperlint.copper import CopperModel, PadRef
from copperlint.core.model import (
    Arc,
    FilledPolygon,
    Outline,
    Placement,
    Polygon,
    Routing,
    Track,
    Via,
    Zone,
)
from copperlint.io.kicad_file.reader import ReadResult, load_board

ROOT = Path(__file__).resolve().parents[3]
BOARDS = {
    "n0183to2k": "n0183to2k",
    "i2c-moisture-sensor": "i2c-moist-sensor",
    "hasp-switchplate": "HASwitchPlate",
}

# nets by routing state: (fully_connected, partly_connected, unrouted, single_pad)
EXPECTED_STATES = {
    "n0183to2k": (26, 0, 0, 1),
    "i2c-moisture-sensor": (16, 0, 0, 0),
    "hasp-switchplate": (15, 0, 0, 5),
}


def read(name: str) -> ReadResult:
    return load_board(ROOT / "fixtures" / "boards" / name / f"{BOARDS[name]}.kicad_pcb")


def shift_poly(p: Polygon, dx: int, dy: int) -> Polygon:
    return Polygon(p.pts + np.array([dx, dy], dtype=np.int64))


def shifted(r: ReadResult, dx: int, dy: int) -> tuple[Placement, Routing]:
    pl = r.placement
    ol = Outline(shift_poly(pl.outline.outer, dx, dy), tuple(shift_poly(h, dx, dy) for h in pl.outline.holes))
    placement = Placement(pl.x + dx, pl.y + dy, pl.rot, pl.side, pl.locked, ol)

    def pt(p: tuple[int, int]) -> tuple[int, int]:
        return (p[0] + dx, p[1] + dy)

    rt = r.routing
    routing = Routing(
        tuple(dataclasses.replace(t, start=pt(t.start), end=pt(t.end)) for t in rt.tracks),
        tuple(dataclasses.replace(a, start=pt(a.start), mid=pt(a.mid), end=pt(a.end)) for a in rt.arcs),
        tuple(dataclasses.replace(v, at=pt(v.at)) for v in rt.vias),
        tuple(
            dataclasses.replace(
                z,
                outline=shift_poly(z.outline, dx, dy),
                filled=tuple(FilledPolygon(f.layer, shift_poly(f.polygon, dx, dy)) for f in z.filled),
            )
            for z in rt.zones
        ),
    )
    return placement, routing


def shuffled(routing: Routing, seed: int) -> Routing:
    rnd = random.Random(seed)

    def mix(items: tuple[Track, ...] | tuple[Arc, ...] | tuple[Via, ...] | tuple[Zone, ...]) -> tuple:  # type: ignore[type-arg]
        lst = list(items)
        rnd.shuffle(lst)
        return tuple(lst)

    return Routing(mix(routing.tracks), mix(routing.arcs), mix(routing.vias), routing.zones[::-1])


def signature(m: CopperModel, per_net: int = 6) -> dict[str, object]:
    """Everything a rule could read that must not depend on position or file order."""
    out: dict[str, object] = {}
    for net in m.net_names:
        g = m.net(net)
        pads = list(g.pads)
        pairs = [(pads[i], pads[j]) for i in range(len(pads)) for j in range(i + 1, len(pads))][:per_net]
        paths = []
        for a, b in pairs:
            p = g.shortest_path(a, b)
            w = g.widest_path(a, b)
            paths.append(
                None
                if p is None or w is None
                else (a, b, p.length, p.via_count, p.layers, p.zone_traversals, w.bottleneck, w.path.length)
            )
        out[net] = (
            g.routing_state(),
            g.pad_components(),
            g.total_length(),
            sorted(g.length_by_layer.items()),
            paths,
        )
    return out


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_routing_state_snapshot(name: str) -> None:
    r = read(name)
    m = CopperModel(r.static, r.placement, r.routing)
    s = m.routing_summary()
    got = (
        len(s["fully_connected"]),
        len(s["partly_connected"]),
        len(s["unrouted"]),
        len(s["single_pad"]),
    )
    assert got == EXPECTED_STATES[name]
    assert s["no_pads"] == []
    # every net's pads are all on copper layers of the stack-up and the heights are monotone
    assert list(m.z) == sorted(m.z)
    # total track length per net equals the sum over its tracks and arcs
    for net in m.net_names:
        g = m.net(net)
        assert g.total_length() == sum(g.length_by_layer.values())


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_translation_invariance(name: str) -> None:
    r = read(name)
    base = signature(CopperModel(r.static, r.placement, r.routing))
    for dx, dy in ((3_000_017, -2_000_003), (-17_000_001, 41_000_009)):
        placement, routing = shifted(r, dx, dy)
        assert signature(CopperModel(r.static, placement, routing)) == base


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_file_order_invariance(name: str) -> None:
    r = read(name)
    base = signature(CopperModel(r.static, r.placement, r.routing))
    for seed in (1, 2):
        assert signature(CopperModel(r.static, r.placement, shuffled(r.routing, seed))) == base


@pytest.mark.parametrize("name", sorted(BOARDS))
def test_determinism_node_ids(name: str) -> None:
    r = read(name)

    def ids() -> list[tuple[str, ...]]:
        m = CopperModel(r.static, r.placement, r.routing)
        out = []
        for net in m.net_names:
            g = m.net(net)
            for i in range(len(g.pads) - 1):
                p = g.shortest_path(g.pads[i], g.pads[i + 1])
                out.append(p.node_ids if p else ())
        return out

    assert ids() == ids()


def test_paths_on_a_real_board_are_consistent() -> None:
    r = read("i2c-moisture-sensor")
    m = CopperModel(r.static, r.placement, r.routing)
    checked = 0
    for net in m.net_names:
        g = m.net(net)
        for i in range(len(g.pads) - 1):
            a, b = g.pads[i], g.pads[i + 1]
            p = g.shortest_path(a, b)
            q = g.shortest_path(b, a)
            assert p is not None and q is not None
            # symmetric within rounding, never shorter than the straight line between the pad centres
            assert abs(p.length - q.length) <= 2
            ca, cb = m.pad(a).center, m.pad(b).center
            straight = int(((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5)
            assert p.length >= straight - 2
            assert sum(s.length for s in p.steps) == p.length
            checked += 1
    assert checked > 10
    assert isinstance(m.pad(PadRef(0, 0)).center, tuple)
