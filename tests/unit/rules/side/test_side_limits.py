"""SIDE: a part can be declared exempt per instance; the finding names the share limit it was judged by."""

from __future__ import annotations

from typing import Any

from limits_support import source
from soft_board_builder import build, run
from test_side import RULE, three

PROV = {"by": "human"}


def exempt(
    on: dict[str, Any], value: bool = True, id_: str = "L1", status: str = "approved"
) -> dict[str, Any]:
    return {
        "id": id_, "rule": "SIDE", "param": "exempt", "value": value, "on": on,
        "provenance": PROV, "status": status,
    }  # fmt: skip


def test_an_exempt_part_is_not_reported_and_another_still_is() -> None:
    static, pl, _ = build(three())
    assert len(run(RULE, static, pl)[0]) == 1
    assert run(RULE, static, pl, intent={"limits": [exempt({"part": "R3"})]})[0] == []
    assert len(run(RULE, static, pl, intent={"limits": [exempt({"part": "R1"})]})[0]) == 1


def test_a_proposed_or_false_exemption_changes_nothing() -> None:
    static, pl, _ = build(three())
    for entry in (exempt({"part": "R3"}, status="proposed"), exempt({"part": "R3"}, value=False)):
        assert len(run(RULE, static, pl, intent={"limits": [entry]})[0]) == 1


def test_the_report_names_the_share_limit() -> None:
    static, pl, _ = build(three())
    (v,), _ = run(RULE, static, pl)
    src = source(v)
    assert src["param"] == "double_sided_share" and src["layer"] in ("default", "ruleset")
    (v2,), _ = run(RULE, static, pl, params={"double_sided_share": 0.9})
    assert source(v2)["layer"] == "ruleset"
