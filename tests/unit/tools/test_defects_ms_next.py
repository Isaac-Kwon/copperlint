"""Registration of the converter-interface defect generators."""

from __future__ import annotations

from copperlint.tools import defects as D
from copperlint.tools import defects_ms_next as M


def test_generators_are_registered_with_their_rules() -> None:
    for kind, rule in M.RULE_OF_KIND_MS_NEXT.items():
        assert kind in D.GENERATORS and D.RULE_OF_KIND[kind] == rule
    assert set(M.GENERATORS_MS_NEXT) == set(M.RULE_OF_KIND_MS_NEXT)
    assert set(M.RULE_OF_KIND_MS_NEXT.values()) == {
        "ACNET-CHECK",
        "MS-OUT-DAMP",
        "MS-INPUT-CHAIN",
        "MS-IC-ORIENT",
    }
