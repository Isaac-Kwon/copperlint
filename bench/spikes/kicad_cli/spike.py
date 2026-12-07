#!/usr/bin/env python3
"""Probe what kicad-cli can do on one board and print a JSON summary.

Usage: python spike.py <path-to-kicad-cli> <path-to.kicad_pcb>

Everything runs on a temporary copy of the board (and its project file, if
there is one next to it), so the input is never modified. Standard library only.

Checks reproduced:
  1  kicad-cli version, DRC json structure, violation types, exit codes
  2  position export (csv, mm): header, row count, Y sign, decimals, rotation
  5  upgrade (in place, on the copy), svg export, 3D render, export subcommands
  7  wall time of each command
"""

import collections
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time


def run(cmd):
    t0 = time.perf_counter()
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, time.perf_counter() - t0, p.stdout + p.stderr


def parse_footprints(text):
    """Very small reader: ref -> (x, y, angle, layer, attrs) from a .kicad_pcb."""
    out = {}
    for chunk in re.split(r"\n\t\(footprint ", text)[1:]:
        ref = re.search(r'\(property "Reference" "([^"]*)"', chunk)
        at = re.search(r"\n\t\t\(at ([-\d.]+) ([-\d.]+)(?: ([-\d.]+))?\)", chunk)
        layer = re.search(r'\(layer "([^"]*)"\)', chunk)
        attr = re.search(r"\(attr ([^)]*)\)", chunk)
        if ref and at and layer:
            out[ref.group(1)] = (
                float(at.group(1)),
                float(at.group(2)),
                float(at.group(3) or 0),
                layer.group(1),
                attr.group(1) if attr else "",
            )
    return out


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    cli, board = sys.argv[1], os.path.abspath(sys.argv[2])
    work = tempfile.mkdtemp(prefix="copperlint-spike-")
    base = os.path.splitext(os.path.basename(board))[0]
    src = os.path.dirname(board)
    pcb = os.path.join(work, base + ".kicad_pcb")
    shutil.copy(board, pcb)
    for ext in (".kicad_pro", ".kicad_dru"):
        if os.path.exists(os.path.join(src, base + ext)):
            shutil.copy(os.path.join(src, base + ext), os.path.join(work, base + ext))
    S = {"board_bytes": os.path.getsize(board)}

    rc, _, out = run([cli, "version"])
    S["version"] = out.strip()
    rc, _, out = run([cli, "pcb", "export", "--help"])
    m = re.search(r"\{([a-z0-9,]+)\}", out)
    S["pcb_export_subcommands"] = m.group(1).split(",") if m else []
    S["has_specctra_dsn_export"] = any("dsn" in s or "specctra" in s for s in S["pcb_export_subcommands"])

    # 1: DRC
    drc = os.path.join(work, "drc.json")
    rc, secs, out = run([cli, "pcb", "drc", "--format", "json", "--severity-all", "-o", drc, pcb])
    S["drc"] = {"exit": rc, "seconds": round(secs, 2)}
    if os.path.exists(drc):
        d = json.load(open(drc, encoding="utf-8"))
        items = d["violations"] + d["unconnected_items"]
        S["drc"].update(
            {
                "top_level_keys": sorted(d),
                "schema": d.get("$schema"),
                "units": d.get("coordinate_units"),
                "included_severities": d.get("included_severities"),
                "ignored_checks": [c["key"] for c in d.get("ignored_checks", [])],
                "violations": len(d["violations"]),
                "unconnected": len(d["unconnected_items"]),
                "types": dict(collections.Counter(v["type"] for v in items)),
                "severities": dict(collections.Counter(v["severity"] for v in items)),
                "violation_keys": sorted({k for v in items for k in v}),
                "item_keys": sorted({k for v in items for i in v["items"] for k in i}),
            }
        )
    rc, secs, out = run(
        [
            cli,
            "pcb",
            "drc",
            "--format",
            "json",
            "--exit-code-violations",
            "-o",
            os.path.join(work, "drc2.json"),
            pcb,
        ]
    )
    S["drc"]["exit_with_exit_code_violations"] = rc
    rc, _, out = run(
        [
            cli,
            "pcb",
            "drc",
            "--format",
            "json",
            "--schematic-parity",
            "-o",
            os.path.join(work, "drc3.json"),
            pcb,
        ]
    )
    S["drc"]["schematic_parity_without_schematic"] = {"exit": rc, "stdout_head": out.strip().splitlines()[:2]}
    rc, _, out = run(
        [
            cli,
            "pcb",
            "drc",
            "--format",
            "json",
            "-o",
            os.path.join(work, "x.json"),
            os.path.join(work, "does-not-exist.kicad_pcb"),
        ]
    )
    S["drc"]["exit_missing_file"] = rc

    # 2: position export
    pos = os.path.join(work, "pos.csv")
    rc, secs, out = run([cli, "pcb", "export", "pos", "--units", "mm", "--format", "csv", "-o", pos, pcb])
    S["pos"] = {"exit": rc, "seconds": round(secs, 2)}
    if os.path.exists(pos):
        rows = list(csv.DictReader(open(pos, encoding="utf-8")))
        fps = parse_footprints(open(pcb, encoding="utf-8").read())
        raw = open(pos, encoding="utf-8").read().splitlines()
        by_ref = {r["Ref"]: r for r in rows}
        flip = sum(1 for r, f in fps.items() if r in by_ref and abs(float(by_ref[r]["PosY"]) + f[1]) < 1e-4)
        same = sum(1 for r, f in fps.items() if r in by_ref and abs(float(by_ref[r]["PosY"]) - f[1]) < 1e-4)
        rot_ok = sum(
            1 for r, f in fps.items() if r in by_ref and abs(float(by_ref[r]["Rot"]) - f[2] % 360) < 1e-3
        )
        S["pos"].update(
            {
                "header": raw[0] if raw else None,
                "first_row": raw[1] if len(raw) > 1 else None,
                "rows": len(rows),
                "footprints_in_board": len(fps),
                "y_negated": flip,
                "y_same": same,
                "rotation_equals_file_angle_mod_360": rot_ok,
                "sides": dict(collections.Counter(r["Side"] for r in rows)),
                "excluded": sorted((r, fps[r][4]) for r in fps if r not in by_ref)[:20],
            }
        )

    # 5: upgrade (in place on the copy), svg, render
    rc, secs, out = run([cli, "pcb", "upgrade", pcb])
    head = open(pcb, encoding="utf-8").read(200)
    v = re.search(r"\(version (\d+)\)", head)
    S["upgrade"] = {
        "exit": rc,
        "seconds": round(secs, 2),
        "message": out.strip(),
        "file_version_after": v.group(1) if v else None,
    }
    svg = os.path.join(work, "o.svg")
    rc, secs, out = run(
        [cli, "pcb", "export", "svg", "--mode-single", "-l", "F.Cu,Edge.Cuts", "-o", svg, pcb]
    )
    S["svg"] = {
        "exit": rc,
        "seconds": round(secs, 2),
        "bytes": os.path.getsize(svg) if os.path.exists(svg) else 0,
    }
    png = os.path.join(work, "r.png")
    rc, secs, out = run([cli, "pcb", "render", "-o", png, pcb])
    S["render"] = {
        "exit": rc,
        "seconds": round(secs, 2),
        "bytes": os.path.getsize(png) if os.path.exists(png) else 0,
    }

    shutil.rmtree(work, ignore_errors=True)
    print(json.dumps(S, indent=2))


if __name__ == "__main__":
    main()
