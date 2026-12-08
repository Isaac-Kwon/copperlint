#!/usr/bin/env python3
# ruff: noqa: E501
"""Inject known defects into public boards and measure whether the lint catches them (recall).

For every non-holdout board of fixtures/manifest.toml (fetched or committed) the baseline lint runs once,
each defect generator then edits the in-memory model (the board file is only read) and the lint runs again.
Raw records go to bench/results/local/recall/records.json (git-ignored); recall tables are printed as
markdown. Hold-out boards are never opened.

usage: recall.py [--out DIR] [--only NAME ...] [--kinds KIND ...] [--variants N] [--seed S] [--jobs N]
                 [--render-misses N] [--intent-dir DIR]

--intent-dir: use DIR/<board name>.yaml as the intent of that board (baseline and injections), for the rules
that need approved intent entries (mixed-signal rules); boards without a file run with no intent.
"""

import argparse
import json
import sys
import tomllib
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from copperlint.core.units import nm_to_mm  # noqa: E402
from copperlint.io.kicad_file.reader import load_board  # noqa: E402
from copperlint.pipeline import board_facts, default_ruleset, load_intent  # noqa: E402
from copperlint.tools import defects as D  # noqa: E402


def board_path(name: str, entry: dict) -> Path | None:
    fetched = ROOT / "fixtures" / "fetched" / name / Path(entry["pcb"]).name
    if fetched.is_file():
        return fetched
    committed = ROOT / "fixtures" / "boards" / name
    hits = sorted(committed.glob("*.kicad_pcb")) if committed.is_dir() else []
    return hits[0] if hits else None


def mm(nm: int | None) -> float | None:
    return None if nm is None else nm_to_mm(nm)


def run_board(job: tuple) -> dict:
    name, pcb, kinds, variants, seed, render_n, out_dir, params, intent_file = job
    try:
        read = load_board(Path(pcb))
        facts = board_facts(Path(pcb))
        rs = D.default_run_ruleset(default_ruleset()).with_param_overrides([*D.RUN_PARAMS, *params])
        intent = load_intent(Path(intent_file) if intent_file else None)
        base = D.lint_state(read.static, read.placement, read.routing, intent, facts, rs)
        ctx = D.BoardCtx(
            name, read.static, read.placement, read.routing, intent, facts, base,
            D.Limits.of(rs, intent, read.routing), seed,
        )  # fmt: skip
        ctx.ruleset = rs
        results = D.generate(ctx, kinds, variants)
    except Exception as exc:  # noqa: BLE001 - one bad board must not stop the run
        return {"board": name, "error": f"{type(exc).__name__}: {exc}", "records": []}
    records: list[dict] = []
    rendered = 0
    for r in results:
        rec: dict = {"board": name, "kind": r.kind, "variant": r.variant, "magnitude": r.magnitude}
        if isinstance(r, D.Skip):
            records.append(
                {**rec, "rule": D.RULE_OF_KIND.get(r.kind, "?"), "status": "skipped", "reason": r.reason}
            )
            continue
        try:
            out = D.run_defect(ctx, r, rs)
        except Exception as exc:  # noqa: BLE001
            records.append(
                {
                    **rec,
                    "rule": r.rule,
                    "status": "skipped",
                    "reason": f"lint failed: {type(exc).__name__}: {exc}",
                }
            )
            continue
        local = [c for c in out.cross_talk if c["local"]]
        other = [c for c in out.cross_talk if not c["local"]]
        rec.update(
            {
                "rule": r.rule, "tier": r.tier, "status": "detected" if out.detected else "missed",
                "refs": list(r.refs), "involved": list(r.involved), "factor": r.factor,
                "intended_mm": mm(r.intended_nm) if r.unit == "mm" else (r.intended_nm / 1e12 if r.unit == "mm2" and r.intended_nm else r.intended_nm),
                "limit_mm": mm(r.limit_nm) if r.unit == "mm" else (r.limit_nm / 1e12 if r.unit == "mm2" and r.limit_nm else r.limit_nm),
                "measured": out.measured, "severity": out.severity, "control": D.is_control(r), "reported_limit": out.limit, "unit": r.unit,
                "side_effects": list(r.side_effects), "note": r.note, "detail": out.detail,
                "cross_local": dict(Counter(f"{c['rule']}:{c['change']}" for c in local)),
                "cross_other": dict(Counter(f"{c['rule']}:{c['change']}" for c in other)),
            }
        )  # fmt: skip
        if not out.detected and render_n and rendered < render_n and out_dir:
            rendered += 1
            rec["image"] = _render_miss(ctx, r, out_dir, rs)
        records.append(rec)
    return {"board": name, "error": None, "records": records}


