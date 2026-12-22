"""The router on a 4-layer board: plane nets get fanout vias and the result says so."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from four_layer_support import four_layer_board  # noqa: E402
from routed_board_builder import BoardSpec, PadSpec, PartSpec, rect  # noqa: E402

from bench.route.boards import synthetic, synthetic4  # noqa: E402
from copperlint.copper.values import PadRef  # noqa: E402
from copperlint.solver.route import RouteOptions, RouteResult, route_board  # noqa: E402
from copperlint.solver.wire import WireRules  # noqa: E402

FACTS: dict[str, Any] = {
    "nets": [
        {"name": "GND", "kind": "ground"},
        {"name": "+3V3", "kind": "power"},
        {"name": "SIG", "kind": "signal"},
    ]
}
SCHEMA = json.loads((ROOT / "schemas" / "route.schema.json").read_text(encoding="utf-8"))


def _route(options: RouteOptions | None = None) -> tuple[RouteResult, Any]:
    static, pl, rt = four_layer_board()
    res = route_board(
        static, pl, rt, {}, {}, FACTS, WireRules(), options or RouteOptions(iterations=2, budget=2_000_000)
    )
    return res, static


def test_default_planes_are_ground_then_power() -> None:
    res, _ = _route()
    assert [(r.layer, r.net, r.source) for r in res.planes] == [
        ("In1.Cu", "GND", "default"),
        ("In2.Cu", "+3V3", "default"),
    ]
    assert {z.layer for z in res.zones} == {"In1.Cu", "In2.Cu"}


def test_every_smd_plane_pad_gets_a_fanout_via_or_a_reported_miss() -> None:
    res, static = _route()
    missed = {m.pad for m in res.fanout_misses}
    smd = {
        PadRef(row, j)
        for row, fp in enumerate(static.footprints)
        for j, p in enumerate(fp.pads)
        if p.net in ("GND", "+3V3") and p.kind.name == "SMD"
    }
    fan = [v for v in res.vias if v.uuid in res.fanout_ids]
    assert len(fan) == len(smd) - len(missed)
    assert all(v.net in ("GND", "+3V3") for v in fan)
    assert sum(n.fanout_vias for n in res.nets) == len(fan)


def test_fanout_items_are_in_the_result_and_ids_are_stable() -> None:
    a, _ = _route()
    b, _ = _route()
    assert [t.uuid for t in a.tracks] == [t.uuid for t in b.tracks]
    assert [v.uuid for v in a.vias] == [v.uuid for v in b.vias]
    assert a.fanout_ids <= {i.uuid for i in (*a.tracks, *a.vias)}


def test_trace_only_makes_no_plane_and_no_fanout() -> None:
    res, _ = _route(RouteOptions(iterations=2, budget=2_000_000, trace_only=True))
    assert res.fanout_ids == frozenset()
    assert all(n.fanout_vias == 0 for n in res.nets)


def test_two_layer_board_has_no_planes_and_no_fanout() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("C1", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")], at=(5, 5)),
            PartSpec("C2", [PadSpec("1", (0, 0), "+3V3"), PadSpec("2", (1, 0), "GND")], at=(10, 5)),
        ],
        outline=rect(0, 0, 20, 10),
    )
    static, pl, rt = spec.build()
    res = route_board(static, pl, rt, {}, {}, FACTS, WireRules(), RouteOptions(iterations=2, budget=500_000))
    assert res.planes == () and res.fanout_ids == frozenset() and res.fanout_pads == frozenset()
    assert all(n.fanout_vias == 0 for n in res.nets)


def test_exposed_pad_is_a_reported_miss_or_has_a_via() -> None:
    res, static = _route()
    ep = next(
        PadRef(row, j)
        for row, fp in enumerate(static.footprints)
        if fp.ref == "U2"
        for j, p in enumerate(fp.pads)
        if p.number == "33"
    )
    fp = static.footprints[ep.fp]
    name = f"{fp.ref}.{fp.pads[ep.pad].number}"
    # boxed in by its own part: never silent, so it is a miss or its join says fanout
    assert ep in {m.pad for m in res.fanout_misses} or (name, fp.key) in res.fanout_pads


def test_schema_accepts_the_new_optional_fields() -> None:
    import jsonschema

    body = SCHEMA["properties"]["body"]["properties"]
    assert {"planes"} <= set(body)
    assert "fanout_vias" in body["counts"]["properties"]
    assert "fanout_vias" in body["nets"]["items"]["properties"]
    assert "fanout" in body["joins"]["items"]["properties"]["source"]["pattern"]
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


def test_synthetic_sets_split_by_the_four_layer_suffix(tmp_path: Path) -> None:
    corpus = tmp_path / "corpus" / "synthetic"
    for name in ("t3-mcu-usb", "t3-4l"):
        folder = corpus / name
        folder.mkdir(parents=True)
        (folder / f"{name}.kicad_pcb").write_text("(kicad_pcb)", encoding="utf-8")
    placed = tmp_path / "res" / "synthetic4" / "t3-4l"
    placed.mkdir(parents=True)
    (placed / "plan.kicad_pcb").write_text("(kicad_pcb)", encoding="utf-8")
    two = synthetic(tmp_path / "corpus", None)
    four = synthetic4(tmp_path / "corpus", tmp_path / "res")
    assert [b.name for b in two] == ["t3-mcu-usb"] and two[0].set == "synthetic"
    assert [(b.name, b.set, b.board.parent.name) for b in four] == [("t3-4l", "synthetic4", "t3-4l")]
    assert four[0].board == placed / "plan.kicad_pcb"


def test_trace_only_keeps_the_fill_of_plane_zones() -> None:
    """On a refilled copy our own pours read as board zones; the repair pass must not strip their fill."""
    from routed_board_builder import zone

    from copperlint.copper import CopperModel
    from copperlint.solver.route import _live_rows, _without_plane_fill  # pyright: ignore[reportPrivateUsage]
    from copperlint.solver.route.plan import make_plan

    static, pl, rt = four_layer_board()
    ring = rect(0, 0, 40, 45)
    rt = type(rt)(rt.tracks, rt.arcs, rt.vias, (zone("In1.Cu", "GND", ring),))
    model = CopperModel(static, pl, rt)
    opts = RouteOptions(trace_only=True)
    plan = make_plan(static, pl, rt, {}, {}, FACTS, WireRules(), model, opts)
    assert _live_rows(plan) == ()
    assert _without_plane_fill(rt, frozenset()) is rt
