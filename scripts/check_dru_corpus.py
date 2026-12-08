#!/usr/bin/env python3
"""Compile KiCad rules for every fetched corpus board and confirm kicad-cli loads them.

For each board under fixtures/fetched/ (and, with --include-committed, fixtures/boards/): mine a draft intent
(label miner), mark every entry approved (a stand-in for a human's approval, in memory only), compile intent +
a fab profile, run `kicad-cli pcb drc` on a temporary copy with the rules and a canary, and print one row.
Nothing is written next to the boards. Fetched files are untrusted data: parsed, never run.

usage: check_dru_corpus.py [--only NAME ...] [--fab NAME] [--include-committed] [--json FILE]
"""

import argparse
import json
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from copperlint.intent.dru import DruOptions, compile_dru, merge_block  # noqa: E402
from copperlint.intent.entries import LIST_KINDS  # noqa: E402
from copperlint.io.kicad_file.kicad_cli import KicadCli  # noqa: E402
from copperlint.io.kicad_file.reader import load_board  # noqa: E402
from copperlint.pipeline import load_fab  # noqa: E402
from copperlint.tools.dru_cli import check_rules  # noqa: E402
from copperlint.tools.label_miner import mine_board  # noqa: E402


def read_optional(path: Path) -> str | None:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None


def collect(pcb: Path, sch_names: list[str]) -> dict:
    d = pcb.parent
    sch = {p.name: p.read_text(encoding="utf-8", errors="replace") for p in sorted(d.glob("*.kicad_sch"))}
    root = next((n for n in sch_names if n in sch), pcb.with_suffix(".kicad_sch").name)
    return {
        "pro_text": read_optional(pcb.with_suffix(".kicad_pro")),
        "dru_text": read_optional(pcb.with_suffix(".kicad_dru")),
        "sch_texts": sch,
        "root_sch": root if root in sch else None,
    }


def approve_all(doc: dict) -> dict:
    for kind in LIST_KINDS:
        for e in doc.get(kind) or []:
            if isinstance(e, dict):
                e["status"] = "approved"
    for kind in ("board", "decap"):
        if isinstance(doc.get(kind), dict):
            doc[kind]["status"] = "approved"
    return doc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--fab", default="jlcpcb_2l_std@2026-12")
    ap.add_argument("--include-committed", action="store_true")
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args()
    manifest = tomllib.loads((ROOT / "fixtures" / "manifest.toml").read_text(encoding="utf-8"))
    jobs: list[tuple[str, Path, list[str]]] = []
    for e in manifest["board"]:
        pcb = ROOT / "fixtures" / "fetched" / e["name"] / Path(e["pcb"]).name
        jobs.append((e["name"], pcb, [Path(f["path"]).name for f in e["files"] if f["role"] == "sch"]))
    if args.include_committed:
        have = {j[0] for j in jobs if j[1].is_file()}
        for pcb in sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb")):
            if pcb.parent.name not in have:
                jobs.append((pcb.parent.name, pcb, []))
    cli = KicadCli()
    fab = load_fab(args.fab)
    rows = []
    print(f"{'board':34} {'rules':>5} {'skip':>4} {'loaded':>7} {'secs':>5}  rule hits")
    for name, pcb, sch in sorted(jobs):
        if (args.only and name not in args.only) or not pcb.is_file():
            continue
        t0 = time.time()
        try:
            mined = mine_board(name, pcb.read_text(encoding="utf-8"), **collect(pcb, sch))
            intent = approve_all(mined.doc)
            static = load_board(pcb).static
            res = compile_dru(intent, fab, static, DruOptions())
            cr = check_rules(pcb, merge_block(None, res.block), cli=cli)
            row = {
                "board": name,
                "rules": len(res.rules),
                "skipped": len(res.skipped),
                "loaded": cr.loaded,
                "syntax": list(cr.syntax),
                "hits": cr.hits,
                "names": list(res.rule_names),
                "secs": round(time.time() - t0, 1),
            }
        except Exception as exc:  # one bad board must not stop the run
            row = {"board": name, "error": f"{type(exc).__name__}: {exc}"}
        rows.append(row)
        if "error" in row:
            print(f"{name:34} ERROR {row['error'][:100]}")
            continue
        top = ", ".join(f"{k.removeprefix('copperlint_')}={v}" for k, v in sorted(row["hits"].items())[:6])
        print(
            f"{name:34} {row['rules']:>5} {row['skipped']:>4} {str(row['loaded']):>7} {row['secs']:>5}  {top}"
        )
    bad = [r["board"] for r in rows if r.get("loaded") is not True]
    print(f"\n{len(rows)} boards, {len(rows) - len(bad)} loaded, not loaded or error: {bad}")
    if args.json:
        args.json.write_text(json.dumps(rows, indent=1, sort_keys=True), encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
