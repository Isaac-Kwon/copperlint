"""The I/O side of the placer (mirrors ``pipeline.py``): load a board, run the solver, write a separate copy.

``copperlint place BOARD -o COPY`` never writes ``BOARD``: the patched text goes to ``COPY`` (refused when it
is the input, exists without ``--overwrite-copy``, or lies in a ``private`` folder of this repository), next
to a result file in the ``copperlint/place@0`` shape.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from copperlint import __version__
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import nm_to_mm, round_cost
from copperlint.intent.assembly.model import PlanError, validate
from copperlint.intent.assembly.model import loads as load_plan_text
from copperlint.io.kicad_file.writer import lock_footprints, patch_board, split_edge_tabs, strip_copper
from copperlint.part_gap import assembled_gap, spaced
from copperlint.pipeline import (
    ROOT,
    PipelineError,
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
    default_ruleset,
    load_fab,
    load_intent,
)
from copperlint.rules.builtin._edge_tab import tab_points
from copperlint.rules.builtin._intent import approved
from copperlint.rules.engine import lint
from copperlint.rules.report import body_hash
from copperlint.solver.patterns.constraint import pattern_bodies
from copperlint.solver.place import PlaceConfig, PlaceResult, place
from copperlint.solver.place.classify import HardSplit, split_hard
from copperlint.solver.place.explain import Recorder

PLACE_SCHEMA: Final = "copperlint/place@0"
DEFAULT_BUDGET: Final = 2_000_000
DEFAULT_TIME_CAP_S: Final = 120
"""Wall-time cap of a placer job started from MCP or the chat (the config field is unset elsewhere)."""


def choose_mode(movable: int, off_board: int, found_ignored: bool = False) -> tuple[str, str]:
    """``(mode, reason)`` for a placer run that was not given a mode: scratch when the person switched on
    ``found_placement: ignore`` (the positions found carry no intent), or when more than half of the movable
    parts lie outside the board outline, else improve."""
    if found_ignored:
        return "scratch", "found_placement is ignore: the current positions carry no intent"
    if movable > 0 and off_board * 2 > movable:
        return "scratch", f"{off_board} of {movable} movable parts lie outside the board outline"
    return "improve", f"{off_board} of {movable} movable parts lie outside the board outline"


@dataclass(slots=True)
class PlaceOutcome:
    result: dict[str, Any]
    out: Path
    result_path: Path
    moves: bytes
    text: str
    pattern_notes: tuple[str, ...] = ()
    """Why layout pattern entries or parts were not held rigid."""
    warnings: tuple[str, ...] = ()
    """What the person should know about the result; not part of the result file."""


def check_output_path(board: Path, out: Path, overwrite_copy: bool) -> None:
    """Refuse every target that is not a fresh separate copy."""
    b, o = board.resolve(), out.resolve()
    if b == o:
        raise PipelineError("refusing to write the input board; give a separate output path")
    if o.exists() and not overwrite_copy:
        raise PipelineError(f"{out} exists; use --overwrite-copy to replace it")
    for private in (ROOT / "private", ROOT / "docs" / "private"):
        if o == private.resolve() or private.resolve() in o.parents:
            raise PipelineError("refusing to write inside a private folder")


def _pose_json(static: BoardStatic, p: Placement, i: int) -> dict[str, Any]:
    ox, oy = static.origin
    return {
        "x_mm": nm_to_mm(int(p.x[i]) + ox),
        "y_mm": nm_to_mm(int(p.y[i]) + oy),
        "rot_deg": int(p.rot[i]) / 1000,
        "side": "bottom" if int(p.side[i]) else "top",
    }


def _score(report: Mapping[str, Any]) -> dict[str, Any]:
    s = report["body"]["summary"]
    return {"hard": s["hard"], "hard_magnitude": s["hard_magnitude"], "soft_cost": s["soft_cost"]}


def _by_rule(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[dict[str, Any]]:
    b, a = before["body"]["summary"]["by_rule"], after["body"]["summary"]["by_rule"]
    tiers = {r: v["tier"] for r, v in after["body"]["ruleset"]["rules"].items()}
    out: list[dict[str, Any]] = []
    for rule in sorted(set(b) | set(a)):
        rb, ra = b.get(rule, {"count": 0}), a.get(rule, {"count": 0})
        key = "magnitude" if "magnitude" in rb or "magnitude" in ra else "cost"
        vb, va = float(rb.get(key, 0.0)), float(ra.get(key, 0.0))
        delta = round_cost(va - vb)
        worse = (ra["count"], va) > (rb["count"], vb)
        better = (ra["count"], va) < (rb["count"], vb)
        out.append(
            {
                "rule": rule,
                "tier": tiers.get(rule, "SOFT" if key == "cost" else "HARD"),
                "before": {"count": rb["count"], key: vb},
                "after": {"count": ra["count"], key: va},
                "delta": delta,
                "verdict": "worsened" if worse else "improved" if better else "same",
            }
        )
    return out


def _split_json(sp: HardSplit) -> dict[str, Any]:
    def rows(items: tuple[tuple[str, str, tuple[str, ...]], ...]) -> list[dict[str, Any]]:
        return [{"id": i, "rule": r, "refs": list(refs)} for i, r, refs in items]

    return {
        "movable": rows(sp.movable),
        "fixed_only": rows(sp.fixed_only),
        "unattributed": rows(sp.unattributed),
    }


PATTERN_MODES: Final = ("rigid", "off")


def with_pattern_bodies(
    static: BoardStatic,
    placement: Placement,
    intent: Mapping[str, Any],
    config: PlaceConfig,
    patterns: str = "rigid",
) -> tuple[PlaceConfig, tuple[str, ...]]:
    """``config`` with one rigid body for every approved array / mirror entry that is already in shape
    (``patterns="rigid"``), and why entries or parts were left out. A board without approved
    ``layout_patterns`` entries keeps ``config`` itself."""
    if patterns not in PATTERN_MODES:
        raise ValueError(f"patterns must be one of {', '.join(PATTERN_MODES)}")
    if patterns == "off" or not approved(intent, "layout_patterns"):
        return config, ()
    bodies, notes = pattern_bodies(static, placement, intent, config.bodies)
    if bodies:
        config = replace(config, bodies=(*config.bodies, *bodies))
    return config, tuple(notes)


def build_body(
    static: BoardStatic,
    res: PlaceResult,
    config: PlaceConfig,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> dict[str, Any]:
    fps = static.footprints
    moved = [
        {
            "id": fps[i].key,
            "ref": fps[i].ref,
            "from": _pose_json(static, res.start, i),
            "to": _pose_json(static, res.placement, i),
        }
        for i in res.moved
    ]
    frozen = [
        {"id": fps[i].key, "ref": fps[i].ref, "reasons": list(r)}
        for i, r in enumerate(res.constraints.reasons)
        if r
    ]
    groups = [
        {
            "id": g.id,
            "kind": g.kind,
            "lead": fps[g.lead].key,
            "members": [fps[m].key for m in g.members],
            "macro": g.macro,
        }
        for g in res.groups
    ]
    return {
        "config": {**config.as_dict(), "config_hash": config.config_hash()},
        "seed": config.seed,
        "mode": config.mode,
        "start_state_hash": before["body"]["state_hash"],
        "result_state_hash": after["body"]["state_hash"],
        "frozen": frozen,
        "groups": groups,
        "stages": [s.as_dict() for s in res.stages],
        "moved": moved,
        "locked": (
            [{"id": fps[i].key, "ref": fps[i].ref} for i in res.packed] if config.lock_packed_groups else []
        ),
        "unplaceable": [{"id": fps[i].key, "ref": fps[i].ref, "reason": why} for i, why in res.unplaceable],
        "hard_split": {
            "before": _split_json(split_hard(static, res.constraints, before["body"])),
            "after": _split_json(split_hard(static, res.constraints, after["body"])),
        },
        "score_before": _score(before),
        "score_after": _score(after),
        "by_rule": _by_rule(before, after),
        "top_parts": [
            {"id": fps[i].key, "ref": fps[i].ref, "gain": round_cost(-g)} for i, g in res.recorder.top_parts()
        ],
        "proposals": {
            "side_flips": [
                {"id": fps[i].key, "ref": fps[i].ref, "gain": round_cost(g)} for i, g in res.side_proposals
            ]
        },
        "skipped_rules": dict(sorted(res.skipped_rules.items())),
        "routing_rules_worsened": False,
        "deterministic": res.deterministic,
        **({"notes": list(res.notes)} if res.notes else {}),
    }


def _assembled_gap(board: Path) -> tuple[int | None, tuple[str, ...]]:
    """``(gap between parts, warnings)`` from ``copperlint/assembly.yaml`` beside ``board``, where
    ``copperlint assemble`` leaves its plan; no gap without a plan of this board that has placed parts."""
    path = board.parent / "copperlint" / "assembly.yaml"
    if not path.is_file():
        return None, ()
    try:
        doc = load_plan_text(path.read_text(encoding="utf-8"))
        validate(doc)
        return assembled_gap(doc, board), ()
    except (OSError, UnicodeDecodeError, PlanError, ValueError) as exc:
        return None, (f"cannot read {path}, so no gap for tracks is kept between parts: {exc}",)


def place_board(
    board: Path,
    out: Path,
    *,
    fab: str | Path | None = None,
    intent: Path | None = None,
    config: PlaceConfig | None = None,
    result_path: Path | None = None,
    moves_path: Path | None = None,
    overwrite_copy: bool = False,
    keep_routing: bool = False,
    split_edge_tabs_in_copy: bool = False,
    patterns: str = "rigid",
    on_recorder: Callable[[Recorder], None] | None = None,
) -> PlaceOutcome:
    """Place ``board`` and write the patched copy ``out``, the result file and optionally the move log.

    Scratch mode on a routed board moves every part and, in the copy only, removes the tracks, vias and zone
    fills of the nets whose parts moved (the old copper no longer fits the new placement); the result lists
    what was removed. ``keep_routing`` keeps the old copper in the copy and needs ``move_routed``.
    ``split_edge_tabs_in_copy`` cuts the board edge between the ends of every edge tab that sits on it, in the
    copy only, so the tab closes the outline in KiCad; the result lists what was cut (``edge_splits``).
    ``on_recorder`` receives the run's recorder, for progress reports."""
    t_begin = time.monotonic()
    cfg = config or PlaceConfig()
    check_output_path(board, out, overwrite_copy)
    if moves_path is not None and cfg.log_level != "accepted":
        cfg = replace(cfg, log_level="accepted")
    _, read = _load_text_and_board(board)
    raw = board.read_bytes().decode("utf-8")
    static, start, routing = read.static, read.placement, read.routing
    routed = bool(routing.tracks or routing.arcs or routing.vias)
    strip = cfg.mode == "scratch" and routed and not keep_routing
    if strip and not cfg.move_routed:
        cfg = replace(cfg, move_routed=True)
    elif cfg.mode == "scratch" and routed and not cfg.move_routed:
        raise PipelineError("--keep-routing in scratch mode on a routed board needs --move-routed")
    fab_doc, intent_doc = load_fab(fab), load_intent(intent)
    rs = default_ruleset()
    facts = _board_provider(raw, read, None)(static, start, routing, intent_doc)
    cfg, pattern_notes = with_pattern_bodies(static, start, intent_doc, cfg, patterns)
    gap, gap_warnings = _assembled_gap(board)
    t0 = time.monotonic()
    clock = time.monotonic if cfg.time_cap_s is not None else None
    res = place(
        static,
        start,
        routing,
        intent_doc,
        fab_doc,
        rs if gap is None else spaced(rs, gap),  # the search only: both reports keep ``rs``
        facts,
        cfg,
        clock=clock,
        started=t_begin,
        on_recorder=on_recorder,
    )
    wall = time.monotonic() - t0
    before = lint(static, start, routing, intent_doc, fab_doc, rs, facts=facts)
    removed: dict[str, dict[str, int]] = {}
    patched = patch_board(raw, static, start, res.placement)
    if strip:
        nets = sorted({p.net for i in res.moved for p in static.footprints[i].pads if p.net is not None})
        patched, removed = strip_copper(patched, nets)
        routing = _without_nets(routing, set(nets))
    after = lint(static, res.placement, routing, intent_doc, fab_doc, rs, facts=facts)
    body = build_body(static, res, cfg, before, after)
    if gap is not None:
        body["part_gap_mm"] = nm_to_mm(gap)
    body["routing"] = _routing_json(strip, removed)
    body["routing_rules_worsened"] = _routing_worsened(body)
    if split_edge_tabs_in_copy:
        patched, splits = split_edge_tabs(patched, _tab_ends(static, res.placement))
        body["edge_splits"] = [
            {
                "ref": sp.ref,
                "ends_mm": [[nm_to_mm(p[0]), nm_to_mm(p[1])] for p in sp.ends],
                "edge": sp.edge,
                "reason": sp.reason,
            }
            for sp in splits
        ]
    doc: dict[str, Any] = {
        "schema": PLACE_SCHEMA,
        "envelope": {
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "wall_s": round(wall, 3),
            "tool": {"name": "copperlint", "version": __version__},
            "body_hash": body_hash(body),
        },
        "body": body,
    }
    if cfg.lock_packed_groups:
        patched = lock_footprints(patched, [static.footprints[i].fp_uuid for i in res.packed])
    out.write_bytes(patched.encode("utf-8"))
    rp = result_path if result_path is not None else out.with_name(out.name + ".place.json")
    rp.write_text(json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log = res.recorder.move_log_bytes()
    if moves_path is not None:
        moves_path.write_bytes(log)
    warnings = (*gap_warnings, *(_decap_warnings(after["body"]) if cfg.mode == "scratch" else ()))
    return PlaceOutcome(doc, out, rp, log, patched, pattern_notes, warnings)


def _decap_warnings(report_body: Mapping[str, Any]) -> tuple[str, ...]:
    """One warning naming the capacitors PROX-DECAP left out because no supply pin is within its reach."""
    refs = [
        str(ref)
        for u in report_body["summary"]["unknowns"]
        if u["kind"] == "decap_out_of_reach"
        for ref in u.get("refs", ())
    ]
    if not refs:
        return ()
    names = ", ".join(dict.fromkeys(refs))
    return (
        f"PROX-DECAP did not judge {names}: no supply pin within reach. Declare their ICs as PROX-DECAP "
        "targets in the intent (the planner suggests them from the netlist), approve them and place again.",
    )


def _tab_ends(
    static: BoardStatic, placement: Placement
) -> list[tuple[str, tuple[int, int], tuple[int, int]]]:
    """``(ref, end, end)`` of every edge tab at ``placement``, KiCad board coordinates (nm)."""
    ox, oy = static.origin
    out: list[tuple[str, tuple[int, int], tuple[int, int]]] = []
    for i, fp in enumerate(static.footprints):
        pts = tab_points(
            fp, int(placement.x[i]), int(placement.y[i]), int(placement.rot[i]), int(placement.side[i])
        )
        if pts:
            out.append((fp.ref, (pts[0][0] + ox, pts[0][1] + oy), (pts[-1][0] + ox, pts[-1][1] + oy)))
    return out


def _without_nets(routing: Routing, nets: set[str]) -> Routing:
    """``routing`` as the copy reads it after ``strip_copper``: no copper of ``nets``, zone fills emptied."""
    return Routing(
        tuple(t for t in routing.tracks if t.net not in nets),
        tuple(a for a in routing.arcs if a.net not in nets),
        tuple(v for v in routing.vias if v.net not in nets),
        tuple(replace(z, filled=()) if z.net in nets else z for z in routing.zones),
    )


def _routing_json(stripped: bool, removed: Mapping[str, Mapping[str, int]]) -> dict[str, Any]:
    totals = {k: sum(c[k] for c in removed.values()) for k in ("tracks", "vias", "zone_fills")}
    return {
        "stripped": stripped,
        "removed_by_net": {n: dict(c) for n, c in removed.items()},
        "removed": totals,
    }


def _routing_worsened(body: Mapping[str, Any]) -> bool:
    return any(r["verdict"] == "worsened" and r["tier"] == "HARD" for r in body["by_rule"])


def summary_text(doc: Mapping[str, Any]) -> str:
    b = doc["body"]
    s0, s1 = b["score_before"], b["score_after"]
    lines = [
        f"mode {b['mode']}  seed {b['seed']}  moved {len(b['moved'])} parts, {len(b['frozen'])} frozen",
        f"HARD {s0['hard']} -> {s1['hard']}   magnitude {s0['hard_magnitude']} -> {s1['hard_magnitude']} mm"
        f"   SOFT {s0['soft_cost']} -> {s1['soft_cost']}",
    ]
    if "part_gap_mm" in b:
        lines.append(f"assembled board: the search asked for {b['part_gap_mm']} mm between parts")
    sp = b["hard_split"]["after"]
    lines.append(
        f"HARD findings after: {len(sp['movable'])} involving a movable part, "
        f"{len(sp['fixed_only'])} only locked / anchored parts (not the placer's), "
        f"{len(sp['unattributed'])} without a part"
    )
    for f in sp["fixed_only"]:
        lines.append(f"  fixed-only {f['rule']} {' '.join(f['refs'])}")
    for st in b["stages"]:
        lines.append(
            f"  {st['name']:<12} {st['status']:<8} candidates {st['candidates']:>7}"
            f"  accepted {st['accepted']:>5}  {st['stopped']}"
        )
    r = b.get("routing")
    if r and r["stripped"]:
        t = r["removed"]
        lines.append(
            f"  routing removed in the copy ({len(r['removed_by_net'])} nets): {t['tracks']} tracks, "
            f"{t['vias']} vias, {t['zone_fills']} zone fills"
        )
    for note in b.get("notes", ()):
        lines.append(f"  note: {note}")
    for u in b["unplaceable"]:
        lines.append(f"  unplaceable {u['ref']}: {u['reason']}")
    return "\n".join(lines) + "\n"
