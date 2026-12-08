"""Guard, high-impedance and sense-pair defect kinds are registered and consistent."""

from __future__ import annotations

import pytest

from copperlint.tools import defects as D
from copperlint.tools import defects_afe as A

KINDS = {
    "guard_ring_break": "GUARD-RING",
    "guard_removed": "GUARD-RING",
    "guard_driver_off": "GUARD-NET",
    "hiz_intrusion": "HIZ-SPACE",
    "sense_skew": "SENSE-PAIR",
    "sense_vias": "SENSE-PAIR",
    "sense_apart": "SENSE-PAIR",
}


@pytest.mark.parametrize(("kind", "rule"), sorted(KINDS.items()))
def test_kind_is_registered_with_its_rule(kind: str, rule: str) -> None:
    assert kind in A.GENERATORS_AFE
    assert A.RULE_OF_KIND_AFE[kind] == rule


def test_hiz_clearance_is_worse_when_smaller() -> None:
    assert "HIZ-SPACE" in D.LOWER_IS_WORSE
    assert "GUARD-RING" not in D.LOWER_IS_WORSE
