"""The netlist graph for the planner: nodes, fan-out weighted signal edges, rails, the dependency forest, the
master links, candidate clusters, the text view and determinism."""

from __future__ import annotations

import copy
import json
import random
import time
from pathlib import Path
from typing import Any

import pytest

from copperlint.core.model import Footprint
from copperlint.intent.assembly import graph as ng
from copperlint.intent.assembly.params import DEFAULT
from copperlint.intent.facts import extract_facts
from copperlint.io.kicad_file.reader import parse_board
from copperlint.solver.place.geom import outline_box

from .boards import build, cap, conn, entry, hole, ic, part, res, xtal

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))


def led(ref: str, anode: str, *, sheet: str = "A") -> Footprint:
    return part(
        ref, "LED_SMD:LED_0603_1608Metric", [("1", "GND", None, None), ("2", anode, None, None)], sheet=sheet
    )


def mcu_board() -> list[Footprint]:
    """U1 with a decap, a crystal, an I2C pull-up shared with J1, an LED with its resistor; U2 tied to U1 by
    two nets; U3 on another sheet tied by one."""
    return [
        ic("U1", ["+3V3"], ["XI", "XO", "SDA", "LED_DRV", "S1", "S2", "S3"]),
        cap("C1", "+3V3"),
        xtal("Y1", "XI", "XO"),
        cap("C3", "XI", value="18p"),
        cap("C4", "XO", value="18p"),
        res("R1", "SDA", "+3V3"),
        conn("J1", ["SDA", "+3V3", "GND", "X"]),
        res("R2", "LED_DRV", "LEDA", value="1k"),
        led("D1", "LEDA"),
        ic("U2", ["+3V3"], ["S1", "S2"]),
        cap("C2", "+3V3"),
        ic("U3", ["+3V3"], ["S3"], sheet="B"),
    ]


def _graph(parts: list[Footprint]) -> tuple[Any, ng.Graph]:
    static, facts, doc = build(parts)
    return static, ng.build_graph(static, facts, doc, DEFAULT)


