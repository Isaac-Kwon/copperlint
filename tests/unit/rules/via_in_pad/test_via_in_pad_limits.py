"""VIA-IN-PAD reads its policy per part and names where it came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from routed_support import run
from test_via_in_pad import FORBID, RULE, board, raw_via

PROV = {"by": "human"}
MM = 1_000_000


def limit(value: object, part: str = "C1", id_: str = "L1", param: str = "policy") -> dict[str, Any]:
    return {
        "id": id_, "rule": "VIA-IN-PAD", "param": param, "value": value,
        "on": {"part": part}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def go(*limits: dict[str, Any], fab: dict[str, Any] | None = None) -> Any:
    spec = board(raw_via(10 * MM, 10 * MM))
    return run(RULE, spec, fab=fab if fab is not None else FORBID, intent={"limits": list(limits)})[0]


def test_an_instance_policy_changes_the_verdict_and_is_reported() -> None:
    assert len(go()) == 1
    assert go(limit("allowed")) == []
    assert len(go(limit("allowed", part="C2"))) == 1
    (v,) = go(limit("forbidden"), fab={"via_in_pad": {"policy": "allowed"}})
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "policy")


def test_a_board_wide_policy_is_reported_with_its_layer() -> None:
    (v,) = go()
    src = source(v)
    assert src["param"] == "policy" and src["layer"] != "instance"


def test_two_instance_policies_on_one_part_resolve_deterministically() -> None:
    a = go(limit("allowed", id_="L1"), limit("forbidden", id_="L2"))
    b = go(limit("forbidden", id_="L2"), limit("allowed", id_="L1"))
    assert [source(v)["entry"] for v in a] == [source(v)["entry"] for v in b]
