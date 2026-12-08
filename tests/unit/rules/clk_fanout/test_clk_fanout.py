from __future__ import annotations

from mixed_support import BoardSpec, PadSpec, PartSpec, entry, facts_of, finish, nm, run, trk

import copperlint.rules.builtin  # noqa: F401
from copperlint.rules.builtin.clk_fanout import ClkFanout
from copperlint.rules.registry import REGISTRY

RULE = ClkFanout()


def parts(x2: float = 10.0, x3: float = 20.0) -> list[PartSpec]:
    return [
        PartSpec("U1", [PadSpec("1", (0, 0), "CLK")], at=(0, 0)),
        PartSpec("U2", [PadSpec("1", (0, 0), "CLK")], at=(x2, 0)),
        PartSpec("U3", [PadSpec("1", (0, 0), "CLK")], at=(x3, 0)),
    ]


def star(x3: float = 20.0):  # noqa: ANN201
    """U2 straight, U3 over a detour 5 mm up and 5 mm down: path 5 + (x3) + 5."""
    tr = [
        trk(0, 0, 10, 0, w=0.2, net="CLK"),
        trk(0, 0, 0, 5, w=0.2, net="CLK"),
        trk(0, 5, x3, 5, w=0.2, net="CLK"),
        trk(x3, 5, x3, 0, w=0.2, net="CLK"),
    ]
    return finish(BoardSpec(parts=parts(10.0, x3), tracks=tr))


def chain():  # noqa: ANN201
    tr = [trk(0, 0, 10, 0, w=0.2, net="CLK"), trk(10, 0, 20, 0, w=0.2, net="CLK")]
    return finish(BoardSpec(parts=parts(), tracks=tr))


def intent(**kw: object) -> dict[str, object]:
    e = entry(id="C1", source="U1.1", loads=["U2.1", "U3.1"], **kw)
    return {"clocks": [e]}


def go(b, i, **kw):  # noqa: ANN001, ANN003, ANN201
    return run(RULE, b, facts=facts_of(b[0], {"U1": "ic", "U2": "ic", "U3": "ic"}), intent=i, **kw)


def checks(vs):  # noqa: ANN001, ANN201
    return {v.extra["check"]: v for v in vs}


def test_registered() -> None:
    assert REGISTRY.get("CLK-FANOUT").tier == "SOFT"


def test_star_is_quiet_without_matching() -> None:
    assert go(star(), intent())[0] == []


def test_daisy_is_found_and_can_be_declared() -> None:
    v = checks(go(chain(), intent())[0])["daisy"]
    assert v.extra["through"] == "U2.1" and v.extra["load"] == "U3.1"
    assert go(chain(), intent(topology="daisy"))[0] == []


def test_skew_is_measured_between_links() -> None:
    vs, _ = go(star(), intent(matched=True))
    v = checks(vs)["skew"]
    assert v.measured == nm(20)  # 5 + 20 + 5 = 30 against 10
    assert v.limit == nm(0.8)
    assert go(star(), intent(matched=True, max_skew_mm=20.0))[0] == []
    assert checks(go(star(), intent(matched=True, max_skew_mm=19.999999))[0])["skew"]


def test_not_matched_means_no_skew_check() -> None:
    assert "skew" not in checks(go(star(), intent())[0])


def test_series_termination_needs_a_rise_time() -> None:
    vs, ctx = go(star(60.0), intent())
    assert vs == [] and any("rise_time_missing" in u.kind for u in ctx.unknowns)
    vs, ctx = go(star(), intent(rise_time_ns=0.5))  # 25 mm allowed, the long link is 30 mm
    v = checks(vs)["series_termination"]
    assert v.extra["load"] == "U3.1" and v.measured == nm(30) and v.limit == nm(25)
    assert go(star(), intent(rise_time_ns=0.6))[0] == []  # 30 mm allowed, 30 mm is not over


def test_not_applicable_without_entry() -> None:
    assert go(star(), {})[1].not_applicable_reason


def test_translation_invariance() -> None:
    from perturb import translate

    b = star()
    base = [(v.measured, v.discriminator) for v in go(b, intent(matched=True))[0]]
    assert base
    assert [(v.measured, v.discriminator) for v in go(translate(b), intent(matched=True))[0]] == base
