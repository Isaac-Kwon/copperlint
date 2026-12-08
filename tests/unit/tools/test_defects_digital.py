"""Registration of the digital-side defect generators."""

from __future__ import annotations

from copperlint.tools import defects as D
from copperlint.tools import defects_digital as G


def test_generators_are_registered_with_their_rules() -> None:
    for kind, rule in G.RULE_OF_KIND_DIGITAL.items():
        assert kind in D.GENERATORS and D.RULE_OF_KIND[kind] == rule
    assert set(G.GENERATORS_DIGITAL) == set(G.RULE_OF_KIND_DIGITAL)
    assert set(G.RULE_OF_KIND_DIGITAL.values()) == {"TIMING-DELAY", "DIFF-POLARITY", "STACK-REF"}
