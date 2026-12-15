"""From-schematic regression bench: schematic -> netlist -> unplaced board -> place -> plan -> place again.

    uv run --no-sync python -m bench.from_schematic.run [BOARD ...] [--corpus DIR] [--kicad-python PATH]
    uv run --no-sync python -m bench.from_schematic.run --summarize-only [BOARD ...]

The generator scripts sit in the local corpus under ``<corpus>/_gen`` (git-ignored, never copied here); this
file drives them and reads their outputs from ``bench/results/local/synthetic`` (git-ignored). Each board's
``noplan`` and ``plan`` variants add one line to the bench history. The schematic step needs ``kicad-cli`` on
PATH; the board build needs a KiCad Python (``--kicad-python`` or ``COPPERLINT_KICAD_PYTHON``).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from copperlint.pipeline import ROOT
from copperlint.tools import bench_history

DEFAULT_BOARDS: tuple[str, ...] = ("t1-ldo-led", "t2-adc-breakout", "t3-mcu-usb", "t4-daq-mixed")
VARIANTS: tuple[str, ...] = ("noplan", "plan")
OUT = ROOT / "bench" / "results" / "local" / "synthetic"
NOTE = "synthetic from-schematic bench (bench/from_schematic/run.py)"


def _run(cmd: Sequence[str]) -> None:
    print("$ " + " ".join(cmd), flush=True)
    subprocess.run(list(cmd), cwd=ROOT, check=True)


def board_size(gen: Path, name: str) -> tuple[str, str]:
    """Width and height (mm, as the generator prints them) of a board from the generator's plans module."""
    code = "import sys; sys.path.insert(0, sys.argv[1]); import plans; print(*plans.SIZES[sys.argv[2]])"
    out = subprocess.run(
        [sys.executable, "-c", code, gen.as_posix(), name],
        capture_output=True,
        text=True,
        check=True,
        cwd=ROOT,
    ).stdout.split()
    return out[0], out[1]


def build(gen: Path, corpus: Path, names: Sequence[str], kicad_python: str) -> None:
    """Schematic, netlist and ERC, then the unplaced board and both placement variants per board."""
    _run([sys.executable, gen.joinpath("make_sch.py").as_posix(), corpus.as_posix(), *names])
    for name in names:
        d = corpus / name
        w, h = board_size(gen, name)
        print(f"== {name}: unplaced board", flush=True)
        _run(
            [
                kicad_python,
                gen.joinpath("build_pcb.py").as_posix(),
                d.joinpath(f"{name}.net").as_posix(),
                d.joinpath(f"{name}.kicad_pcb").as_posix(),
                w,
                h,
            ]
        )
        print(f"== {name}: place without plan", flush=True)
        _run(["bash", gen.joinpath("run_place.sh").as_posix(), name, "noplan"])
        print(f"== {name}: plan, place with plan", flush=True)
        _run(["bash", gen.joinpath("pipeline.sh").as_posix(), name])


def placer_counts(log: Path) -> dict[str, float]:
    t = log.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"HARD findings after: (\d+) involving a movable part, (\d+) only locked", t)
    soft = re.findall(r"SOFT [\d.]+ -> ([\d.]+)", t)
    if not m or not soft:
        raise SystemExit(f"{log}: no HARD / SOFT summary (did the placer finish?)")
    return {"hard_movable": int(m.group(1)), "hard_fixed_only": int(m.group(2))}


def lint_summary(report: Path) -> dict[str, float]:
    s = json.loads(report.read_text(encoding="utf-8"))["body"]["summary"]
    return {"hard": int(s["hard"]), "soft": float(s["soft_cost"])}


def history_entries(names: Sequence[str], prov: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for name in names:
        for variant in VARIANTS:
            d = OUT / name
            counts = placer_counts(d / f"{variant}.place.log")
            lint = lint_summary(d / f"{variant}.report.json")
            wall = float((d / f"{variant}.wall").read_text(encoding="utf-8").strip())
            run = {
                "board": name,
                "variant": variant,
                "mode": "scratch",
                "seed": 1,
                "hard_movable": counts["hard_movable"],
                "hard_fixed_only": counts["hard_fixed_only"],
                "hard_lint": lint["hard"],
                "soft": lint["soft"],
                "wall_s": wall,
                "source": "synthetic",
            }
            entries.append(bench_history.make_entry(run, prov=prov, note=NOTE))
            print(
                f"{name} {variant}: HARD movable {counts['hard_movable']} lint {lint['hard']}, "
                f"SOFT {lint['soft']:.2f}, {wall:.0f} s"
            )
    return entries


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("boards", nargs="*", default=list(DEFAULT_BOARDS))
    ap.add_argument("--corpus", type=Path, default=ROOT / "private" / "corpus" / "synthetic")
    ap.add_argument("--kicad-python", default=os.environ.get("COPPERLINT_KICAD_PYTHON", sys.executable))
    ap.add_argument(
        "--summarize-only", action="store_true", help="skip the pipeline; summarise existing outputs"
    )
    ap.add_argument("--history", type=Path, default=bench_history.DEFAULT_PATH)
    ns = ap.parse_args(argv)

    gen = ns.corpus / "_gen"
    if not ns.summarize_only:
        if not (gen / "make_sch.py").exists():
            raise SystemExit(f"generator not found: {gen}")
        build(gen, ns.corpus, ns.boards, ns.kicad_python)
    entries = history_entries(ns.boards, bench_history.provenance())
    n = bench_history.append(ns.history, entries)
    print(f"appended {n} lines to {ns.history}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
