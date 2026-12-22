"""route@0 lists the coupled runs the lint passes (``needs_sim``, always written, ``counts.needs_sim``), the
summary prints the first ten, and the schema accepts the list and refuses an unknown field."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from wire_support import strip_copper

from copperlint.routing import (
    route_file,
    sim_line,
    summary_text,
)
from copperlint.solver.route import RouteOptions

ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "fixtures" / "boards" / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb"
SCHEMA = json.loads((ROOT / "schemas" / "route.schema.json").read_text(encoding="utf-8"))
OPTIONS = RouteOptions(iterations=2, budget=300_000)

ITEM: dict[str, Any] = {
    "id": "MS-DIG-AWAY:sim:0123456789ab",
    "rule": "MS-DIG-AWAY",
    "victim": "AIN",
    "aggressor": "CLK",
    "layers": ["F.Cu"],
    "coupled_nm": 4_200_000,
    "allow_nm": 5_000_000,
    "gap_nm": 180_000,
    "widths_nm": [200_000, 200_000],
    "at_nm": [1_000_000, 2_000_000],
    "reasons": ["near_allowance"],
}


def _doc(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "body": {
            "counts": {
                "routed": 1,
                "connections": 1,
                "nets": 1,
                "tracks": 1,
                "vias": 0,
                "zones": 0,
                "joins": {"thermal": 0, "solid": 0, "trace": 0},
            },
            "nets": [],
            "tombstone": {"guarded": []},
            "notes": [],
            "needs_sim": items,
        }
    }


def test_the_summary_prints_the_item_and_caps_at_ten() -> None:
    assert sim_line(ITEM) == (
        "AIN / CLK on F.Cu: 4.200 mm coupled, gap 0.180 mm, allowance 5.000 mm (MS-DIG-AWAY, near allowance)"
    )
    text = summary_text(_doc([ITEM] * 12))
    assert "NEEDS SIMULATION: 12 coupled run(s) the lint passes:" in text
    assert text.count("AIN / CLK on F.Cu") == 10 and "... and 2 more (body.needs_sim)" in text
    assert "NEEDS SIMULATION" not in summary_text(_doc([]))


def test_the_schema_accepts_the_list_and_refuses_an_unknown_field() -> None:
    item_schema = SCHEMA["properties"]["body"]["properties"]["needs_sim"]["items"]
    check = Draft202012Validator(item_schema)
    assert list(check.iter_errors(ITEM)) == []
    assert list(check.iter_errors({**ITEM, "extra": 1})) != []


def test_a_routed_copy_always_writes_the_list(tmp_path: Path) -> None:
    src = tmp_path / "in" / "board.kicad_pcb"
    src.parent.mkdir()
    src.write_bytes(strip_copper(BOARD.read_bytes().decode("utf-8")).encode("utf-8"))
    out = route_file(src, tmp_path / "out.kicad_pcb", options=OPTIONS, refill=False)
    body = out.result["body"]
    assert body["needs_sim"] == [] and body["counts"]["needs_sim"] == 0
    assert list(Draft202012Validator(SCHEMA).iter_errors(copy.deepcopy(out.result))) == []


def test_a_routed_copy_lists_the_lint_rows_in_nm() -> None:
    from dataclasses import replace

    from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, trk

    from copperlint.core.units import mm_to_nm
    from copperlint.pipeline import default_ruleset
    from copperlint.routing import _needs_sim  # pyright: ignore[reportPrivateUsage]
    from copperlint.rules.engine import lint_body

    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AIN"), PadSpec("2", (1, 0), "SCLK")], at=(0, 0)),
            PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(40, 0)),
        ],
        tracks=[trk(0, 0, 20, 0, w=0.2, net="AIN"), trk(0, 0.5, 20, 0.5, w=0.2, net="CLK")],
    )
    b = finish(spec)
    facts = facts_of(b[0], {"U1": "ic", "U2": "ic"})
    lim = entry(id="L9", rule="MS-DIG-AWAY", param="max_coupled_mm", value=25.0, on={"net": "AIN"})
    intent = {
        "data_converters": [entry(id="ADC1", part="U1", analog_pins=["U1.1"], digital_pins=["U1.2"])],
        "net_classes": [entry(id="N1", nets=["CLK"], kind="clock")],
        "limits": [lim],
    }
    rows = _needs_sim(b[0], b[1], b[2], intent, {}, facts)
    full = default_ruleset()
    only = replace(full, rules=tuple(r for r in full.rules if r.id == "MS-DIG-AWAY"))
    lint_rows = lint_body(b[0], b[1], b[2], intent, {}, only, facts=facts)["needs_sim"]
    assert len(rows) == len(lint_rows) == 1
    r, m = rows[0], lint_rows[0]
    assert r["id"] == m["id"] and r["reasons"] == m["reasons"]
    assert r["coupled_nm"] == mm_to_nm(m["coupled_mm"]) == 20_000_000
    assert r["gap_nm"] == 300_000 and r["allow_nm"] == 25_000_000
    assert r["widths_nm"] == [200_000, 200_000] and r["at_nm"] == [mm_to_nm(c) for c in m["at_mm"]]
    assert (
        list(
            Draft202012Validator(
                SCHEMA["properties"]["body"]["properties"]["needs_sim"]["items"]
            ).iter_errors(r)
        )
        == []
    )