def _render_miss(ctx: D.BoardCtx, d: D.Defect, out_dir: str, rs) -> str | None:
    from copperlint.render.report import marks_from_report
    from copperlint.render.svg import RenderOptions, render_svg

    try:
        body = D.lint_state(d.static, d.placement, d.routing, d.intent, ctx.facts, rs)
        rows = [i for i, fp in enumerate(d.static.footprints) if fp.ref in d.involved or fp.ref in d.refs]
        pts = [(int(d.placement.x[i]), int(d.placement.y[i])) for i in rows]
        m = 6_000_000
        crop = (
            min(p[0] for p in pts) - m,
            min(p[1] for p in pts) - m,
            max(p[0] for p in pts) + m,
            max(p[1] for p in pts) + m,
        )
        svg = render_svg(
            d.static, d.placement, d.routing, marks_from_report(body),
            RenderOptions(highlight=tuple(d.refs), crop=crop, width_px=900),
        )  # fmt: skip
        path = Path(out_dir) / "misses" / f"{ctx.name}-{d.label}.svg".replace("@", "_")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(svg, encoding="utf-8", newline="\n")
        return path.name
    except Exception:  # noqa: BLE001
        return None


def _is_control(r: dict) -> bool:
    return bool(r.get("control")) or str(r["magnitude"]).endswith("control")


def _order_key(r: dict) -> tuple:
    return (r["board"], r["kind"], r["variant"])


