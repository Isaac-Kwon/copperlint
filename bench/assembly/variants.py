"""The variants acceptance run: build a placement-variant set end to end on one board, route the top previews
and check the acceptance criteria that a script can check (determinism, no write before a pick, the t3 / t4
rows). The set is made by the daemon's own code over an in-memory board (the same refusal check, the same
batches of worker processes, the same stop at N distinct); nothing is written to the input board.

    python -m bench.assembly.variants BOARD [--plan assembly.yaml] [-n 4] [--seed 0] [--out DIR] [--lock]
        [--workers W] [--no-determinism] [--timeout S]

AC3 builds the set a second time with one worker and compares the folders; ``--no-determinism`` (timing
runs) builds it once. ``--timeout`` (default 1200 s) cancels the runs and stops the script.

Writes ``<out>/<board>-<stamp>.json`` and ``.txt`` (default ``bench/results/local/variants``). Timings are
only valid from the main venv under ``bench.lock`` (``--lock``); without it they are printed as indicative."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast

from copperlint import _native
from copperlint.core.model import fab_hash, intent_hash
from copperlint.daemon.variants import (
    MAX_AUTO_STEPS,
    Refusal,
    Start,
    VariantService,
    compute_runs,
    prepare_scope,
    terminate_workers,
    worker_count,
)
from copperlint.intent.assembly import model as asm_model
from copperlint.io.kicad_file.writer import patch_board
from copperlint.solver.variants import ids as vids
from copperlint.solver.variants import plan as vplan

from .arms import _default_fab  # pyright: ignore[reportPrivateUsage]
from .memory import MemoryBackend
from .run import ROOT, bench_lock

DEFAULT_OUT: Final = ROOT / "bench" / "results" / "local" / "variants"
AC7_RUNS_FACTOR: Final = 2.0
AC7_ROUTE_BUDGET_S: Final = 180.0
TIMEOUT_S: Final = 1200.0
KILL_GRACE_S: Final = 120.0
"""After the timeout cancelled the runs, how long the script waits for them before it exits anyway."""
Row = dict[str, Any]


class _Session:
    """What ``VariantService.build_set`` reads from a session: scratch folder, board file, fab."""

    def __init__(self, tmp: Path, board: Path, fab: str | None) -> None:
        self._tmp_dir = tmp
        self._board_path = board
        self._fab_spec = fab


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def folder_bytes(folder: Path) -> dict[str, bytes]:
    """Every file of a set folder by relative name (the scratch route copies are not part of the set)."""
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.glob("*.json"))
        if p.name != "board.kicad_pcb"
    }


def evaluate(d: Mapping[str, Any]) -> list[Row]:
    """The criteria rows from the measured numbers ``d``; pure, so a test can feed it."""
    rows: list[Row] = []

    def add(ac: str, ok: bool | None, text: str) -> None:
        rows.append({"ac": ac, "status": "n/a" if ok is None else ("pass" if ok else "fail"), "detail": text})

    det = d["det_identical"]
    add(
        "AC3",
        None if det is None else bool(det),
        f"1 vs {d.get('workers', 4)} workers byte-identical folder: {det} ({d['det_files']} files); "
        f"dropped duplicates listed: {d['dropped']}"
        + ("" if det is not None else "; not checked (--no-determinism or one worker)"),
    )
    add(
        "AC4",
        bool(d["board_unchanged"]) and bool(d["scratch_only"]),
        f"board bytes unchanged: {d['board_unchanged']}; "
        f"copies only under the scratch folder: {d['scratch_only']}",
    )
    best, base = tuple(d["best_key"]), tuple(d["base_key"])
    # the set carries the board as it is as its reference row, so "best <= the default run" is always
    # there to read; a variant itself beating it is reported, not required
    add(
        "AC6",
        d["distinct"] >= 2
        and bool(d.get("reference", False))
        and d["coarse_all"]
        and d["full_count"] >= min(2, d["route_top_k"]),
        f"distinct {d['distinct']} (need >= 2); reference row: {d.get('reference', False)}; "
        f"best variant key {list(best)} <= default run {list(base)}: {best <= base} (reported only); "
        f"coarse on all: {d['coarse_all']}; full on top {d['full_count']} of K {d['route_top_k']}",
    )
    ratio = d["t_runs"] / d["t_asm"] if d["t_asm"] > 0 else float("inf")
    ok7 = ratio <= AC7_RUNS_FACTOR and d["t_build"] <= AC7_ROUTE_BUDGET_S
    add(
        "AC7",
        ok7 if d["timing_valid"] else None,
        f"N variants {d['t_runs']:.1f} s = {ratio:.2f}x one assemble {d['t_asm']:.1f} s "
        f"(limit {AC7_RUNS_FACTOR}x; {d.get('computed', '?')} runs computed on {d.get('workers', '?')} "
        f"workers); "
        f"coarse + full {d['t_build']:.1f} s (limit {AC7_ROUTE_BUDGET_S:.0f} s); "
        + ("bench.lock held" if d["timing_valid"] else "indicative only: no bench.lock, loaded machine"),
    )
    return rows


def table(doc: Mapping[str, Any]) -> str:
    """The text report: board line, the variants, the criteria."""
    if doc.get("refused"):
        r = doc["refused"]
        return (
            f"board {doc['board']}  n {doc['n']}  seed {doc['seed']}  plan {doc['plan']}\n"
            f"refused: {r['code']}: {r['message']} (check {r['seconds']:.3f} s after one assemble "
            f"{doc['t_asm']:.1f} s)\n"
        )
    out = [
        f"board {doc['board']}  n {doc['n']}  seed {doc['seed']}  plan {doc['plan']}",
        f"base (one default run): hard {doc['base_key'][0]}  hard_mag {doc['base_key'][1]:.3f}  "
        f"soft {doc['base_key'][2]:.3f}",
        "",
        "rank  id           strategy      hard  hard_mag      soft  moved  c.open  route(compl/vias/open)",
    ]
    ref = doc.get("reference")
    if ref is not None:
        out.append(
            f"{'ref':>4}  {'(now)':<12} {'reference':<12} {ref['hard']:>5}  {ref['hard_mag']:>8.3f}  "
            f"{ref['soft']:>8.3f}  {0:>5}  {ref['coarse_open']:>6}  -"
        )
    for v in doc["variants"]:
        r = v["route"]
        rt = "-" if r is None else f"{r['completion']}/{r['vias']}/{r['open']}"
        out.append(
            f"{v['rank']:>4}  {v['id']:<12} {v['strategy']:<12} {v['hard']:>5}  {v['hard_mag']:>8.3f}  "
            f"{v['soft']:>8.3f}  {v['moved']:>5}  {v['coarse_open']:>6}  {rt}"
        )
    out += [f"failed {f['id']} {f['strategy']}: {f['error']}" for f in doc.get("failed", [])]
    out += ["", "criterion  status  detail"]
    out += [f"{r['ac']:<9}  {r['status']:<6}  {r['detail']}" for r in doc["acceptance"]]
    return "\n".join(out) + "\n"


def _load_backend(board: Path, plan: Path | None) -> tuple[MemoryBackend, str, float]:
    """Assemble the board in memory (the default run): returns the backend, the fab and the seconds taken."""
    from copperlint.assembling import Assembler

    fab = _default_fab(board)
    t0 = time.monotonic()
    # the router checks the intent against its schema, which wants a project name
    be = MemoryBackend.load(board, fab, {"project": {"name": board.stem}})
    asm = Assembler(be)
    if plan is not None:
        doc = asm_model.loads(plan.read_text(encoding="utf-8"), is_json=plan.suffix == ".json")
        be.write_plan(asm_model.normalize(doc, be.static))
        asm = Assembler(be)
    else:
        asm.propose(start="proposal", replace=False, ops=[], expected=None, dry_run=False)
    asm.auto(MAX_AUTO_STEPS)
    return be, fab, time.monotonic() - t0


def _runs(
    start: Start, base: Row, req: vplan.Request, workers: int, cancelled: Callable[[], bool]
) -> tuple[list[Any], int, float]:
    """The daemon's runs of the set: batches of ``workers`` processes until N distinct."""
    runs = vplan.plan_runs(vplan.BOARD, True, req)
    t0 = time.monotonic()
    res, computed = compute_runs(start, runs, base, req.n, workers, cancelled)
    return res, computed, time.monotonic() - t0


