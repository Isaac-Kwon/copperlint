"""TOMBSTONE reads its contact ratio limit per part and names where it came from."""

from __future__ import annotations

from typing import Any

from limits_support import source
from routed_support import run
from test_tombstone import RULE, check, facts_for, two_traces

PROV = {"by": "human"}


def limit(value: float, part: str = "C1", id_: str = "L1") -> dict[str, Any]:
    return {
        "id": id_, "rule": "TOMBSTONE", "param": "max_ratio", "value": value,
        "on": {"part": part}, "provenance": PROV, "status": "approved",
    }  # fmt: skip


def go(*limits: dict[str, Any], w2: float = 0.3) -> Any:
    triple = two_traces(0.2, w2).build()
    return run(
        RULE, triple, facts=facts_for(triple[0]), params={"max_ratio": 2.0}, intent={"limits": list(limits)}
    )[0]


def test_an_instance_limit_changes_the_verdict_and_is_reported() -> None:
    assert check(two_traces(0.2, 0.3)) == []  # ratio 1.5 against the 2.0 board value
    (v,) = go(limit(1.2))
    src = source(v)
    assert (src["layer"], src["entry"], src["param"]) == ("instance", "limits/L1", "max_ratio")
    assert v.limit == 1_200_000
    assert go(limit(1.2, part="C2")) == []


def test_the_strictest_instance_limit_wins() -> None:
    (v,) = go(limit(1.4, id_="L1"), limit(1.2, id_="L2"))
    assert source(v)["entry"] == "limits/L2"
    (v,) = go(limit(1.2, id_="L1"), limit(1.4, id_="L2"))
    assert source(v)["entry"] == "limits/L1"
