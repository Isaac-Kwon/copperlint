import pytest

from copperlint.solver.variants.plan import (
    BOARD,
    Request,
    check_request,
    cut_index,
    dedup,
    default_strategies,
    max_runs,
    plan_runs,
)


def test_defaults_per_scope() -> None:
    assert default_strategies(BOARD, has_plan=True) == ("floor_order", "seed", "rotations", "nearest_site")
    assert default_strategies(BOARD, has_plan=False) == ("seed",)
    assert default_strategies("c1", has_plan=True) == ("seed", "rotations")  # region, layout_from: not built


def test_a_cluster_inside_another_gets_one_run() -> None:
    runs = plan_runs("c1", True, Request(n=4), nested=True)
    assert [(r.index, r.kind) for r in runs] == [(0, "seed")]
    assert runs[0] == plan_runs("c1", True, Request(n=4))[0]  # the first run of the same set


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
    runs = plan_runs(BOARD, True, Request(n=2, strategies=("rotations", "seed")))
    assert [r.kind for r in runs[:3]] == ["rotations", "seed", "rotations"]


@pytest.mark.parametrize(
    "bad",
    [
        Request(n=1),
        Request(n=9),
        Request(n=4, route_top_k=4),
        Request(n=4, strategies=("nope",)),
        Request(n=4, strategies=("seed", "seed")),
        Request(n=4, strategies=("region",)),  # not built yet
        Request(n=4, strategies=("seed", "layout_from")),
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


def test_cut_index_ends_the_set_at_the_nth_distinct_run() -> None:
    hashes = ["h1", None, "h1", "h2", "h3", "h4", "h2"]
    assert cut_index(hashes, 3) == 5  # h1, h2 and h3: runs 0..4 make the set
    assert cut_index(hashes, 4) == 6
    assert cut_index(hashes, 5) is None
    assert cut_index([None, None], 2) is None


def test_cut_index_does_not_depend_on_runs_past_the_end() -> None:
    # what a second batch adds past the n-th distinct run is not part of the set (1 vs 4 workers)
    one_at_a_time = ["h1", "h1", "h2"]
    four_at_a_time = [*one_at_a_time, "h3"]
    assert cut_index(one_at_a_time, 2) == cut_index(four_at_a_time, 2) == 3
