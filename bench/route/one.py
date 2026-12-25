"""Route one bench board and write its record as JSON (``run.py`` starts this in its own process)."""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from copperlint import _native
from copperlint.copper import CopperModel
from copperlint.io.kicad_file.writer import strip_copper
from copperlint.oracle import freerouting
from copperlint.oracle.dsn import build_dsn
from copperlint.oracle.netclasses import read_net_classes
from copperlint.pipeline import _load_text_and_board  # pyright: ignore[reportPrivateUsage]
from copperlint.routing import route_file
from copperlint.solver.route import RouteOptions

from .boards import BenchBoard, intent_copy, working_copy


def human_routing(board: Path) -> dict[str, Any]:
    """Connections the person's copper closes, and the vias it uses."""
    _, read = _load_text_and_board(board)
    model = CopperModel(read.static, read.placement, read.routing)
    connections = routed = 0
    for net in read.static.nets:
        pads = len(model.net_pads(net.name))
        if pads < 2:
            continue
        connections += pads - 1
        routed += max(pads - len(model.net(net.name).pad_components()), 0)
    vias = len(read.routing.vias)
    return {
        "connections": connections,
        "routed": routed,
        "vias": vias,
        "vias_per_connection": round(vias / routed, 3) if routed else None,
    }


OPEN_BUCKETS = (
    ("no access", "no_access"),
    ("blocked", "blocked"),
    ("depends on a rejected", "blocked"),  # a connection that waits for a blocked one
    ("budget", "budget"),
    ("no drop via", "pour_drop"),
)


def open_bucket(reason: str) -> str:
    """The bench column of one unrouted row's reason (``other`` for a reason not listed here)."""
    for prefix, bucket in OPEN_BUCKETS:
        if reason.startswith(prefix):
            return bucket
    return "other"


def route_record(body: Mapping[str, Any]) -> dict[str, Any]:
    """The numbers of one route@0 body.

    ``opens_by_reason`` counts the unrouted rows of the route (before the pour refill).
    ``pour_open_after_refill`` counts the pour connections the refilled copy still leaves open.
    ``trace_vias`` and ``pour_vias`` split the vias by the net's method (pour vias: drop and stitching vias).
    """
    counts, nets = body["counts"], body["nets"]
    traced = [n for n in nets if n["method"] == "trace"]
    poured = [n for n in nets if n["method"] == "pour"]
    trace_total = sum(n["connections"] for n in traced)
    trace_routed = sum(n["routed_connections"] for n in traced)
    reasons: Counter[str] = Counter(open_bucket(u["reason"]) for n in nets for u in n["unrouted"])
    trace_vias = sum(n["vias"] for n in traced)
    pour_vias = sum(n["vias"] for n in poured)
    segments = counts["tracks"]
    rec: dict[str, Any] = {
        "connections": counts["connections"],
        "routed": counts["routed"],
        "completion_pct": _pct(counts["routed"], counts["connections"]),
        "trace_connections": trace_total,
        "trace_routed": trace_routed,
        "trace_completion_pct": _pct(trace_routed, trace_total),
        "vias": counts["vias"],
        "vias_per_connection": round(counts["vias"] / counts["routed"], 3) if counts["routed"] else None,
        "trace_vias": trace_vias,
        "pour_vias": pour_vias,
        "fanout_vias": counts.get("fanout_vias", 0),
        "signal_vias_per_connection": round(
            (counts["vias"] - counts.get("fanout_vias", 0)) / counts["routed"], 3
        )
        if counts["routed"]
        else None,
        "trace_vias_per_connection": round(trace_vias / trace_routed, 3) if trace_routed else None,
        "pour_open_after_refill": sum(n["connections"] - n["routed_connections"] for n in poured),
        "opens_by_reason": {b: reasons.get(b, 0) for b in (*(k for _, k in OPEN_BUCKETS), "other")},
        "unrouted_reasons": dict(
            sorted(Counter(u["reason"].split(":")[0] for n in nets for u in n["unrouted"]).items())
        ),
        "tracks": segments,
        "length_mm": round(sum(n["length_mm"] for n in nets), 2),
        "zones": counts["zones"],
        "open_nets": [
            f"{n['net']} {n['routed_connections']}/{n['connections']} {n['method']}"
            for n in nets
            if n["routed_connections"] < n["connections"]
        ],
        "stats": dict(body.get("stats", {})),
        "units": dict(body.get("stats", {}).get("units", {})),
        "tombstone_after": body["tombstone"].get("after", []),
        "notes": body.get("notes", []),
    }
    if "drc" in body:
        d = body["drc"]
        rec["drc"] = {
            "clean": d["clean"],
            "worse_types": {t: d["changed_types"][t] for t in d["worse_types"]},
            "on_new_items": dict(sorted(Counter(f["type"] for f in d["findings_on_new_tracks"]).items())),
            "unconnected_after": d["after"].get("unconnected_items", 0),
            "kicad_version": d["kicad_version"],
        }
    if "lint_after" in body:
        rec["lint_before"], rec["lint_after"] = body["lint_before"], body["lint_after"]
    return rec


