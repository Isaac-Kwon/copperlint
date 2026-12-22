"""Router bench: completion, DRC, vias and time per board.

    uv run --no-sync python -m bench.route.run --set synthetic --corpus private/corpus \
        --placed bench/results/local/synthetic [--placed-name noplan]
    uv run --no-sync python -m bench.route.run --set synthetic4 --corpus private/corpus \
        --placed bench/results/local
    uv run --no-sync python -m bench.route.run --set public --corpus private/corpus
    uv run --no-sync python -m bench.route.run --set public-guard --corpus private/corpus

``--list`` prints the boards the set resolves to and exits without routing anything.
Each board runs in its own process with a time limit, on a copy under ``--out`` (git-ignored). DRC needs
``kicad-cli``; the Freerouting comparison runs only when Java and ``COPPERLINT_FREEROUTING_JAR`` are there.
Timing runs are valid only when nothing else is benchmarking on the machine.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from copperlint.pipeline import ROOT, default_ruleset
from copperlint.tools import bench_history

from .boards import PUBLIC_GUARD, BenchBoard, public, public_guard, synthetic, synthetic4

DEFAULT_OUT = ROOT / "bench" / "results" / "local" / "route"


def footprints(spec: BenchBoard) -> int:
    return spec.board.read_bytes().count(b"(footprint ")


def bench_board(
    spec: BenchBoard, out: Path, *, timeout_s: float, repeat: int, lns: bool = False, seed: int = 0
) -> dict[str, Any]:
    folder = out / spec.set / spec.name
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / "record.json"
    record.unlink(missing_ok=True)
    cmd = [sys.executable, "-m", "bench.route.one", "--name", spec.name, "--set", spec.set]
    cmd += ["--board", str(spec.board.resolve()), "--work", str(folder.resolve())]
    cmd += ["--record", str(record.resolve()), "--repeat", str(repeat)]
    if spec.project is not None:
        cmd += ["--project", str(spec.project.resolve())]
    if spec.intent is not None:
        cmd += ["--intent", str(spec.intent.resolve())]
    if lns:
        cmd += ["--lns"]
    cmd += ["--seed", str(seed)]
    failed = {"board": spec.name, "set": spec.set}
    try:
        with (folder / "run.log").open("w", encoding="utf-8") as log:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, timeout=timeout_s, check=False
            )
    except subprocess.TimeoutExpired:
        return {**failed, "error": f"over the {timeout_s:g} s limit"}
    if proc.returncode != 0 or not record.is_file():
        lines = (folder / "run.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()
        return {**failed, "error": lines[-1] if lines else f"exit {proc.returncode}"}
    return json.loads(record.read_text(encoding="utf-8"))


def table(records: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        f"{'board':<28} {'parts':>5} {'done':>11} {'pct':>6} {'trace%':>6} {'vias':>5} {'trace_v':>7} "
        f"{'tr_v/c':>6} {'pour_v':>6} {'human':>6} {'acc':>4} {'blk':>4} {'bud':>4} {'drop':>4} {'pour':>4} "
        f"{'units':>9} {'u_neg':>8} {'u_leg':>8} {'u_rip':>8} "
        f"{'u_ret':>8} {'u_join':>8} {'key':>9} {'new_drc':>7} {'wall_s':>7} {'total_s':>7} {'HARD':>9} DRC"
    ]
    for r in records:
        if "error" in r:
            lines.append(f"{r['board']:<28} FAILED: {r['error']}")
            continue
        drc = r.get("drc")
        if drc is None:
            verdict = "not run"
            new_drc: object = None
        elif drc["clean"]:
            verdict = f"clean, unconnected {drc['unconnected_after']}"
            new_drc = 0
        else:
            verdict = f"worse {drc['worse_types']} new {drc['on_new_items']}"
            new_drc = sum(drc["on_new_items"].values())
        human = r.get("human", {}).get("vias_per_connection")
        hard = f"{r['lint_before']['hard']}->{r['lint_after']['hard']}" if "lint_after" in r else "-"
        if not r.get("same_body", True):
            verdict += "; BODY DIFFERS between runs"
        elif not r.get("same_copy", True):
            verdict += "; copy bytes differ between runs" + (
                " (zone fills only)" if r.get("same_copy_without_fills") else ""
            )
        opens = r.get("opens_by_reason", {})
        units = r.get("units", {})
        lines.append(
            f"{r['board']:<28} {r['parts']:>5} {r['routed']:>5}/{r['connections']:<5} "
            f"{_num(r['completion_pct']):>6} {_num(r['trace_completion_pct']):>6} {r['vias']:>5} "
            f"{r.get('trace_vias', 0):>7} {_num(r.get('trace_vias_per_connection')):>6} "
            f"{r.get('pour_vias', 0):>6} {_num(human):>6} "
            f"{opens.get('no_access', 0):>4} {opens.get('blocked', 0):>4} {opens.get('budget', 0):>4} "
            f"{opens.get('pour_drop', 0):>4} {r.get('pour_open_after_refill', 0):>4} "
            f"{sum(units.values()):>9} {units.get('negotiate', 0):>8} {units.get('legal', 0):>8} "
            f"{units.get('ripup', 0):>8} {units.get('retry', 0):>8} {units.get('joins', 0):>8} "
            f"{'/'.join(str(k) for k in r.get('key', [])):>9} "
            f"{_num(new_drc):>7} {r['wall_s']:>7.1f} {r['total_s']:>7.1f} {hard:>9} {verdict}"
        )
    done = [r["completion_pct"] for r in records if r.get("completion_pct") is not None]
    if done:
        lines.append(f"median completion {statistics.median(done):.1f} % over {len(done)} boards")
    return "\n".join(lines) + "\n"


def _num(v: object) -> str:
    return "-" if v is None else f"{v:g}"


def history_entries(records: Sequence[Mapping[str, Any]], note: str) -> list[dict[str, Any]]:
    """Bench history lines of the public boards (the history holds no local-only board)."""
    prov = bench_history.provenance(default_ruleset().version)
    out: list[dict[str, Any]] = []
    for r in records:
        if "error" in r or "lint_after" not in r or r["set"] != "public":
            continue
        run = {
            "board": r["board"],
            "mode": "route",
            "seed": 0,
            "hard_movable": r["lint_after"]["hard"],
            "soft": r["lint_after"]["soft_cost"],
            "wall_s": r["wall_s"],
            "completion_pct": r["completion_pct"],
            "vias": r["vias"],
            "native": r["native"],
        }
        out.append(bench_history.make_entry(run, prov=prov, note=note))
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "--set",
        choices=("synthetic", "synthetic4", "public", "public-guard", "all"),
        default="all",
        dest="set_",
        help="public-guard: the 40 public boards of the no-regression list (not part of all)",
    )
    ap.add_argument("--list", action="store_true", help="print the boards of the set and exit")
    ap.add_argument("--corpus", type=Path, default=ROOT / "private" / "corpus", help="local corpus folder")
    ap.add_argument(
        "--placed",
        type=Path,
        help="placed boards: <name>/<placed-name>.kicad_pcb, synthetic4: <placed>/synthetic4/<name>/...",
    )
    ap.add_argument(
        "--placed-name", choices=("plan", "noplan"), default="plan", help="which placement to route"
    )
    ap.add_argument("--fetched", type=Path, default=ROOT / "fixtures" / "fetched", help="public fetch folder")
    ap.add_argument("--only", help="comma-separated board names")
    ap.add_argument("--max-parts", type=int, default=0, help="skip larger boards (0: run every size)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--history", type=Path, default=bench_history.DEFAULT_PATH)
    ap.add_argument("--note", default="router bench")
    ap.add_argument("--timeout", type=float, default=900.0, help="seconds per board")
    ap.add_argument("--lns", action="store_true", help="run the large-neighbourhood search stage")
    ap.add_argument("--seed", type=int, default=0, help="seed of the search")
    ap.add_argument("--repeat", type=int, default=1, help="runs per board; above 1 also checks determinism")
    ns = ap.parse_args(argv)

    boards: list[BenchBoard] = []
    if ns.set_ in ("synthetic", "all"):
        boards += synthetic(ns.corpus, ns.placed, ns.placed_name)
    if ns.set_ == "synthetic4":
        boards += synthetic4(ns.corpus, ns.placed, ns.placed_name)
    if ns.set_ in ("public", "public-guard", "all"):
        public_boards = public(
            [
                (ROOT / "fixtures" / "manifest.toml", ns.fetched),
                (ns.corpus / "manifest.toml", ns.corpus / "fetched"),
            ]
        )
        if ns.set_ == "public-guard":
            boards += [replace(b, set="public-guard") for b in public_guard(public_boards)]
        else:
            boards += public_boards
        if ns.set_ == "public-guard" and len(boards) != len(PUBLIC_GUARD):
            print(f"public-guard: {len(boards)} of {len(PUBLIC_GUARD)} boards resolve here", flush=True)
    if ns.only:
        wanted = set(ns.only.split(","))
        boards = [b for b in boards if b.name in wanted]
    if ns.max_parts:
        kept = [b for b in boards if footprints(b) <= ns.max_parts]
        if len(kept) < len(boards):
            print(f"skipped {len(boards) - len(kept)} boards over {ns.max_parts} parts")
        boards = kept
    if ns.list:
        for spec in boards:
            print(f"{spec.set}\t{spec.name}\t{spec.board}")
        print(f"{len(boards)} boards in {ns.set_}")
        return 0 if boards else 2
    if not boards:
        print("no boards to run")
        return 2

    ns.out.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for spec in boards:
        records.append(
            bench_board(spec, ns.out, timeout_s=ns.timeout, repeat=ns.repeat, lns=ns.lns, seed=ns.seed)
        )
        print(table(records[-1:]).splitlines()[1], flush=True)
        with (ns.out / f"{ns.set_}.jsonl").open("w", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps(r, sort_keys=True) + "\n" for r in records)
    text = table(records)
    (ns.out / f"{ns.set_}.txt").write_text(text, encoding="utf-8")
    print(text)
    bench_history.append(ns.history, history_entries(records, ns.note))
    return 0


if __name__ == "__main__":
    sys.exit(main())
