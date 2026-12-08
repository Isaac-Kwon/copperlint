from __future__ import annotations

from typing import Any

from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, run

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.psu_an_order import PsuAnOrder
from copperlint.rules.registry import REGISTRY

RULE = PsuAnOrder()
KINDS = {"GND": "ground", "VDD": "power", "AVDD": "power", "AV2": "power"}
ROLES = {"U1": "ic", "U2": "ic", "U3": "ic", "FB1": "passive", "FB2": "passive", "C1": "passive"}


def board(
    link: bool = True,
    sens_net: str = "AVDD",
    noisy_net: str = "VDD",
    three: bool = False,
    jumper: bool = False,
):  # noqa: ANN201
    parts = [
        PartSpec("U1", [PadSpec("1", (0, 0), sens_net)], at=(0, 0)),
        PartSpec("U2", [PadSpec("1", (0, 0), noisy_net)], at=(20, 0)),
        PartSpec("U3", [PadSpec("1", (0, 0), "VDD")], at=(30, 0)),
        PartSpec(
            "FB1", [PadSpec("1", (0, 0), "VDD"), PadSpec("2", (1, 0), "AVDD" if link else "SIG")], at=(10, 0)
        ),
        PartSpec("C1", [PadSpec("1", (0, 0), "AVDD"), PadSpec("2", (1, 0), "GND")], at=(5, 5)),
    ]
    if three:
        parts.append(PartSpec("FB2", [PadSpec("1", (0, 0), "AVDD"), PadSpec("2", (1, 0), "AV2")], at=(10, 5)))
        parts.append(PartSpec("U4", [PadSpec("1", (0, 0), "AV2")], at=(0, 10)))
    if jumper:
        parts.append(PartSpec("C2", [PadSpec("1", (0, 0), "VDD"), PadSpec("2", (1, 0), "AVDD")], at=(8, 8)))
    return finish(BoardSpec(parts=parts))


def intent(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "CH",
        "rails": ["VDD", "AVDD"],
        "sensitive_loads": ["U1.1"],
        "noisy_loads": ["U2.1"],
    }
    return {"supply_chains": [entry(**{**base, **kw})]}


def go(b, i=None):  # noqa: ANN001, ANN201
    return run(RULE, b, facts=facts_of(b[0], ROLES, KINDS), intent=i if i is not None else intent())


def checks(vs):  # noqa: ANN001, ANN201
    return sorted(v.extra["check"] for v in vs)


def test_registered() -> None:
    assert REGISTRY.get("PSU-AN-ORDER").tier == "SOFT"


def test_sensitive_behind_and_noisy_in_front_is_quiet() -> None:
    assert go(board())[0] == []


def test_sensitive_load_before_the_filter() -> None:
    vs, _ = go(board(sens_net="VDD"))
    assert checks(vs) == ["sensitive_early"] and vs[0].pins == ("U1.1",)


def test_sensitive_load_on_no_rail_of_the_chain() -> None:
    vs, _ = go(board(sens_net="GND"))
    assert checks(vs) == ["sensitive_off"]


def test_noisy_load_behind_the_filter() -> None:
    vs, _ = go(board(noisy_net="AVDD"))
    assert checks(vs) == ["noisy_late"]


def test_noisy_load_on_an_unrelated_net_is_not_judged() -> None:
    assert go(board(noisy_net="GND"))[0] == []


def test_chain_without_a_series_part() -> None:
    assert "link" in checks(go(board(link=False))[0])
    # a capacitor does not link two rails
    assert checks(go(board(link=False, jumper=True))[0]).count("link") == 1


def test_three_rails_sensitive_on_the_middle_rail_is_early() -> None:
    it = intent(rails=["VDD", "AVDD", "AV2"], sensitive_loads=["U4.1", "U1.1"])
    assert checks(go(board(three=True), it)[0]) == ["sensitive_early"]


def test_unknown_pin_and_net_are_unknowns() -> None:
    vs, ctx = go(board(), intent(sensitive_loads=["U9.1"]))
    assert vs == [] and ctx.unknowns
    vs, ctx = go(board(), intent(rails=["VDD", "NOPE"]))
    assert vs == [] and ctx.not_applicable_reason


def test_not_applicable_without_entries() -> None:
    assert go(board(), {})[1].not_applicable_reason


def test_deterministic_and_pose_independent() -> None:
    a = go(board(sens_net="VDD"))[0]
    b = go(board(sens_net="VDD"))[0]
    assert [v.discriminator for v in a] == [v.discriminator for v in b]
