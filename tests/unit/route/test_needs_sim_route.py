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