def _k(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def _row(static: Any, ref: str) -> int:
    return next(i for i, fp in enumerate(static.footprints) if fp.ref == ref)


def test_signal_edges_weigh_one_over_k_minus_one_and_rails_are_no_edges() -> None:
    static, g = _graph(mcu_board())
    u1, u2, u3, j1, r1 = (_row(static, r) for r in ("U1", "U2", "U3", "J1", "R1"))
    assert g.edges[_k(u1, u2)] == 2 * ng.WEIGHT_UNIT  # S1 and S2, two parts each
    assert g.edges[_k(u1, u3)] == ng.WEIGHT_UNIT
    # SDA has three parts (U1, R1, J1): 1/2 per pair
    assert g.edges[_k(u1, j1)] == ng.WEIGHT_UNIT // 2
    assert g.edges[_k(u1, r1)] == ng.WEIGHT_UNIT // 2
    assert not any(n in ("+3V3", "GND") for nets in g.edge_nets.values() for n in nets)
    rails = {r.net: r for r in g.rails}
    assert rails["+3V3"].kind == "power" and rails["GND"].kind == "ground"
    assert g.nodes[u1].rails == ("+3V3", "GND")


def test_wide_signal_nets_make_no_pairs() -> None:
    parts = [ic(f"U{i}", ["+3V3"], ["STROBE"]) for i in range(1, ng.FANOUT_MAX + 2)]
    static, g = _graph(parts)
    assert g.wide_nets == (("STROBE", ng.FANOUT_MAX + 1),) and not g.edges


def test_dependency_forest_hangs_support_parts_under_their_master() -> None:
    static, g = _graph(mcu_board())
    by_ref = {static.footprints[s].ref: d for s, d in g.deps.items()}
    master = {ref: static.footprints[d.master].ref for ref, d in by_ref.items()}
    assert master["C1"] in ("U1", "U2") and by_ref["C1"].why.startswith("PROX-DECAP")
    assert master["Y1"] == "U1" and master["C3"] == "U1" and master["C4"] == "U1"
    assert by_ref["Y1"].conf == "high"
    assert master["R1"] == "U1" and by_ref["R1"].why == "pull-up SDA"
    assert by_ref["R1"].conf == "low" and [static.footprints[a].ref for a in by_ref["R1"].alts] == ["J1"]
    assert master["D1"] == "U1" and by_ref["D1"].why == "LED"
    assert master["R2"] == "U1" and by_ref["R2"].why == "LED D1 resistor"
    masters = {static.footprints[m].ref for m in g.masters}
    assert {"U1", "U2", "U3", "J1"} <= masters and not masters & set(by_ref)
    assert all(g.tree[s] == d.master for s, d in g.deps.items())


def test_master_links_sum_the_edges_of_their_trees() -> None:
    static, g = _graph(mcu_board())
    u1, j1 = _row(static, "U1"), _row(static, "J1")
    # U1-J1 (SDA) and R1 (under U1)-J1 (SDA): 1/2 + 1/2
    assert g.links[_k(u1, j1)] == ng.WEIGHT_UNIT


def test_parts_on_rails_only_are_loose() -> None:
    parts = [ic("U1", ["+5V"]), part("C9", "Capacitor_THT:CP_Radial_D8.0mm", [("1", "+5V", None, None),
             ("2", "GND", None, None)], value="470u")]  # fmt: skip
    static, g = _graph(parts)
    loose = {static.footprints[r].ref: why for r, why in g.loose.items()}
    assert loose == {"C9": "on rails only"}


def test_text_view_lists_sheets_masters_and_dependents() -> None:
    static, g = _graph(mcu_board())
    lines = ng.text_lines(g, static)
    assert lines[0].startswith("# ")
    u1 = next(i for i, x in enumerate(lines) if x.startswith("U1 "))
    assert "U2 2.0" in lines[u1]
    deps = []
    for x in lines[u1 + 1 :]:
        if not x.startswith("  "):
            break
        deps.append(x.split()[0])
    assert {"Y1", "C3", "C4", "R1", "D1", "R2"} <= set(deps)
    assert any("R1 10k 0402 pull-up SDA ~low alt J1" in x for x in lines)
    only = ng.text_lines(g, static, refs=["U3"])
    assert any(x.startswith("U3 ") for x in only) and not any(x.startswith("U1 ") for x in only)


def test_clusters_stay_on_their_sheet_unless_the_link_is_strong() -> None:
    static, g = _graph(mcu_board())
    cl = ng.candidate_clusters(g, static, DEFAULT)
    groups = [{static.footprints[m].ref for m in c.masters} for c in cl]
    assert any({"U1", "U2"} <= x for x in groups)
    assert not any("U3" in x for x in groups)  # one net to another sheet is not enough
    rows = ng.cluster_rows(g, static, cl)
    assert rows[0]["id"] == "k1" and rows[0]["seed"] and "one sheet" in rows[0]["reason"]


def test_summary_names_the_scheme_and_counts() -> None:
    static, g = _graph(mcu_board())
    s = ng.summary(g, static)
    assert s["schema"] == ng.SCHEMA and "1/(k-1)" in s["weighting"]
    counted = s["masters"] + s["dependents"] + s["loose"] + s["mechanical"]
    assert s["parts"] == len(static.footprints) == counted
    assert [(r["sheet"], r["parts"]) for r in s["sheets"]] == [("sA", 11), ("sB", 1)]


def _views(static: Any, facts: Any, box: Any) -> str:
    g = ng.build_graph(static, facts, {}, DEFAULT)
    cl = ng.candidate_clusters(g, static, DEFAULT, box)
    return json.dumps(
        {
            "summary": ng.summary(g, static),
            "forest": ng.forest_rows(g, static),
            "text": ng.text_lines(g, static),
            "edges": ng.edge_rows(g, static),
            "clusters": ng.cluster_rows(g, static, cl),
        },
        sort_keys=True,
    )


def _shuffled(facts: dict[str, Any], seed: int) -> dict[str, Any]:
    out = copy.deepcopy(facts)
    rng = random.Random(seed)
    for v in out.values():
        if isinstance(v, list):
            rng.shuffle(v)
    return out


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.parent.name)
def test_fixture_graph_is_deterministic_and_covers_every_part(path: Path) -> None:
    r = parse_board(path.read_text(encoding="utf-8"))
    facts = extract_facts(r.static, r.routing, {}, {})
    box = outline_box(r.placement.outline)
    texts = [_views(r.static, f, box) for f in (facts, facts, _shuffled(facts, 1), _shuffled(facts, 2))]
    assert len(set(texts)) == 1
    g = ng.build_graph(r.static, facts, {}, DEFAULT)
    covered = set(g.masters) | set(g.deps) | set(g.loose) | set(g.mechanical)
    assert covered == set(range(len(r.static.footprints)))
    assert set(g.masters).isdisjoint(g.deps) and set(g.loose).isdisjoint(g.deps)


