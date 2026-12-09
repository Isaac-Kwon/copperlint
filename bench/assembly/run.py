"""Run the arms over the board sets, write a JSON result and a Markdown table.

    python -m bench.assembly [--bucket small|medium|large]... [--arm NAME]... [--board NAME]...
                             [--max-candidates 2000000] [--time-cap S] [--out bench/results/local/assembly]

Both arms stop on work budgets: the scratch arm's placer on ``--max-candidates`` (or when it converges),
the assembly arm's steps on the plan's work budgets. Their rows (all but ``wall_s``) are the same on every
run; the wall clock is only a safety stop behind them, and a row it cut is flagged ``time_capped`` and is not
reproducible. ``--time-cap`` puts a wall-clock cap back on the scratch arm's placer, for a quicker run whose
rows may then depend on the machine's speed and load.

Timing runs take ``share/locks/bench.lock`` (one benchmark at a time machine-wide) and release it afterwards;
when it stays held past ``--lock-wait`` the timings are skipped and the run says so.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from copperlint.tools.bench_prepare import prepare_board

from .arms import ARMS, ASSEMBLY_BOX_S, SCRATCH_SAFETY_S, RunCfg
from .boards import BUCKETS, ROOT, Case, bucket_of, discover, main_checkout

SCHEMA: Final = "copperlint/assembly-bench@0"
DEFAULT_OUT: Final = ROOT / "bench" / "results" / "local" / "assembly"


def lock_path() -> Path:
    env = os.environ.get("COPPERLINT_SHARE")
    share = Path(env) if env else main_checkout() / "docs" / "private" / "share"
    return share / "locks" / "bench.lock"


@contextmanager
def bench_lock(agent: str, task: str, wait_s: float, path: Path | None = None) -> Iterator[bool]:
    """Take the lock file (agent id, task, time); yields False without holding it when it stays taken."""
    p = path or lock_path()
    deadline = time.monotonic() + wait_s
    held = False
    while True:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f"{agent}\n{task}\n{datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}\n")
            held = True
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                break
            time.sleep(5)
    try:
        yield held
    finally:
        if held:
            p.unlink(missing_ok=True)


def run_cases(
    cases: Sequence[Case], arms: Sequence[str], cfg: RunCfg, buckets: Sequence[str]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="copperlint-asm-bench-") as tmp:
        for case in cases:
            try:
                prep = prepare_board(case.path, Path(tmp) / "prepared" / case.name)
            except Exception as exc:  # an unreadable board must not end the run
                msg = f"skipped {case.name}: {type(exc).__name__}: {str(exc)[:200]}"
                print(msg, file=sys.stderr, flush=True)
                continue
            bucket = bucket_of(prep.parts)
            if bucket is None or bucket not in buckets:
                continue
            for name in arms:
                arm = ARMS[name]
                row: dict[str, Any] = {
                    "board": case.name,
                    "origin": case.origin,
                    "bucket": bucket,
                    "arm": name,
                    "parts": prep.parts,
                    "movable": prep.moved,
                }
                if arm.skip is not None:
                    row["skipped"] = arm.skip
                else:
                    try:
                        row.update(
                            arm.run(prep.path, RunCfg(Path(tmp) / "work" / case.name, **_cfg_kwargs(cfg)))
                        )
                    except Exception as exc:  # one bad board must not end the run
                        row["error"] = f"{type(exc).__name__}: {exc}"[:300]
                rows.append(row)
                print(json.dumps(row, sort_keys=True), flush=True)
    return rows


def _cfg_kwargs(cfg: RunCfg) -> dict[str, Any]:
    return {
        "seed": cfg.seed,
        "time_cap_s": cfg.time_cap_s,
        "max_candidates": cfg.max_candidates,
        "fab": cfg.fab,
    }


QUALITY_COLS: Final = (
    "SOFT",
    "top SOFT rules",
    "decap find mean/max mm",
    "decap pad mean/max mm",
    "group spread mean/max",
    "crit spread mean/max",
    "cluster area total/median mm2",
)


def _mm(st: dict[str, Any]) -> str:
    return "-" if not st["n"] else f"{st['mean']}/{st['max']} (n={st['n']})"


def quality_cells(q: dict[str, Any]) -> list[str]:
    """The quality columns of one row, in ``QUALITY_COLS`` order."""
    top = sorted(q["soft_by_rule"].items(), key=lambda kv: -kv[1])[:3]
    return [
        str(q["soft_total"]),
        ", ".join(f"{k} {v}" for k, v in top) or "-",
        _mm(q["decap_finding_mm"]),
        _mm(q["decap_pad_mm"]),
        _mm(q["group_spread"]),
        _mm(q["crit_spread"]),
        f"{q['cluster_area_total_mm2']}/{q['cluster_area_median_mm2']} ({q['clusters']})",
    ]


def markdown(rows: Sequence[dict[str, Any]]) -> str:
    n = 11 + len(QUALITY_COLS)
    head = (
        "| bucket | board | arm | parts | movable | HARD | HARD mm | SOFT | HPWL mm "
        "| wall s | candidates | capped | " + " | ".join(QUALITY_COLS[1:]) + " |\n"
    )
    lines = [head + "|" + " --- |" * n]
    for r in rows:
        if "skipped" in r or "error" in r:
            note = f"skipped: {r['skipped']}" if "skipped" in r else f"error: {r['error']}"
            lines.append(
                f"| {r['bucket']} | {r['board']} | {r['arm']} | {r['parts']} | {r['movable']} "
                f"| {note} |" + "|" * (n - 6)
            )
            continue
        q = quality_cells(r["quality"]) if "quality" in r else ["-"] * len(QUALITY_COLS)
        lines.append(
            f"| {r['bucket']} | {r['board']} | {r['arm']} | {r['parts']} | {r['movable']} "
            f"| {r['hard_movable']} | "
            f"{r['hard_mm']} | {r['soft']} | {r['hpwl_mm']} | {r['wall_s']} | {r['candidates']} | "
            f"{'yes' if r['time_capped'] else 'no'} | " + " | ".join(q[1:]) + " |"
        )
    return "\n".join(lines) + "\n"


def bucket_summary(rows: Sequence[dict[str, Any]]) -> str:
    out = [
        "| bucket | arm | boards | median HARD | median wall s | time-capped | median SOFT "
        "| median decap pad mean mm | median decap find mean mm | median group spread mean "
        "| median cluster area total mm2 |",
        "|" + " --- |" * 11,
    ]

    def med(ok: Sequence[dict[str, Any]], pick: Any) -> str:
        v = [pick(r["quality"]) for r in ok if "quality" in r]
        v = [x for x in v if x is not None]
        return str(round(statistics.median(v), 3)) if v else "-"

    for b in BUCKETS:
        for arm in ARMS:
            ok = [r for r in rows if r["bucket"] == b and r["arm"] == arm and "hard_movable" in r]
            if ok:
                out.append(
                    f"| {b} | {arm} | {len(ok)} | {statistics.median(r['hard_movable'] for r in ok)} | "
                    f"{statistics.median(r['wall_s'] for r in ok)} | {sum(r['time_capped'] for r in ok)} | "
                    f"{med(ok, lambda q: q['soft_total'])} | "
                    f"{med(ok, lambda q: q['decap_pad_mm']['mean'])} | "
                    f"{med(ok, lambda q: q['decap_finding_mm']['mean'])} | "
                    f"{med(ok, lambda q: q['group_spread']['mean'])} | "
                    f"{med(ok, lambda q: q['cluster_area_total_mm2'])} |"
                )
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.assembly")
    ap.add_argument("--bucket", action="append", choices=list(BUCKETS))
    ap.add_argument("--arm", action="append", choices=list(ARMS))
    ap.add_argument("--board", action="append")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument(
        "--time-cap",
        type=float,
        default=None,
        help="a wall-clock cap on the scratch arm's placer, seconds, for speed (rows it cuts are not "
        f"reproducible); default: it stops on --max-candidates, with a {SCRATCH_SAFETY_S:.0f} s safety stop",
    )
    ap.add_argument("--max-candidates", type=int, default=2_000_000)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--lock-wait", type=float, default=600.0)
    ap.add_argument("--agent", default=os.environ.get("COPPERLINT_AGENT", "asm-bench"))
    ap.add_argument("--holdout", action="store_true")
    a = ap.parse_args(argv)
    cases = [c for c in discover(holdout=a.holdout) if not a.board or c.name in a.board]
    cfg = RunCfg(Path("."), a.seed, a.time_cap, a.max_candidates)
    with bench_lock(a.agent, "assembly bench", a.lock_wait) as held:
        if not held:
            print("bench.lock is held by someone else; timings skipped", file=sys.stderr)
            return 3
        rows = run_cases(cases, a.arm or list(ARMS), cfg, a.bucket or list(BUCKETS))
    a.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    doc = {
        "schema": SCHEMA,
        "when": stamp,
        "platform": platform.platform(),
        "config": {
            "seed": a.seed,
            "time_cap_s": a.time_cap,
            "max_candidates": a.max_candidates,
            "assembly_box_s": ASSEMBLY_BOX_S,
            "scratch_safety_s": SCRATCH_SAFETY_S,
        },
        "rows": rows,
    }
    (a.out / f"{stamp}.json").write_text(json.dumps(doc, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    md = bucket_summary(rows) + "\n" + markdown(rows)
    (a.out / f"{stamp}.md").write_text(md, encoding="utf-8")
    print(md)
    return 0