def tables(records: list[dict]) -> str:
    live = [r for r in records if not _is_control(r)]
    controls = [r for r in records if _is_control(r) and r["status"] != "skipped"]
    lines = ["## Recall per defect kind and magnitude", ""]
    lines += [
        "| rule | defect | magnitude | detected | missed | skipped | recall |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for row in D.summarise(live):
        rec = "n/a" if row["recall"] is None else f"{row['recall']:.0%}"
        lines.append(
            f"| {row['rule']} | {row['kind']} | {row['magnitude']} | {row['detected']} | {row['missed']} | {row['skipped']} | {rec} |"
        )
    by_rule: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in live:
        if r["status"] in ("detected", "missed"):
            by_rule[r["rule"]][0 if r["status"] == "detected" else 1] += 1
    lines += [
        "",
        "## Recall per rule",
        "",
        "| rule | detected | missed | recall |",
        "| --- | ---: | ---: | ---: |",
    ]
    for rule in sorted(by_rule):
        d, m = by_rule[rule]
        lines.append(f"| {rule} | {d} | {m} | {d / (d + m):.0%} |")
    if controls:
        fired = sum(1 for r in controls if r["status"] == "detected")
        lines += ["", "## Controls (0.9x of the limit: the rule must stay quiet)", ""]
        lines += ["| rule | defect | injections | rule fired | quiet |", "| --- | --- | ---: | ---: | ---: |"]
        agg: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        for r in controls:
            agg[(r["rule"], r["kind"])][0 if r["status"] == "detected" else 1] += 1
        for (rule, kind), (f, q) in sorted(agg.items()):
            lines.append(f"| {rule} | {kind} | {f + q} | {f} | {q} |")
        lines += ["", f"Total: {fired} of {len(controls)} controls fired."]
    lines += ["", "## Severity ordering and size accuracy", ""]
    lines += [
        "| rule | defect | sweeps | severity rises with magnitude | median measured / intended |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    sweeps: dict[tuple, list[dict]] = defaultdict(list)
    for r in live:
        if r["status"] == "detected":
            sweeps[_order_key(r)].append(r)
    by_kind: dict[tuple[str, str], list] = defaultdict(lambda: [0, 0, []])
    for recs in sweeps.values():
        if len(recs) < 2:
            continue
        sev = [x["severity"] for x in recs]
        slot = by_kind[(recs[0]["rule"], recs[0]["kind"])]
        slot[0] += 1
        slot[1] += all(a < b for a, b in zip(sev, sev[1:], strict=False))
    ratios: dict[tuple[str, str], list[float]] = defaultdict(list)
    for r in live:
        if r["status"] != "detected" or not r.get("intended_mm") or r.get("measured") is None:
            continue
        if r["kind"] in ("overlap", "keepout"):  # these report an area; the penetration is the magnitude
            ratios[(r["rule"], r["kind"])].append(r["severity"] / r["intended_mm"])
        elif r["unit"] in ("mm", "mm2"):
            ratios[(r["rule"], r["kind"])].append(r["measured"] / r["intended_mm"])
    for key in sorted(set(by_kind) | set(ratios)):
        n, ok, _ = by_kind.get(key, [0, 0, []])
        rs = sorted(ratios.get(key, []))
        med = f"{rs[len(rs) // 2]:.2f}" if rs else "n/a"
        lines.append(f"| {key[0]} | {key[1]} | {n} | {ok} | {med} |")
    skips: Counter = Counter()
    for r in live:
        if r["status"] == "skipped":
            skips[(r["rule"], r["kind"], r["reason"])] += 1
    lines += [
        "",
        "## Skipped injections",
        "",
        "| rule | defect | reason | count |",
        "| --- | --- | --- | ---: |",
    ]
    for (rule, kind, why), n in sorted(skips.items()):
        lines.append(f"| {rule} | {kind} | {why} | {n} |")
    local: Counter = Counter()
    other: Counter = Counter()
    for r in live:
        local.update(r.get("cross_local", {}))
        other.update(r.get("cross_other", {}))
    lines += ["", "## Cross-talk (violations of any rule created, changed or removed by an injection)", ""]
    lines += ["| rule:change | on a moved part | elsewhere |", "| --- | ---: | ---: |"]
    for k in sorted(set(local) | set(other)):
        lines.append(f"| {k} | {local.get(k, 0)} | {other.get(k, 0)} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "bench" / "results" / "local" / "recall")
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--kinds", nargs="*", default=None)
    ap.add_argument("--variants", type=int, default=2)
    ap.add_argument("--seed", default="0")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument(
        "--render-misses", type=int, default=0, metavar="N", help="render up to N misses per board"
    )
    ap.add_argument(
        "--intent-dir", type=Path, default=None, help="directory of <board name>.yaml intent files"
    )
    ap.add_argument(
        "--param", action="append", default=[], metavar="RULE.name=value", help="rule parameter override"
    )
    ns = ap.parse_args()

    manifest = tomllib.loads((ROOT / "fixtures" / "manifest.toml").read_text(encoding="utf-8"))
    jobs = []
    for entry in manifest["board"]:
        name = entry["name"]
        if entry.get("holdout") or (ns.only and name not in ns.only):
            continue  # hold-out boards are never opened
        pcb = board_path(name, entry)
        if pcb is not None:
            ifile = ns.intent_dir / f"{name}.yaml" if ns.intent_dir else None
            jobs.append(
                (
                    name, str(pcb), ns.kinds, ns.variants, ns.seed, ns.render_misses, str(ns.out), ns.param,
                    str(ifile) if ifile and ifile.is_file() else None,
                )
            )  # fmt: skip
    ns.out.mkdir(parents=True, exist_ok=True)
    records: list[dict] = []
    with ProcessPoolExecutor(max_workers=ns.jobs) as pool:
        for res in pool.map(run_board, jobs):
            if res["error"]:
                print(f"FAILED {res['board']}: {res['error']}", file=sys.stderr)
            else:
                n = Counter(r["status"] for r in res["records"])
                print(f"{res['board']}: {dict(n)}")
            records.extend(res["records"])
    (ns.out / "records.json").write_text(
        json.dumps(records, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    text = tables(records)
    (ns.out / "summary.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