def test_categories_are_disjoint_even_with_a_tie_to_a_hole() -> None:
    parts = [*mcu_board(), hole("MH1"), hole("MH2")]
    intent = {
        "proximity_rules": [
            entry("p1", rule="PROX-CRIT", component="C3", target={"ref": "MH1"}),
            entry("p2", rule="PROX-CRIT", component="MH2", target={"ref": "U1"}),
        ]
    }
    static, facts, doc = build(parts, intent)
    g = ng.build_graph(static, facts, doc, DEFAULT)
    mech = set(g.mechanical)
    assert {static.footprints[r].ref for r in mech} == {"MH1", "MH2"}
    deps, masters, loose = set(g.deps), set(g.masters), set(g.loose)
    sets = [mech, deps, masters, loose]
    assert sum(len(s) for s in sets) == len(static.footprints) == len(mech | deps | masters | loose)
    assert not any(g.deps[s].master in mech for s in g.deps)
    s = ng.summary(g, static)
    assert s["masters"] + s["dependents"] + s["loose"] + s["mechanical"] == s["parts"]


def test_clustering_a_dense_board_is_fast() -> None:
    rnd = random.Random(7)
    n = 640
    nets = [f"N{i}" for i in range(n * 8)]
    parts: list[Footprint] = []
    for i in range(n):
        own = [nets[(i * 8 + j) % len(nets)] for j in range(8)]
        far = [nets[rnd.randrange(len(nets))] for _ in range(8)]
        parts.append(ic(f"U{i + 1}", ["+3V3"], own + far, sheet=f"S{i % 8}"))
    static, facts, doc = build(parts)
    g = ng.build_graph(static, facts, doc, DEFAULT)
    t0 = time.perf_counter()
    cl = ng.candidate_clusters(g, static, DEFAULT, (0, 0, 300_000_000, 200_000_000))
    assert time.perf_counter() - t0 < 5.0
    seen = [m for c in cl for m in c.masters]
    assert len(seen) == len(set(seen))


def test_control_nets_weigh_a_quarter_and_say_why() -> None:
    sel = part(
        "U5",
        "Package_SO:TSSOP-16",
        [("1", "+3V3", "power_in", "VDD"), ("2", "GND", "power_in", "VSS"), ("3", "SW_A", None, "SEL1_3")],
        value="TMUX",
    )
    parts = [ic("U4", ["+3V3"], ["/CH1/~{CS}_DAC", "AIN"]), ic("U6", ["+3V3"], ["/CH1/~{CS}_DAC", "AIN"])]
    parts += [sel, ic("U7", ["+3V3"], ["SW_A"])]
    static, g = _graph(parts)
    assert g.control == {"/CH1/~{CS}_DAC": "name CS", "SW_A": "pin U5.SEL"}
    assert g.edges[_k(_row(static, "U4"), _row(static, "U6"))] == 1000 + 250
    assert g.edges[_k(_row(static, "U5"), _row(static, "U7"))] == 250
    nets = ng.edge_rows(g, static, ["U4"])[0]["nets"]
    assert set(nets) == {"AIN", "~{CS}_DAC*"}
    assert ng.summary(g, static)["control"]["nets"] == 2


