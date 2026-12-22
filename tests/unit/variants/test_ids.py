from copperlint.solver.variants.ids import canonical, moves_hash, run_seed, set_id, variant_id

from .helpers import BASE, REQUEST, SCOPE, moves


def test_canonical_is_sorted_compact() -> None:
    assert canonical({"b": 1, "a": [1, {"d": 2, "c": 3}]}) == '{"a":[1,{"c":3,"d":2}],"b":1}'


def test_ids_shape_and_stability() -> None:
    s = {"kind": "seed", "params": {}}
    v = variant_id(BASE, SCOPE, s, 1)
    assert v.startswith("va-") and len(v) == 13
    assert v == variant_id(dict(reversed(list(BASE.items()))), SCOPE, s, 1)
    assert v != variant_id(BASE, SCOPE, s, 2)
    assert v != variant_id(BASE, {"cluster": "c1"}, s, 1)
    sid = set_id(BASE, SCOPE, REQUEST)
    assert sid.startswith("vs-") and len(sid) == 13
    assert sid != set_id(BASE, SCOPE, {**REQUEST, "n": 3})
    changed = {**BASE, "state_hash": "sha256:" + "0" * 64}
    assert sid != set_id(changed, SCOPE, REQUEST)


def test_moves_hash_ignores_order() -> None:
    a = moves()
    assert moves_hash(a) == moves_hash(list(reversed(a)))
    assert moves_hash(a) != moves_hash(moves(1))


def test_run_seed_fixed_values_and_range() -> None:
    assert run_seed(0, "board", "seed", 0) == run_seed(0, "board", "seed", 0)
    assert run_seed(0, "board", "seed", 0) != run_seed(0, "board", "seed", 1)
    assert run_seed(0, "board", "seed", 0) != run_seed(0, "c1", "seed", 0)
    assert all(0 <= run_seed(s, "board", "rotations", i) < 2**31 for s in range(3) for i in range(5))
    # frozen value: a change here changes every stored id
    assert run_seed(0, "board", "seed", 0) == 1347388336