def _pct(part: int, whole: int) -> float | None:
    return round(100.0 * part / whole, 1) if whole else None


def run_freerouting(board: Path, folder: Path, timeout_s: float) -> dict[str, Any]:
    """The external router on the same input board; ``skipped`` with the reason without Java or the jar."""
    ok, why = freerouting.availability()
    if not ok:
        return {"status": "skipped", "reason": why}
    _, read = _load_text_and_board(board)
    doc = build_dsn(read.static, read.placement, net_classes=read_net_classes(board))
    dsn = folder / f"{board.stem}.dsn"
    dsn.write_text(doc.text, encoding="utf-8")
    return freerouting.run(doc, dsn, folder / f"{board.stem}.ses", timeout_s=timeout_s).as_dict()


def _without_fills(copy: bytes) -> bytes:
    """``copy`` with every ``filled_polygon`` list removed (nothing inside one holds a quoted bracket)."""
    out = bytearray()
    pos = 0
    while (start := copy.find(b"(filled_polygon", pos)) >= 0:
        out += copy[pos:start]
        depth, i = 0, start
        while i < len(copy):
            depth += 1 if copy[i] == 40 else -1 if copy[i] == 41 else 0
            i += 1
            if depth == 0:
                break
        pos = i
    return bytes(out + copy[pos:])


def run(
    spec: BenchBoard,
    folder: Path,
    *,
    repeat: int = 1,
    freerouting_s: float = 300.0,
    lns: bool = False,
    seed: int = 0,
) -> dict[str, Any]:
    board = working_copy(spec, folder)
    text, read = _load_text_and_board(board)
    layers = len(read.static.stackup.copper_layers)
    record: dict[str, Any] = {
        "board": spec.name,
        "set": spec.set,
        "source": spec.board.name,
        "parts": len(read.static.footprints),
        "layers": layers,
        "native": _native.NATIVE is not None,
    }
    if spec.set in ("public", "public-guard"):
        record["human"] = human_routing(board)
        stripped, _ = strip_copper(board.read_bytes().decode("utf-8"), [n.name for n in read.static.nets])
        board.write_bytes(stripped.encode("utf-8"))
    del text
    fab = "jlcpcb_4l_standard" if layers >= 4 else "jlcpcb_2l_standard"
    out = folder / f"{spec.name}.routed.kicad_pcb"
    hashes: list[str] = []
    copies: list[bytes] = []
    walls: list[float] = []
    for _ in range(repeat):
        t0 = time.monotonic()
        outcome = route_file(
            board,
            out,
            options=RouteOptions(lns=lns, seed=seed),
            fab=fab,
            intent=None if spec.intent is None else intent_copy(board),
            verify_drc=True,
            lint_after=True,
            overwrite_copy=True,
        )
        total = time.monotonic() - t0
        hashes.append(outcome.result["envelope"]["body_hash"])
        copies.append(out.read_bytes())
        walls.append(outcome.result["envelope"]["wall_s"])
    record.update(route_record(outcome.result["body"]))
    record["wall_s"] = round(statistics.median(walls), 3)
    record["total_s"] = round(total, 1)
    if repeat > 1:
        record["same_body"] = len(set(hashes)) == 1
        record["same_copy"] = len(set(copies)) == 1
        # KiCad's refill writes the zone fills, so say whether anything else differs too
        record["same_copy_without_fills"] = len({_without_fills(c) for c in copies}) == 1
    record["freerouting"] = run_freerouting(board, folder, freerouting_s)
    return record


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--name", required=True)
    ap.add_argument(
        "--set", required=True, choices=("synthetic", "synthetic4", "public", "public-guard"), dest="set_"
    )
    ap.add_argument("--board", type=Path, required=True)
    ap.add_argument("--project", type=Path)
    ap.add_argument("--intent", type=Path)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--record", type=Path, required=True)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--lns", action="store_true")
    ap.add_argument("--seed", type=int, default=0)
    ns = ap.parse_args()
    spec = BenchBoard(ns.name, ns.set_, ns.board, ns.project, ns.intent)
    record = run(spec, ns.work, repeat=ns.repeat, lns=ns.lns, seed=ns.seed)
    ns.record.write_text(json.dumps(record, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