def test_identity_shows_value_size_and_tag() -> None:
    tagged = part(
        "D7",
        "Package_TO_SOT_SMD:SOT-23",
        [("1", "A", None, None), ("2", "B", None, None)],
        value="~",
        fields={"RptRef": "D_ADCF.2", "MPN": "BAV199"},
    )
    static, facts, doc = build([tagged, cap("C9", "A", "B")])
    g = ng.build_graph(static, facts, doc, DEFAULT)
    d7, c9 = g.nodes[_row(static, "D7")], g.nodes[_row(static, "C9")]
    assert d7.ident() == "BAV199 SOT-23 [D_ADCF.2]"
    assert c9.ident() == "100n 0402"


def _mcu(ref: str, pins: list[tuple[str, str]]) -> Footprint:
    """An MCU: crystal and debug pins, then ``(net, pin function)`` pairs."""
    pads: list[tuple[str, str | None, str | None, str | None]] = [
        ("1", "+3V3", "power_in", "IOVDD"),
        ("2", "GND", "power_in", "GND"),
        ("3", "XI", "input", "XIN"),
        ("4", "SWC", "input", "SWCLK"),
    ]
    pads += [(str(5 + i), n, "bidirectional", f) for i, (n, f) in enumerate(pins)]
    return part(ref, "Package_DFN_QFN:QFN-56", pads, value="MCU")


def _expander(ref: str, pins: list[tuple[str, str]]) -> Footprint:
    pads: list[tuple[str, str | None, str | None, str | None]] = [
        ("1", "+3V3", "power_in", "VDD"),
        ("2", "GND", "power_in", "VSS"),
        ("3", "SCLK", None, "SCK"),
    ]
    ports = [(f"P{i}", f"GPA{i}") for i in range(8)]
    for i, (n, f) in enumerate(pins):
        ports[i] = (n, f)
    pads += [(str(4 + i), n, "bidirectional", f) for i, (n, f) in enumerate(ports)]
    return part(ref, "Package_SO:SOIC-28W", pads, value="MCP23S17")


def test_port_pins_are_control_only_on_an_expander_and_data_wins() -> None:
    sensor = part("U9", "Package_SO:SOIC-8", [("1", "N_SDA", None, "SDA"), ("2", "N_EVT", None, "EVT")])
    mux = part("U8", "Package_SO:TSSOP-16", [("1", "N_X", None, "A0"), ("2", "N_SW", None, "S1")])
    parts = [
        _mcu("U1", [("N_SDA", "GPIO4"), ("N_EVT", "GPIO5"), ("N_ALT", "SCL/GPIO6_7"), ("/GPIO_CS", "GPIO8")]),
        _expander("U2", [("N_X", "GPA0"), ("N_SW", "GPA1")]),
        sensor,
        mux,
        ic("U7", ["+3V3"], ["N_ALT", "/GPIO_CS", "SCLK"]),
    ]
    static, g = _graph(parts)
    assert "N_SDA" not in g.control  # a data pin on the net wins over the MCU's port pin
    assert "N_EVT" not in g.control  # an MCU port pin is no control word
    assert "N_ALT" not in g.control  # every / alternative is read: SCL
    assert g.control["/GPIO_CS"] == "name CS"
    assert g.control["N_X"] == "pin U2.GPA"  # an expander's port pin
    assert "SCLK" not in g.control
    assert ng._expanders(static, ng._roles(static, {})) == frozenset({"U2"})  # pyright: ignore[reportPrivateUsage]
