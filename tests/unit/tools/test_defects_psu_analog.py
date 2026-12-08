"""Registration of the analog-supply defect generators."""

from __future__ import annotations

from copperlint.tools import defects as D
from copperlint.tools import defects_psu_analog as P


def test_generators_are_registered_with_their_rules() -> None:
    for kind, rule in P.RULE_OF_KIND_PSU_ANALOG.items():
        assert kind in D.GENERATORS and D.RULE_OF_KIND[kind] == rule
    assert set(P.GENERATORS_PSU_ANALOG) == set(P.RULE_OF_KIND_PSU_ANALOG)
    assert set(P.RULE_OF_KIND_PSU_ANALOG.values()) == {"PSU-AN-LDO", "PDN-CAPSET"}
