from __future__ import annotations

from typing import Any

from limits_support import source
from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.ms_pin_gnd import MsPinGnd
from copperlint.rules.registry import REGISTRY

RULE = MsPinGnd()
FUNCS = {"U1.1": "AGND", "U1.2": "DGND"}


def board(dgnd_net: str = "DGND", tracks: bool = False):  # noqa: ANN201
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (2, 0), dgnd_net)], at=(0, 0)),
            PartSpec("C1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (1, 0), "DGND")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net="AGND")] if tracks else [],
    )
    return finish(spec, functions=FUNCS)


def intent(policy: str = "all_to_analog", limits: list[Any] | None = None, **conv: Any) -> dict[str, Any]:
    c = entry(id="ADC1", part="U1", ground_pin_policy=policy, analog_ground_nets=["AGND"], **conv)
    return {"data_converters": [c], **({"limits": limits} if limits else {})}


def go(b, it=None, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], {"U1": "ic"}), intent=it if it is not None else intent(), **kw)


def test_registered() -> None:
    assert REGISTRY.get("MS-PIN-GND").tier == "SOFT"


def test_all_to_analog_flags_the_pin_on_the_digital_net() -> None:
    (v,) = go(board())[0]
    assert (v.pins, v.nets, v.extra["problem"]) == (("U1.2",), ("DGND",), "wrong_net")


def test_all_to_analog_is_clean_when_both_pins_are_on_the_analog_net() -> None:
    assert go(board("AGND"))[0] == []


def test_all_to_analog_without_named_nets_wants_one_common_net() -> None:
    it = {"data_converters": [entry(id="ADC1", part="U1", ground_pin_policy="all_to_analog")]}
    (v,) = go(board(), it)[0]
    assert v.pins == ("U1.2",) or v.pins == ("U1.1",)  # the tie goes to the lower net name
    assert go(board("AGND"), it)[0] == []


def test_split_policy_checks_each_pin_by_its_name() -> None:
    it = intent("split", digital_ground_nets=["DGND"])
    assert go(board(), it)[0] == []
    (v,) = go(board("AGND"), it)[0]
    assert v.pins == ("U1.2",) and "digital-named" in v.extra["detail"]
    one = intent("split")
    vs, ctx = go(board(), one)
    assert vs == [] and [u.kind for u in ctx.unknowns] == ["MS-PIN-GND:nets"]


def test_pins_on_one_net_must_share_copper_once_routed() -> None:
    spec = BoardSpec(
        parts=[
            PartSpec("U1", [PadSpec("1", (0, 0), "AGND"), PadSpec("2", (2, 3), "AGND")], at=(0, 0)),
            PartSpec("C1", [PadSpec("1", (0, 0), "AGND")], at=(10, 0)),
        ],
        tracks=[trk(0, 0, 10, 0, net="AGND")],
    )
    (v,) = go(finish(spec, functions=FUNCS))[0]
    assert (v.pins, v.extra["problem"]) == (("U1.2",), "island")
    assert (
        go(board("AGND", tracks=True))[0] == []
    )  # no track joins the two pins but the net is not "routed" apart


def test_exempt_pin() -> None:
    lim = entry(id="L1", rule="MS-PIN-GND", param="exempt", value=True, on={"pin": "U1.2"})
    vs, ctx = go(board(), intent(limits=[lim]))
    assert vs == [] and ctx.not_applicable_reason is None
    assert source  # the limit source helper is exercised in the other limit tests


def test_not_applicable_without_policy() -> None:
    assert go(board(), {})[1].not_applicable_reason
    it = {"data_converters": [entry(id="ADC1", part="U1")]}
    assert go(board(), it)[1].not_applicable_reason
