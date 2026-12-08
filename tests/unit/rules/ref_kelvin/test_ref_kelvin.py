from __future__ import annotations

from typing import Any

import pytest
from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ref_kelvin import RefKelvin
from copperlint.rules.registry import REGISTRY

RULE = RefKelvin()
ROLES = {"UR": "ic", "U1": "ic", "U3": "ic", "C1": "passive"}


def board(direct: bool = False):  # noqa: ANN201
    """Reference ground UR.2 at the origin, converter ground U1.2 at x = 20, load U3.1 tees in at x = 10."""
    load = trk(10, 5, 20, 0, w=0.3, net="GND") if direct else trk(10, 5, 10, 0, w=0.3, net="GND")
    spec = BoardSpec(
        parts=[
            PartSpec("UR", [PadSpec("1", (0, 3), "VREF"), PadSpec("2", (0, 0), "GND")], at=(0, 0)),
            PartSpec("U1", [PadSpec("1", (0, 3), "VREF"), PadSpec("2", (0, 0), "GND")], at=(20, 0)),
            PartSpec("U3", [PadSpec("1", (0, 0), "GND")], at=(10, 5)),
            PartSpec("C1", [PadSpec("1", (0, 0), "VREF"), PadSpec("2", (0, 1), "GND")], at=(5, 10)),
        ],
        tracks=[trk(0, 0, 20, 0, w=0.4, net="GND"), load],
    )
    return finish(spec)


def intent(**more: Any) -> dict[str, Any]:
    ref = entry(
        id="R1", part="UR", output_pin="UR.1", ground_pin="UR.2", load_pins=["U1.1"], return_pin="U1.2"
    )
    return {"references": [ref], **more}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES), intent=it if it is not None else intent(), **kw)


def test_registered() -> None:
    assert REGISTRY.get("REF-KELVIN").tier == "SOFT"


def test_a_load_tee_on_the_reference_ground_shares_the_stretch_to_the_converter() -> None:
    (v,) = go(board())[0]
    assert (v.measured, v.limit, v.refs) == (nm(10), nm(0.2), ("UR", "U3"))
    assert v.extra["return"] == "U1.2"


def test_a_load_with_its_own_path_is_quiet() -> None:
    assert go(board(direct=True))[0] == []


@pytest.mark.parametrize(("limit", "fires"), [(10.0, False), (9.999999, True)])
def test_limit_on_the_load_part(limit: float, fires: bool) -> None:
    lim = entry(id="L1", rule="REF-KELVIN", param="max_shared_mm", value=limit, on={"part": "U3"})
    vs, _ = go(board(), intent(limits=[lim]))
    assert bool(vs) is fires
    if fires:
        assert source(vs[0])["layer"] == "instance"


def test_not_applicable_without_ground_and_return_pins() -> None:
    ref = entry(id="R1", part="UR", output_pin="UR.1", load_pins=["U1.1"])
    assert go(board(), {"references": [ref]})[1].not_applicable_reason
    assert go(board(), {})[1].not_applicable_reason
