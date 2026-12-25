"""The large-neighbourhood search of the routing kernel (Python reference): determinism, counters, stops,
best routes put back, warm start and forced nets."""

from __future__ import annotations

import pytest
from lns_helpers import key_at, lns_args, nets_at, run, v2_params, words

from copperlint.solver.route import lns as lns_module

# three nets that cross on one layer, then a free corner: the legal pass opens at least one of them
CROSSING = [(6, 11), (1, 31), (24, 29)]
HEADER = {"steps": 9, "accepts": 10, "lateral": 11, "refused": 12, "end": 13, "best": 14}


def _lns(w: list[int]) -> dict[str, int]:
    return {k: w[i] for k, i in HEADER.items()}


def test_same_seed_same_bytes_and_counters_add_up() -> None:
    args = lns_args(6, 6, 1, CROSSING)
    params = v2_params(args[-1], seed=7)
    first = run(args, params)
    assert first == run(args, params)
    w = words(first)
    s = _lns(w)
    assert s["steps"] >= 1
    assert s["steps"] == s["accepts"] + s["lateral"] + s["refused"]
    assert 1 <= s["end"] <= 4
    assert sum(w[6:9]) == w[2]


def test_the_search_never_ends_with_more_open_connections() -> None:
    args = lns_args(6, 6, 1, CROSSING)
    off = words(run(args, v2_params(args[-1], lns=0)))
    on = words(run(args, v2_params(args[-1], seed=3)))
    assert on[key_at(on)] <= off[key_at(off)]
    assert 0 <= _lns(on)["best"] <= _lns(on)["steps"]


def test_stall_and_step_cap_end_the_search() -> None:
    args = lns_args(6, 6, 1, CROSSING)
    stalled = _lns(words(run(args, v2_params(args[-1], stall=3))))
    assert stalled["end"] in (1, 3)
    if stalled["end"] == 1:
        assert stalled["steps"] >= 3
    capped = _lns(words(run(args, v2_params(args[-1], stall=1_000_000, max_steps=5))))
    assert capped["end"] in (3, 4)
    assert capped["steps"] <= 5


def test_nothing_open_ends_at_once() -> None:
    args = lns_args(8, 6, 2, [(0, 7), (40, 47)])
    s = _lns(words(run(args, v2_params(args[-1]))))
    assert (s["steps"], s["end"]) == (0, 3)


def test_a_bounded_budget_ends_with_units() -> None:
    args = lns_args(6, 6, 1, CROSSING, units=400)
    w = words(run(args, v2_params(args[-1], stall=1_000_000)))
    assert sum(w[6:9]) == w[2] <= 400
    assert _lns(w)["end"] in (2, 3, 4)


def test_warm_start_and_forced_nets() -> None:
    args = lns_args(6, 6, 1, CROSSING)
    params = v2_params(args[-1], seed=1)
    first = words(run(args, params))
    # the first round's routes, as a WARM section
    body: list[int] = []
    at = nets_at(first)  # the per-net part
    n = 36
    for net in range(first[4]):
        n_conn = first[at + 1]
        body += [net, n_conn]
        at += 2
        for _ in range(n_conn):
            pin, status, count = first[at : at + 3]
            body += [pin, status, count]
            cells = first[at + 3 : at + 3 + 2 * count]
            body += cells
            at += 3 + 2 * count + 2
    warm = [1, len(body), *body]
    second = words(run(args, params, [*warm, 2, 1, 0]))
    assert second[6] == second[7] == 0  # stages 1 and 2 skipped
    assert second[key_at(second)] <= first[key_at(first)]
    assert n == 36
    # malformed sections are declined
    assert run(args, params, [2, 1, 9]) is None
    assert run(args, params, [2, 1, 0, 1, 0]) is None  # tags must ascend
    assert run(args, params, [3, 0]) is None
    assert run(args, params, [*warm[:-1]]) is None


def test_forced_net_counts_as_open_until_rerouted(monkeypatch: pytest.MonkeyPatch) -> None:
    """A net the exact check refused arrives routed (warm) and forced: the key counts it open, the search
    reroutes it, and the cached per-net keys equal a full recompute after every step."""
    monkeypatch.setattr(lns_module, "DEBUG_KEY_CHECK", True)
    args = lns_args(8, 6, 2, [(0, 7), (40, 47)])
    params = v2_params(args[-1], seed=2)
    first = words(run(args, params))
    body: list[int] = []
    at = nets_at(first)  # the per-net part
    for net in range(first[4]):
        n_conn = first[at + 1]
        body += [net, n_conn]
        at += 2
        for _ in range(n_conn):
            count = first[at + 2]
            body += first[at : at + 3 + 2 * count]
            at += 5 + 2 * count
    second = words(run(args, params, [1, len(body), *body, 2, 1, 0]))
    assert second[9] >= 1  # the forced net is blamed although nothing is open
    assert second[key_at(second)] == 0


def test_the_blame_order_serves_the_most_protected_open_net_first() -> None:
    """Open nets in plan order; with yield factors the smaller factor first (an open net that never gives way
    before every net that may), equal factors in plan order."""
    order = [4, 0, 3, 1, 2]
    opened = {0, 1, 3, 4}.__contains__
    assert lns_module.blame_order(order, opened, None) == [4, 0, 3, 1]
    yields = [2000, 500, 1000, 2000, 500]
    assert lns_module.blame_order(order, opened, yields) == [4, 1, 0, 3]


def test_among_nets_with_equal_shared_cells_the_larger_factor_is_ripped_first() -> None:
    conflicts = [(3, 0, 7), (5, 1, 6), (3, 2, 5), (3, 3, 4)]
    assert lns_module.rip_order(conflicts, None) == [(5, 1, 6), (3, 0, 7), (3, 2, 5), (3, 3, 4)]
    yields = [0, 0, 0, 0, 500, 2000, 1000, 1000]
    assert lns_module.rip_order(conflicts, yields) == [(5, 1, 6), (3, 2, 5), (3, 0, 7), (3, 3, 4)]
