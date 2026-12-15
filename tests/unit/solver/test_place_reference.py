"""The placer prices reference capacitor distances (REF-TOPO) on a board without copper."""

from __future__ import annotations

from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish
from placer_helpers import full_lint, run

ROLES = {"UR": "ic", "U1": "ic", "C1": "passive", "C2": "passive"}


def test_the_reference_capacitor_is_brought_to_the_converter_pin() -> None:
    def part(ref: str, at: tuple[float, float]) -> PartSpec:
        return PartSpec(ref, [PadSpec("1", (0, 0), "VREF"), PadSpec("2", (0, 2), "GND")], at=at)

    spec = BoardSpec(
        parts=[part("UR", (5, 10)), part("C1", (7, 10)), part("U1", (30, 10)), part("C2", (40, 10))]
    )
    static, pl, rt = finish(spec, courtyards={"UR": 0.6, "C1": 0.4, "U1": 0.6, "C2": 0.4})
    ref = entry(id="R1", part="UR", output_pin="UR.1", ground_pin="UR.2", load_pins=["U1.1"])
    intent = {"references": [ref]}
    facts = facts_of(static, ROLES)

    def found(placement):  # noqa: ANN001, ANN202
        return [
            v
            for v in full_lint(static, placement, rt, facts, intent)["violations"]
            if v["rule"] == "REF-TOPO"
        ]

    assert found(pl)
    result = run(static, pl, rt, facts, intent)
    assert "REF-TOPO" not in result.frozen_cost_rules
    assert found(result.placement) == []