def _build(
    be: MemoryBackend,
    base: Row,
    req: vplan.Request,
    results: Sequence[Any],
    svc: VariantService,
    start: Start,
    cancelled: Callable[[], bool],
) -> tuple[Row, str, float]:
    request = {
        "n": req.n,
        "strategies": list(req.strategies),
        "route_top_k": req.route_top_k,
        "seed": req.seed,
        "mode": req.mode,
    }
    sid = vids.set_id(base, {"board": True}, request)
    t0 = time.monotonic()
    index = svc.build_set(
        be.snapshot(), base, vplan.BOARD, sid, request, req, results, cancelled, left=start.kept
    )
    return index, sid, time.monotonic() - t0


def run_acceptance(
    board: Path,
    plan: Path | None,
    n: int,
    seed: int,
    top_k: int,
    *,
    timing_valid: bool,
    check_det: bool,
    workers: int | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Row:
    before = _sha(board)
    be, fab, t_asm = _load_backend(board, plan)
    snap = be.snapshot()
    rep = be.report()["body"]["summary"]
    base_key = [int(rep["hard"]), float(rep["hard_magnitude"]), float(rep["soft_cost"])]
    pdoc = be.read_plan()
    base: Row = {
        "state_hash": snap.state_hash,
        "plan_hash": None if pdoc is None else str(pdoc.get("plan_hash") or "") or None,
        "intent_hash": intent_hash(snap.intent),
        "fab_hash": fab_hash(snap.fab),
        "kernel_version": str(_native.KERNEL_VERSION),
    }
    req = vplan.Request(n=n, route_top_k=top_k, seed=seed)
    vplan.check_request(req)
    head: Row = {
        "schema": "copperlint/bench-variants@0",
        "board": board.name,
        "plan": str(plan) if plan else "proposed",
        "n": n,
        "seed": seed,
        "route_top_k": top_k,
        "platform": platform.platform(),
        "base_key": base_key,
        "t_asm": t_asm,
    }
    t0 = time.monotonic()
    try:  # the daemon's check before a job starts: one clear refusal instead of a set of failed rows
        start = prepare_scope(snap, pdoc, vplan.BOARD)
    except Refusal as exc:
        refused = {"code": exc.code, "message": exc.message, "seconds": time.monotonic() - t0}
        return {**head, "refused": refused, "board_unchanged": _sha(board) == before, "acceptance": []}
    t_prep = time.monotonic() - t0
    w = workers if workers is not None else worker_count(vplan.max_runs(n))
    counts = (w, 1) if check_det and w > 1 else (w,)
    tmp = Path(tempfile.mkdtemp(prefix="cl-variants-"))
    try:
        copy = tmp / "in" / "board.kicad_pcb"  # the board as assembled: what a daemon session's file holds
        copy.parent.mkdir()
        copy.write_bytes(patch_board(be.raw, be.static, be.start, be.placement).encode("utf-8"))
        folders: list[dict[str, bytes]] = []
        index: Row = {}
        t_runs = t_build = 0.0
        computed = 0
        rows_dir = tmp
        timed: list[Row] = []
        for k in counts:  # one build per worker count; the second only for AC3
            root = tmp / f"w{k}"
            svc = VariantService(cast(Any, None), cast(Any, _Session(root, copy, fab)))
            results, done, t_r = _runs(start, base, req, k, cancelled)
            index, sid, t_b = _build(be, base, req, results, svc, start, cancelled)
            folders.append(folder_bytes(root / "variants" / sid))
            timed.append({"workers": k, "computed": done, "t_runs": t_r, "t_build": t_b})
            if k == w:
                t_runs, t_build, rows_dir, computed = t_r, t_b, root / "variants" / sid, done
        det = None if len(folders) == 1 else folders[0] == folders[1]
        variants: list[Row] = []
        failed = [
            {
                "id": r["id"],
                "strategy": r["strategy"],
                "error": json.loads(folders[0][f"{r['id']}.json"]).get("error"),
            }
            for r in index["variants"]
            if r["status"] != "ready"
        ]
        coarse_all = True
        for row in index["variants"]:
            if row["status"] != "ready":
                continue
            coarse_all = coarse_all and (rows_dir / f"{row['id']}.route.json").is_file()
            m = row["metrics"]
            variants.append(
                {
                    "rank": row["rank"],
                    "id": row["id"],
                    "strategy": row["strategy"],
                    "seed": row["seed"],
                    "hard": row["score"]["hard"],
                    "hard_mag": row["score"]["hard_mag"],
                    "soft": row["score"]["soft"],
                    "moved": m["moved"],
                    "coarse_open": m["coarse"]["open"],
                    "rank_basis": row["rank_basis"],
                    "route": m["route"],
                }  # fmt: skip
            )
        best = (
            [variants[0]["hard"], variants[0]["hard_mag"], variants[0]["soft"]]
            if variants
            else [10**9, 0.0, 0.0]
        )
        full = sum(1 for v in variants if v["route"] is not None)
        outside = [
            p
            for p in tmp.rglob("*")
            if p.is_file() and p.suffix == ".kicad_pcb" and "variants" not in p.parts
        ]
        data: Row = {
            "det_identical": det,
            "det_files": len(folders[0]),
            "dropped": len(index["dropped"]),
            "board_unchanged": _sha(board) == before,
            "scratch_only": all(p == copy for p in outside),
            "distinct": len(variants),
            "best_key": best,
            "base_key": base_key,
            "coarse_all": coarse_all,
            "full_count": full,
            "route_top_k": top_k,
            "t_asm": t_asm,
            "t_prep": t_prep,
            "t_runs": t_runs,
            "t_build": t_build,
            "computed": computed,
            "workers": w,
            "reference": "reference" in index,
            "timing_valid": timing_valid,
            "cancelled": cancelled(),
        }
        ref = index.get("reference")
        doc: Row = {
            **head,
            "variants": variants,
            "failed": failed,
            "dropped": index["dropped"],
            "kept": index.get("kept", []),
            "reference": None
            if ref is None
            else {
                **{k: ref["score"][k] for k in ("hard", "hard_mag", "soft")},
                "coarse_open": ref["metrics"]["coarse"]["open"],
            },  # fmt: skip
            "passes": timed,
            "measured": data,
            "acceptance": evaluate(data),
        }
        return doc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bench.assembly.variants")
    ap.add_argument("board", type=Path)
    ap.add_argument(
        "--plan", type=Path, default=None, help="an assembly plan file (default: the proposed plan)"
    )
    ap.add_argument("-n", type=int, default=4)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--top-k", type=int, default=2)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--lock", action="store_true", help="take bench.lock so the timings count")
    ap.add_argument("--no-determinism", action="store_true", help="skip the second (1 worker) build")
    ap.add_argument("--workers", type=int, default=None, help="worker processes (default: the daemon's)")
    ap.add_argument("--timeout", type=float, default=TIMEOUT_S, help="seconds before the runs are cancelled")
    a = ap.parse_args(argv)
    stop = threading.Event()
    timer = threading.Timer(a.timeout, stop.set)
    timer.daemon = True
    timer.start()

    def kill() -> None:
        print(f"timed out after {a.timeout:.0f} s and the runs did not stop; exiting", file=sys.stderr)
        terminate_workers()
        os._exit(4)

    hard = threading.Timer(a.timeout + KILL_GRACE_S, kill)
    hard.daemon = True
    hard.start()

    def go(valid: bool) -> Row:
        return run_acceptance(
            a.board, a.plan, a.n, a.seed, a.top_k, timing_valid=valid, check_det=not a.no_determinism,
            workers=a.workers, cancelled=stop.is_set,
        )  # fmt: skip

    if a.lock:
        with bench_lock("va-bench", "variants acceptance", 600.0) as held:
            if not held:
                print("bench.lock is held by someone else", file=sys.stderr)
                return 3
            doc = go(True)
    else:
        doc = go(False)
    a.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    stem = a.out / f"{a.board.stem}-{stamp}"
    stem.with_suffix(".json").write_text(json.dumps(doc, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    timer.cancel()
    hard.cancel()
    text = table(doc)
    if stop.is_set():
        text += f"timed out after {a.timeout:.0f} s: the runs were cancelled, the numbers are partial\n"
    stem.with_suffix(".txt").write_text(text, encoding="utf-8")
    print(text)
    if stop.is_set():
        return 4
    return 0 if all(r["status"] != "fail" for r in doc["acceptance"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
