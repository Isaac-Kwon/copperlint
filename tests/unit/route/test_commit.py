"""No committed track or via fails the exact check against everything else on the board."""

from __future__ import annotations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect
from wire_support import too_close

from copperlint.copper import CopperModel
from copperlint.core.model import Routing
from copperlint.solver.route import route_board
from copperlint.solver.wire import Obstacles, WireRules

NETS = ("A", "B", "C", "GND")
spot = st.tuples(st.integers(0, 4), st.integers(0, 3))


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(spot, min_size=3, max_size=8, unique=True),
    st.lists(st.sampled_from(NETS), min_size=16, max_size=16),
)
def test_every_new_item_passes_the_exact_check(spots: list[tuple[int, int]], nets: list[str]) -> None:
    parts = [
        PartSpec(f"R{i}", [PadSpec("1", (0, 0), nets[2 * i]), PadSpec("2", (1, 0), nets[2 * i + 1])], at=at)
        for i, at in enumerate((2 + 2.5 * x, 2 + 2 * y) for x, y in spots)
    ]
    static, pl, rt = BoardSpec(parts=parts, outline=rect(0, 0, 15, 10)).build()
    rules = WireRules()
    res = route_board(static, pl, rt, {}, {}, {"nets": [{"name": "GND", "kind": "ground"}]}, rules)

    final = Routing(res.tracks, (), res.vias, ())
    model = CopperModel(static, pl, final)
    everything = Obstacles(static, pl, final, model, rules)
    for t in res.tracks:
        assert t.net is not None
        layer = model.layer_of(t.layer)
        assert layer is not None
        pads = set(model.net_pads(t.net))
        points = (t.start, t.end)
        assert everything.blocker(layer, points, t.width, t.net, pads, own_net_holes=True) is None
        assert too_close(static, pl, final, t, rules.for_net(t.net).clearance) == []
    for i, v in enumerate(res.vias):
        assert v.net is not None
        others = Routing(res.tracks, (), res.vias[:i] + res.vias[i + 1 :], ())
        obs = Obstacles(static, pl, others, CopperModel(static, pl, others), rules)
        assert obs.via_blocker(v.at, v.size, v.drill, (0, 1), v.net) is None


def test_obstacles_rollback_takes_the_added_items_away() -> None:
    """The scratch round of the exact check adds copper and takes it away again: the items and their index
    entries are back as they were."""
    from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect

    from copperlint.copper import CopperModel
    from copperlint.core.model import Track
    from copperlint.solver.wire import Obstacles, WireRules

    static, pl, rt = BoardSpec(
        parts=[PartSpec("R1", [PadSpec("1", (0, 0), "A")], at=(2, 5))], outline=rect(0, 0, 10, 10)
    ).build()
    obs = Obstacles(static, pl, rt, CopperModel(static, pl, rt), WireRules())
    before = (len(obs.items), {k: list(v) for k, v in obs.grids[0].cells.items()})
    mark = obs.mark()
    obs.add_track(Track((0, 0), (5_000_000, 0), 200_000, obs.model.layers[0], "A", "u"))
    assert len(obs.items) == before[0] + 1
    obs.rollback(mark)
    assert (len(obs.items), {k: list(v) for k, v in obs.grids[0].cells.items()}) == before
