"""A rule set travels to a worker process: it pickles, and the copy scores and hashes as the original."""

from __future__ import annotations

import pickle
from types import MappingProxyType

from copperlint.pipeline import default_ruleset


def test_ruleset_round_trips_through_pickle() -> None:
    rs = default_ruleset()
    back = pickle.loads(pickle.dumps(rs))
    assert back.version == rs.version and back.profile == rs.profile
    assert [r.id for r in back.rules] == [r.id for r in rs.rules]
    assert back.catalog == rs.catalog
    assert dict(back.priority_weights) == dict(rs.priority_weights)
    assert back.state_version == rs.state_version
    assert isinstance(back.priority_weights, MappingProxyType)
    assert isinstance(back.unit_scale, MappingProxyType)


def test_param_overrides_survive_pickle() -> None:
    rs = default_ruleset()
    rule = next(r for r in rs.rules if r.params)
    name, spec = next(iter(rule.params.items()))
    with_over = rs.with_param_overrides({rule.id: {name: spec.default}})
    back = pickle.loads(pickle.dumps(with_over))
    assert back.state_version == with_over.state_version
    assert {k: dict(v) for k, v in back.param_overrides.items()} == {rule.id: {name: spec.default}}
