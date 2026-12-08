"""Interface defect kinds (impedance width, AC-coupling capacitors, ESD parts) are registered."""

from __future__ import annotations

import pytest

from copperlint.tools import defects as D
from copperlint.tools import defects_interfaces as I  # noqa: N812

KINDS = {
    "imp_width": "IMPEDANCE",
    "accap_far": "ACCAP-POS",
    "accap_asym": "ACCAP-SYM",
    "accap_rotate": "ACCAP-SYM",
    "esd_unprotected": "ESD-FIRST",
    "esd_return_far": "ESD-RETURN",
    "esd_cap_over": "ESD-CAP",
}


@pytest.mark.parametrize(("kind", "rule"), sorted(KINDS.items()))
def test_kind_is_registered_with_its_rule(kind: str, rule: str) -> None:
    assert kind in I.GENERATORS_INTERFACES
    assert I.RULE_OF_KIND_INTERFACES[kind] == rule
    assert D.RULE_OF_KIND[kind] == rule
    assert kind in D.GENERATORS
