"""Per-rule cost on a board: full evaluation, prepare, apply and delta_cost percentiles over random moves.

    py -m uv run python bench/solver/rule_cost.py synth:300 --moves 200
    py -m uv run python bench/solver/rule_cost.py fixtures/fetched/<board>.kicad_pcb --moves 200

``synth:N`` is the seeded synthetic board of ``tests/place_boards.py`` (seed ``--seed``). ``synth:N:dense``
folds the signal nets into 12 board-spanning nets; ``synth:N:off`` stacks every part beside the board.
With ``--polish`` the placer runs afterwards on the same board and its candidate throughput is printed.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from place_boards import synth  # noqa: E402

from copperlint.core.model import BoardStatic, Net, Routing  # noqa: E402
from copperlint.intent.facts import extract_facts  # noqa: E402
from copperlint.pipeline import (  # noqa: E402
    NO_FAB,
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
    default_ruleset,
)
from copperlint.rules.base import Move  # noqa: E402
from copperlint.solver.place import PlaceConfig, place  # noqa: E402
from copperlint.solver.place.constraints import build_constraints  # noqa: E402
from copperlint.solver.place.geom import Shapes  # noqa: E402
from copperlint.solver.place.moves import Mover  # noqa: E402
from copperlint.solver.place.objective import Objective  # noqa: E402


def merge_signal_nets(static: BoardStatic, k: int) -> tuple[BoardStatic, Any]:
    """Fold the signal nets S* into ``k`` big nets: about 50 pins each, so the ratsnests span the board."""

    def fold(name: str | None) -> str | None:
        if name is not None and name.startswith("S"):
            return f"S{int(name[1:]) % k}"
        return name

    fps = tuple(
        replace(fp, pads=tuple(replace(p, net=fold(p.net)) for p in fp.pads)) for fp in static.footprints
    )
    used = sorted({p.net for fp in fps for p in fp.pads if p.net is not None})
    merged = BoardStatic(fps, tuple(Net(n) for n in used), static.stackup)
    return merged, extract_facts(merged, Routing(), {}, {})


def load(src: str, seed: int) -> Any:
    if src.startswith("synth:"):
        n, _, mode = src[6:].partition(":")
        static, pl, rt, facts = synth(int(n), seed, off_board=(mode == "off"))
        if mode == "dense":
            static, facts = merge_signal_nets(static, 12)
        return static, pl, rt, facts
    text, read = _load_text_and_board(Path(src))
    rt = Routing()
    facts = _board_provider(text, read, None)(read.static, read.placement, rt, {})
    return read.static, read.placement, rt, facts


def pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("board")
    ap.add_argument("--moves", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--skip-full", default="", help="comma list of rule ids whose full evaluation is skipped")
    ap.add_argument(
        "--old-cross", action="store_true", help="time the frozen first CROSS (tests/cross_oracle.py)"
    )
    ap.add_argument("--polish", action="store_true")
    ap.add_argument("--polish-candidates", type=int, default=20000)
    a = ap.parse_args()
    static, pl, rt, facts = load(a.board, a.seed)
    rs = default_ruleset()
    cfg = PlaceConfig()
    t0 = time.perf_counter()
    obj = Objective.create(static, pl, rt, {}, NO_FAB, rs, facts, cfg)
    print(
        f"{a.board}: {obj.n} parts; Objective.create {time.perf_counter() - t0:.2f} s; rules {len(obj.slots)}"
    )
    cons = build_constraints(static, obj.base, obj.routing, {}, facts, cfg)
    mover = Mover(obj, cons, Shapes(static), ())
    rng = random.Random(a.seed)
    g = cons.grid
    moves: list[Move] = []
    movable = [i for i in range(obj.n) if not cons.frozen(i)]
    for _ in range(a.moves * 6):
        row = rng.choice(movable)
        mv = (
            mover.translate(row, rng.randrange(-30, 31) * g, rng.randrange(-30, 31) * g)
            if rng.randrange(3)
            else mover.rotate(row, rng.choice(cons.rot_sets[row]))
        )
        if mv is not None:
            moves.append(mv)
        if len(moves) == a.moves:
            break
    if a.old_cross:
        from cross_oracle import Cross as OldCross  # pyright: ignore[reportMissingImports]

        for s in obj.slots:
            if s.rule.id == "CROSS":
                s.rule = OldCross()
                s.state = s.rule.prepare(static, obj._placement(), obj.routing, {}, s.ctx)  # pyright: ignore[reportPrivateUsage]
    skip = set(filter(None, a.skip_full.split(",")))
    placement = obj._placement()  # pyright: ignore[reportPrivateUsage]
    print(
        f"{'rule':16} {'full s':>8} {'apply ms':>9} {'d med ms':>9} {'d p95':>8} {'d max':>8} {'d mean':>8}"
    )
    tot_med = 0.0
    for s in obj.slots:
        full = float("nan")
        if s.rule.id not in skip:
            t = time.perf_counter()
            s.rule.violations(static, placement, obj.routing, {}, s.ctx)
            full = time.perf_counter() - t
        ds: list[float] = []
        for mv in moves:
            t = time.perf_counter()
            s.rule.delta_cost(s.state, mv)
            ds.append((time.perf_counter() - t) * 1e3)
        aps: list[float] = []
        for mv in moves[:20]:
            t = time.perf_counter()
            s.rule.apply(s.state, mv)
            aps.append((time.perf_counter() - t) * 1e3)
        tot_med += statistics.median(ds)
        print(
            f"{s.rule.id:16} {full:8.3f} {statistics.median(aps):9.3f} {statistics.median(ds):9.3f} "
            f"{pct(ds, 0.95):8.3f} {max(ds):8.3f} {statistics.mean(ds):8.3f}"
        )
    t = time.perf_counter()
    for mv in moves:
        obj.evaluate(mv)
    ev = (time.perf_counter() - t) / len(moves) * 1e3
    per: list[float] = []
    for mv in moves:
        t = time.perf_counter()
        obj.evaluate(mv)
        per.append((time.perf_counter() - t) * 1e3)
    print(
        f"sum of rule medians {tot_med:.3f} ms; Objective.evaluate per move: "
        f"median {statistics.median(per):.3f} p95 {pct(per, 0.95):.3f} mean {ev:.3f} ms"
    )
    if a.polish:
        res = place(
            static,
            pl,
            rt,
            {},
            NO_FAB,
            rs,
            facts,
            PlaceConfig(max_candidates=a.polish_candidates, drift_check="off", polish_max_passes=3),
            clock=time.monotonic,
        )
        for r in res.recorder.records:
            print(f"stage {r.name}: cand {r.candidates} wall {r.wall_s:.2f}")
        wall = sum(r.wall_s for r in res.recorder.records)
        print(
            f"total candidates {res.recorder.total_candidates} in {wall:.1f} s "
            f"= {res.recorder.total_candidates / wall:.1f}/s"
        )
        print(f"key before {res.key_before} after {res.key_after}")


if __name__ == "__main__":
    main()
