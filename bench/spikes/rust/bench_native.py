"""Speed of the native kernels against the Python ones. Run after building the module:

    uv run python bench/spikes/rust/bench_native.py [--quick]

Reports median and p95 per call (microseconds) and the speed-up of the median. Results are checked for
equality while they are measured. Nothing is written to disk.
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "native" / "shim"))
sys.path.insert(0, str(ROOT / "tests"))

import copperlint_accel as acc  # noqa: E402
import copperlint_native as nat  # noqa: E402
import hard_boards as hb  # noqa: E402
from copperlint.core import geometry as g  # noqa: E402
from copperlint.core.model import Polygon, Routing  # noqa: E402
from copperlint.rules.base import RuleContext  # noqa: E402
from copperlint.rules.builtin import _courtyard as cy  # noqa: E402
from copperlint.rules.builtin import _prox as prox  # noqa: E402
from copperlint.rules.builtin import hard_overlap as ho  # noqa: E402

MM = 1_000_000


def stats(samples_ns: list[int]) -> tuple[float, float]:
    s = sorted(samples_ns)
    return statistics.median(s) / 1e3, s[min(len(s) - 1, math.ceil(0.95 * len(s)) - 1)] / 1e3


def timeit(fn: Callable[[], object], reps: int, warm: int = 3) -> tuple[float, float]:
    for _ in range(warm):
        fn()
    out: list[int] = []
    for _ in range(reps):
        t = time.perf_counter_ns()
        fn()
        out.append(time.perf_counter_ns() - t)
    return stats(out)


def row(name: str, py: tuple[float, float], nv: tuple[float, float], unit: str = "us") -> None:
    print(
        f"| {name} | {py[0]:,.1f} / {py[1]:,.1f} | {nv[0]:,.1f} / {nv[1]:,.1f} | {py[0] / nv[0]:,.1f}x |"
        f" ({unit}, median / p95)"
    )


# --------------------------------------------------------------------------- synthetic courtyards


def polys_for(n: int, seed: int) -> list[Polygon]:
    """Courtyards of n parts on a board sized for about 55 % courtyard coverage; 30 % turned by an
    arbitrary angle (convex, not axis aligned), 8 % hexagons."""
    rng = random.Random(seed)
    sizes = [(rng.randint(8, 70) * 100_000, rng.randint(8, 70) * 100_000) for _ in range(n)]
    area = sum(w * h for w, h in sizes) / 0.55
    side = int(math.sqrt(area))
    out: list[Polygon] = []
    for w, h in sizes:
        x, y = rng.randint(0, side), rng.randint(0, side)
        hw, hh = w // 2, h // 2
        k = rng.random()
        if k < 0.08:
            base = np.array(
                [[-hw, 0], [-hw // 2, -hh], [hw // 2, -hh], [hw, 0], [hw // 2, hh], [-hw // 2, hh]]
            )
        else:
            base = np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]])
        rot = (
            rng.choice([30_000, 45_000, 17_000, 62_500])
            if 0.08 <= k < 0.38
            else rng.choice([0, 90_000, 180_000])
        )
        pts = g.to_board(base.astype(np.int64), x, y, rot, 0)
        out.append(Polygon(pts))
    return out


def exact_all(polys: list[Polygon], pairs: np.ndarray, area: Callable, pen: Callable) -> tuple[int, int]:
    ta = tp = 0
    for i, j in pairs.tolist():
        a = area(polys[i], polys[j])
        if a > 0:
            ta += a
            tp += pen(polys[i], polys[j])
    return ta, tp


def bench_broad_exact(n: int, reps: int) -> None:
    polys = polys_for(n, seed=n)
    boxes = g.polygon_boxes(polys)
    pairs = g.aabb_pairs(boxes, 0)
    assert np.array_equal(pairs, acc.aabb_pairs(boxes, 0))
    want = exact_all(polys, pairs, g.overlap_area, g.penetration)
    got = exact_all(polys, pairs, acc.overlap_area, acc.penetration)
    assert want == got, (want, got)
    print(
        f"\n#### {n} footprints: {len(pairs)} box pairs, {sum(1 for i, j in pairs.tolist() if g.overlap_area(polys[i], polys[j]) > 0)} overlapping"
    )
    print("| kernel | Python | native | speed-up |")
    print("| --- | --- | --- | --- |")
    row(
        "aabb_pairs (all pairs)",
        timeit(lambda: g.aabb_pairs(boxes, 0), reps * 3),
        timeit(lambda: acc.aabb_pairs(boxes, 0), reps * 3),
    )
    row(
        "exact overlap_area + penetration over candidate pairs",
        timeit(lambda: exact_all(polys, pairs, g.overlap_area, g.penetration), reps),
        timeit(lambda: exact_all(polys, pairs, acc.overlap_area, acc.penetration), reps * 3),
    )

    def both_py() -> object:
        p = g.aabb_pairs(g.polygon_boxes(polys), 0)
        return exact_all(polys, p, g.overlap_area, g.penetration)

    def both_nat() -> object:
        p = acc.aabb_pairs(g.polygon_boxes(polys), 0)
        return exact_all(polys, p, acc.overlap_area, acc.penetration)

    row(
        "broad phase + exact overlap (polygon_boxes included)",
        timeit(both_py, reps),
        timeit(both_nat, reps * 3),
    )
    # gap on the nearest pairs
    gp = g.aabb_pairs(boxes, 2 * MM)[:400]
    assert [g.gap(polys[i], polys[j]) for i, j in gp.tolist()] == [
        acc.gap(polys[i], polys[j]) for i, j in gp.tolist()
    ]
    row(
        f"gap over {len(gp)} pairs within 2 mm",
        timeit(lambda: [g.gap(polys[i], polys[j]) for i, j in gp.tolist()], max(3, reps // 2)),
        timeit(lambda: [acc.gap(polys[i], polys[j]) for i, j in gp.tolist()], reps * 3),
    )


def pick_pairs(polys: list[Polygon], pairs: np.ndarray) -> dict[str, tuple[Polygon, Polygon]]:
    out: dict[str, tuple[Polygon, Polygon]] = {}
    for i, j in pairs.tolist():
        a, b = polys[i], polys[j]
        if g.overlap_area(a, b) <= 0:
            continue
        rect = g._rect_bounds(g._ring(a)) is not None and g._rect_bounds(g._ring(b)) is not None
        out.setdefault("rect x rect" if rect else "convex (rotated / hexagon)", (a, b))
        if len(out) == 2:
            break
    return out


def bench_single(reps: int) -> None:
    polys = polys_for(300, seed=300)
    pairs = g.aabb_pairs(g.polygon_boxes(polys), 0)
    print("\n#### Single overlap_area + penetration call on one overlapping pair")
    print("| pair | Python | native (via shim) | speed-up |")
    print("| --- | --- | --- | --- |")
    for name, (a, b) in pick_pairs(polys, pairs).items():
        row(
            name,
            timeit(lambda: (g.overlap_area(a, b), g.penetration(a, b)), reps * 4),
            timeit(lambda: (acc.overlap_area(a, b), acc.penetration(a, b)), reps * 40),
        )


# --------------------------------------------------------------------------- Hungarian


def cost_matrix(n: int, m: int, rng: random.Random) -> list[list[int]]:
    limit = 5 * MM
    return [[prox.assign_cost(rng.randint(500_000, 40 * MM), limit) for _ in range(m)] for _ in range(n)]


def bench_hungarian(reps: int) -> None:
    rng = random.Random(7)
    print("\n#### Hungarian (rows x columns), assign_cost-style int costs (about 2^78)")
    print("| size | Python | native (via shim) | native raw call | speed-up (shim) |")
    print("| --- | --- | --- | --- | --- |")
    for n, m in ((16, 16), (16, 24), (64, 64)):
        ms = [cost_matrix(n, m, rng) for _ in range(40)]
        for c in ms:
            assert acc.hungarian(c) == prox.hungarian(c)
        k = [0]

        def nxt(f: Callable[[list[list[int]]], object]) -> Callable[[], object]:
            def run() -> object:
                k[0] += 1
                return f(ms[k[0] % len(ms)])

            return run

        py = timeit(nxt(prox.hungarian), reps if n < 64 else max(10, reps // 3))
        sh = timeit(nxt(acc.hungarian), reps * 3)
        raw = timeit(nxt(nat.hungarian), reps * 3)
        print(
            f"| {n}x{m} | {py[0]:,.1f} / {py[1]:,.1f} | {sh[0]:,.1f} / {sh[1]:,.1f} | {raw[0]:,.1f} / {raw[1]:,.1f} | {py[0] / sh[0]:,.1f}x |"
        )


# --------------------------------------------------------------------------- end to end


def board300(seed: int = 11) -> tuple[object, object]:
    rng = random.Random(seed)
    sizes = [(rng.randint(8, 70) * 100_000, rng.randint(8, 70) * 100_000) for _ in range(300)]
    side = int(math.sqrt(sum(w * h for w, h in sizes) / 0.55))
    parts = []
    for i, (w, h) in enumerate(sizes):
        rot = rng.choice([0, 0, 0, 90_000, 30_000, 45_000, 17_000])
        parts.append(
            hb.Part(f"R{i}", w, h, rng.randint(0, side), rng.randint(0, side), rot, rng.choice([0, 0, 1]))
        )
    return hb.build(parts)


def bench_end_to_end(reps: int) -> None:
    static, placement, _ = board300()
    rule = ho.HardOverlap()

    def full() -> list:
        ctx = RuleContext(rule.id, 0.0, {}, facts={}, params={})
        return rule.violations(static, placement, Routing(), {}, ctx)  # type: ignore[arg-type]

    def state() -> object:
        ctx = RuleContext(rule.id, 0.0, {}, facts={}, params={})
        return rule.prepare(static, placement, Routing(), {}, ctx)  # type: ignore[arg-type]

    rng = random.Random(5)
    n = len(static.footprints)  # type: ignore[attr-defined]
    side = int(max(np.abs(placement.x).max(), np.abs(placement.y).max()))  # type: ignore[attr-defined]
    moves = []
    for _ in range(1500):
        i = rng.randrange(n)
        dx, dy = rng.randint(-3 * MM, 3 * MM), rng.randint(-3 * MM, 3 * MM)
        moves.append(
            hb.move_of(placement, i, int(placement.x[i]) + dx, int(placement.y[i]) + dy)  # type: ignore[attr-defined,arg-type]
        )

    saved = (cy.pair_overlap, ho.overlapping_rows)

    def variant(native_pair: bool, native_rows: bool) -> None:
        cy.pair_overlap = acc.pair_overlap if native_pair else saved[0]
        ho.overlapping_rows = acc.overlapping_rows if native_rows else saved[1]

    names = (
        ("python", (False, False)),
        ("native exact kernel", (True, False)),
        ("native exact + row query", (True, True)),
    )
    results: dict[str, dict[str, object]] = {}
    acc_s: dict[str, dict[str, list[int]]] = {nm: {"full": [], "prep": [], "delta": []} for nm, _ in names}
    for rnd in range(4):  # variants interleaved so that machine noise hits all of them alike
        for name, flags in names:
            variant(*flags)
            v = full()
            st = state()
            d = [rule.delta_cost(st, m) for m in moves[:200]]  # type: ignore[arg-type]
            if rnd == 0:
                results[name] = {"v": v, "d": d}
            for _ in range(max(3, reps // 4)):
                t = time.perf_counter_ns()
                full()
                acc_s[name]["full"].append(time.perf_counter_ns() - t)
                t = time.perf_counter_ns()
                state()
                acc_s[name]["prep"].append(time.perf_counter_ns() - t)
            for m in moves:
                t = time.perf_counter_ns()
                rule.delta_cost(st, m)  # type: ignore[arg-type]
                acc_s[name]["delta"].append(time.perf_counter_ns() - t)
    for name, _ in names:
        results[name].update({k: stats(v) for k, v in acc_s[name].items()})
    variant(False, False)
    base = results["python"]
    for name, r in results.items():
        assert r["v"] == base["v"], name
        assert r["d"] == base["d"], name
    nviol = len(base["v"])  # type: ignore[arg-type]
    print(f"\n#### End to end, HARD-OVERLAP on a 300-part synthetic board ({nviol} violations)")
    print(
        "| variant | full evaluation (ms) | prepare (ms) | delta_cost (us) | speed-up full | speed-up delta |"
    )
    print("| --- | --- | --- | --- | --- | --- |")
    for name, r in results.items():
        f, p, d = r["full"], r["prep"], r["delta"]
        print(
            f"| {name} | {f[0] / 1e3:,.2f} / {f[1] / 1e3:,.2f} | {p[0] / 1e3:,.2f} / {p[1] / 1e3:,.2f} | {d[0]:,.1f} / {d[1]:,.1f} |"
            f" {base['full'][0] / f[0]:,.2f}x | {base['delta'][0] / d[0]:,.2f}x |"  # type: ignore[index]
        )
    print("(all variants return identical violation lists and identical delta_cost values for 1500 moves)")


# --------------------------------------------------------------------------- boundary


def bench_overhead() -> None:
    print("\n#### Cost of crossing the PyO3 boundary (per call)")
    tiny_a = np.array([[0, 0], [10, 0], [10, 10], [0, 10]], dtype=np.int64)
    tiny_b = tiny_a + 5
    boxes = np.zeros((2, 4, 300), dtype=np.int64)
    side = np.ascontiguousarray(boxes[1])

    def py_call() -> int:
        return len(tiny_a)

    for name, fn in (
        ("empty Python function call", lambda: py_call()),
        ("native noop(int)", lambda: nat.noop(3)),
        (
            "native overlap_pen on two 4-point rings (2 buffers in, tuple out)",
            lambda: nat.overlap_pen(tiny_a, tiny_b),
        ),
        (
            "native rows_overlapping, 300 rows (buffer in, bytearray out)",
            lambda: nat.rows_overlapping(side, 300, 0, 0, 5, 5),
        ),
        ("shim rows_overlapping incl. np.frombuffer", lambda: acc.overlapping_rows(boxes, 1, (0, 0, 5, 5))),
        ("numpy mask rows query (Python original)", lambda: cy.overlapping_rows(boxes, 1, (0, 0, 5, 5))),
        ("native hungarian 1x1 (list in)", lambda: nat.hungarian([[1]])),
    ):
        reps = 200_000
        for _ in range(1000):
            fn()
        t = time.perf_counter_ns()
        for _ in range(reps):
            fn()
        print(f"- {name}: {(time.perf_counter_ns() - t) / reps:,.0f} ns")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    reps = 8 if ap.parse_args().quick else 40
    print(
        f"python {sys.version.split()[0]}, numpy {np.__version__}, native kernel version {nat.KERNEL_VERSION}"
    )
    bench_overhead()
    for n in (300, 1000):
        bench_broad_exact(n, max(5, reps // 4) if n == 1000 else reps // 2)
    bench_single(reps)
    bench_hungarian(reps)
    bench_end_to_end(max(5, reps // 3))


if __name__ == "__main__":
    main()
