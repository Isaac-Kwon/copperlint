import pytest

from copperlint.solver.variants.plan import (
    BOARD,
    Request,
    check_request,
    dedup,
    default_strategies,
    max_runs,
    plan_runs,
)


def test_defaults_per_scope() -> None:
    assert default_strategies(BOARD, has_plan=True) == ("floor_order", "seed", "rotations", "nearest_site")
    assert default_strategies(BOARD, has_plan=False) == ("seed",)
    assert default_strategies("c1", has_plan=True) == ("seed", "rotations", "region")
    assert default_strategies("c1", has_plan=True, layout_from=True) == (
        "seed",
        "rotations",
        "layout_from",
        "region",
    )


def test_plan_runs_cycles_and_caps_at_3n() -> None:
    runs = plan_runs(BOARD, True, Request(n=4))
    assert len(runs) == max_runs(4) == 12
    assert [r.kind for r in runs[:5]] == ["floor_order", "seed", "rotations", "nearest_site", "floor_order"]
    assert [r.index for r in runs] == list(range(12))
    assert len({(r.kind, r.seed) for r in runs}) == 12  # a repeated strategy gets a new seed


def test_plan_runs_deterministic_and_seed_sensitive() -> None:
    a = plan_runs("c1", False, Request(n=3, seed=5))
    assert a == plan_runs("c1", False, Request(n=3, seed=5))
    assert a != plan_runs("c1", False, Request(n=3, seed=6))


def test_explicit_strategies_win() -> None:
    runs = plan_runs(BOARD, True, Request(n=2, strategies=("region", "seed")))
    assert [r.kind for r in runs[:3]] == ["region", "seed", "region"]


@pytest.mark.parametrize(
    "bad",
    [
        Request(n=1),
        Request(n=9),
        Request(n=4, route_top_k=4),
        Request(n=4, strategies=("nope",)),
        Request(n=4, strategies=("seed", "seed")),
    ],
)
def test_bad_requests(bad: Request) -> None:
    with pytest.raises(ValueError):
        check_request(bad)


def test_dedup_keeps_first_n_distinct() -> None:
    ordered = [("a", "h1", 0), ("b", "h1", 1), ("c", "h2", 2), ("d", "h3", 3), ("e", "h4", 4), ("f", "h2", 5)]
    kept, dropped = dedup(ordered, 3)
    assert [k[0] for k in kept] == ["a", "c", "d"]
    assert dropped == [("b", "a"), ("f", "c")]
