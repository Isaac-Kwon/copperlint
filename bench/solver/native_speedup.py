"""Speed of the optional native module against the pure-Python code, per workload.

    uv run --no-sync python bench/solver/native_speedup.py [--corpus DIR] [--reps 3] [--place-candidates 3000]

Three modes run interleaved in one process (so machine noise hits all of them alike) and the best CPU time of
``--reps`` repetitions is kept:

- ``python``: no native module (what ``COPPERLINT_NO_NATIVE=1`` does);
- ``assign``: only the Hungarian assignment, the one kernel the package used before the others were ported;
- ``native``: every kernel.

Workloads: parsing the board files, full lint of every committed board (and of ``--corpus DIR/*/*.kicad_pcb``
when given), and the placer (legalise + polish) on a seeded synthetic board. Every mode must produce the same
placer result; the script stops when it does not. Needs a built ``copperlint_native``.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from place_boards import synth  # noqa: E402

from copperlint import _native  # noqa: E402
from copperlint.io.component_loader import ComponentKnowledge  # noqa: E402
from copperlint.io.kicad_file import sexpr  # noqa: E402
from copperlint.pipeline import NO_FAB, default_ruleset, lint_board  # noqa: E402
from copperlint.solver.place import PlaceConfig, place  # noqa: E402


class _Only:
    """The native module restricted to some kernels: the others raise ``TypeError``, which every caller
    treats as "not mine" and answers in Python."""

    def __init__(self, mod: Any, names: set[str]) -> None:
        self._mod, self._names = mod, names

    def __getattr__(self, name: str) -> Any:
        if name in self._names:
            return getattr(self._mod, name)

        def declined(*_a: Any, **_k: Any) -> Any:
            raise TypeError("kernel switched off for the benchmark")

        return declined


def _set_mode(mode: str, mod: Any) -> None:
    _native.NATIVE = {"python": None, "assign": _Only(mod, {"hungarian"}), "native": mod}[mode]


def _best(fn: Any, reps: int) -> float:
    best = 1e18
    for _ in range(reps):
        t = time.process_time()
        fn()
        best = min(best, time.process_time() - t)
    return best


def _table(title: str, rows: list[tuple[str, dict[str, float]]]) -> None:
    print(
        f"\n{title}\n{'workload':34s} {'python s':>9s} {'assign s':>9s} {'native s':>9s} {'x vs python':>12s}"
    )
    tot = dict.fromkeys(("python", "assign", "native"), 0.0)

    def line(name: str, r: dict[str, float]) -> str:
        x = r["python"] / max(r["native"], 1e-3)
        return f"{name:34s} {r['python']:9.2f} {r['assign']:9.2f} {r['native']:9.2f} {x:12.1f}"

    for name, r in rows:
        print(line(name, r))
        for k in tot:
            tot[k] += r[k]
    if len(rows) > 1:
        print(line("total", tot))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--corpus", type=Path, help="folder of <name>/*.kicad_pcb boards to lint as well (read only)"
    )
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--place-candidates", type=int, default=3000)
    ap.add_argument("--place-parts", type=int, default=300)
    a = ap.parse_args()
    mod = _native.NATIVE
    if mod is None:
        sys.exit("copperlint_native is not built (or COPPERLINT_NO_NATIVE=1): nothing to compare")
    modes = ("python", "assign", "native")

    boards = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))
    if a.corpus:
        boards += sorted(a.corpus.glob("*/*.kicad_pcb"))

    texts = [p.read_text(encoding="utf-8") for p in boards]
    res: dict[str, float] = {}
    for m in modes:
        _set_mode(m, mod)
        res[m] = _best(lambda: [sexpr.parse(t) for t in texts], a.reps)
    _table("parse (s-expression text to tree)", [(f"{len(texts)} board files", res)])

    rows: list[tuple[str, dict[str, float]]] = []
    for p in boards:
        best = dict.fromkeys(modes, 1e18)
        for _ in range(a.reps):
            for m in ("python", "native"):
                _set_mode(m, mod)
                t = time.process_time()
                try:
                    lint_board(p, knowledge=ComponentKnowledge(read_heights=False))
                except Exception:  # an unreadable board is skipped in every mode alike
                    break
                best[m] = min(best[m], time.process_time() - t)
        if best["native"] < 1e17:
            best["assign"] = best["python"]  # not measured: the assignment is not part of a lint
            rows.append((p.parent.name, best))
    _table("full lint (read, facts, every rule; the assign column repeats python)", rows)

    static, placement, routing, facts = synth(a.place_parts, 1)
    cfg = PlaceConfig(max_candidates=a.place_candidates, drift_check="off", polish_max_passes=3)
    rs = default_ruleset()
    stage: dict[str, dict[str, float]] = {}
    keys: dict[str, Any] = {}
    for _ in range(a.reps):
        for m in modes:
            _set_mode(m, mod)
            r = place(static, placement, routing, {}, NO_FAB, rs, facts, cfg, clock=time.monotonic)
            keys[m] = (
                r.key_after,
                r.recorder.total_candidates,
                r.placement.x.tobytes(),
                r.placement.y.tobytes(),
            )
            for rec in r.recorder.records:
                cur = stage.setdefault(rec.name, {})
                cur[m] = min(cur.get(m, 1e18), rec.wall_s)
    if not (keys["python"] == keys["assign"] == keys["native"]):
        sys.exit("placer results differ between modes")
    rows = [(f"{k} stage ({a.place_parts} parts)", v) for k, v in stage.items() if v["native"] > 0.05]
    _table(
        f"placer, synth board, {a.place_candidates} candidates (wall s per stage; same result in all modes)",
        rows,
    )


if __name__ == "__main__":
    main()
