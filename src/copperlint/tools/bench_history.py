"""Bench history: one JSON line per placer run, appended to a git-ignored file.

The history answers "did a change make the placer better or worse on the same boards and seeds". Each line
carries what the run depended on (commit, working tree state, platform, Python, lockfile hash, ruleset
version, config hash) and what came out (HARD findings split by owner, soft cost, wall time, candidates).
Lines are appended, never rewritten. Only public boards belong here; the default path lies under
``bench/results/local/`` which is ignored by git.
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

HISTORY_SCHEMA: Final = "copperlint/bench-history@0"
ROOT: Final = Path(__file__).resolve().parents[3]
DEFAULT_PATH: Final = ROOT / "bench" / "results" / "local" / "history.jsonl"
REQUIRED: Final = ("board", "mode", "seed", "hard_movable", "soft", "wall_s")


def _git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], capture_output=True, text=True, check=True, cwd=ROOT
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def lock_hash() -> str:
    lock = ROOT / "uv.lock"
    if not lock.exists():
        return "none"
    return hashlib.sha256(lock.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def provenance(ruleset_version: str = "") -> dict[str, Any]:
    """What a run depended on besides its inputs."""
    return {
        "git": _git("rev-parse", "--short", "HEAD") or "unknown",
        "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "lock": lock_hash(),
        "ruleset": ruleset_version,
    }


def make_entry(
    run: Mapping[str, Any], *, prov: Mapping[str, Any] | None = None, note: str = ""
) -> dict[str, Any]:
    """A history line from one run record (``board``, ``mode``, ``seed``, ``hard_movable``, ``soft``,
    ``wall_s`` are required; anything else the record carries is kept under its own name)."""
    missing = [k for k in REQUIRED if k not in run]
    if missing:
        raise ValueError(f"run record lacks {', '.join(missing)}")
    entry: dict[str, Any] = {"schema": HISTORY_SCHEMA, "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    entry.update(prov if prov is not None else provenance())
    entry.update({k: v for k, v in run.items() if k not in ("kind", "git")})
    if note:
        entry["note"] = note
    return entry


def append(path: Path, entries: Iterable[Mapping[str, Any]]) -> int:
    """Append the entries as JSON lines (created with its folder when missing). Returns the number written."""
    rows = [json.dumps(dict(e), sort_keys=True, ensure_ascii=False) for e in entries]
    if not rows:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(rows) + "\n")
    return len(rows)


def read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{n}: not JSON ({exc.msg})") from exc
        if doc.get("schema") != HISTORY_SCHEMA:
            raise ValueError(f"{path}:{n}: not a {HISTORY_SCHEMA} line")
        out.append(doc)
    return out


def import_runs(raw: Path, *, prov: Mapping[str, Any] | None = None, note: str = "") -> list[dict[str, Any]]:
    """History entries for the ``kind == "run"`` lines of a ``replace_human.py`` output file."""
    entries: list[dict[str, Any]] = []
    for line in raw.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("kind") == "run":
            rec.setdefault("mode", "scratch")
            entries.append(make_entry(rec, prov=prov, note=note))
    return entries


def table(entries: Sequence[Mapping[str, Any]], board: str | None = None, last: int = 10) -> str:
    """The last ``last`` runs (of one board when given), one line each, oldest first."""
    rows = [e for e in entries if board is None or e.get("board") == board][-last:]
    lines = [
        f"{'ts':<20} {'git':<8} {'board':<28} {'var':<8} {'seed':>4} "
        f"{'movable':>7} {'fixed':>5} {'soft':>8} {'wall_s':>7}"
    ]
    for e in rows:
        lines.append(
            f"{e.get('ts', ''):<20} {str(e.get('git', '')):<8} {str(e['board']):<28} "
            f"{str(e.get('variant', '')):<8} {e['seed']:>4} {e['hard_movable']:>7} "
            f"{e.get('hard_fixed_only', 0):>5} {e['soft']:>8.2f} {e['wall_s']:>7.1f}"
        )
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("append", help="append the run lines of a replace_human.py output file")
    a.add_argument("raw", type=Path, nargs="+")
    a.add_argument("--history", type=Path, default=DEFAULT_PATH)
    a.add_argument("--note", default="", help="free text stored with every line (why this run)")
    s = sub.add_parser("show", help="print the last runs")
    s.add_argument("--history", type=Path, default=DEFAULT_PATH)
    s.add_argument("--board")
    s.add_argument("--last", type=int, default=10)
    ns = ap.parse_args(argv)
    if ns.cmd == "append":
        prov = provenance()
        n = sum(append(ns.history, import_runs(r, prov=prov, note=ns.note)) for r in ns.raw)
        print(f"appended {n} runs to {ns.history}")
        return 0
    sys.stdout.write(table(read(ns.history), ns.board, ns.last))
    return 0
