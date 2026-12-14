"""The I/O side of local wiring (mirrors ``placing.py``): plan the tracks, write a separate copy.

``copperlint wire BOARD -o COPY --groups ...`` never writes ``BOARD``: the copy gets the new tracks
(refused when it is the input, exists without ``--overwrite-copy``, or lies in a private folder of this
repository), next to a result file in the ``copperlint/wire@0`` shape. Everything else in the copy is
byte-identical to the input.

Where the numbers come from (each net, first hit wins)
* track width: the net class width in the ``.kicad_pro`` beside the board, else the most common width of the
  net's existing tracks, else 0.2 mm (the KiCad default class); never below the fab profile's minimum;
* clearance: the net class clearance, else 0.2 mm; the pair clearance is the larger of the two nets';
* hole clearance, copper to edge clearance: the project's design rules, else 0.25 mm and 0.5 mm (KiCad
  defaults), raised to the fab profile's edge clearance;
* pours: the largest local zone clearance in the file.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from copperlint import __version__
from copperlint.core.model import BoardStatic, Placement, Routing
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.io.kicad_file.kicad_cli import KicadCli, KicadCliError, minimal_project_json
from copperlint.io.kicad_file.writer import add_tracks, zone_clearances
from copperlint.pipeline import (
    PipelineError,
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
    default_ruleset,
    load_fab,
    load_intent,
)
from copperlint.placing import check_output_path
from copperlint.rules.engine import lint
from copperlint.rules.report import body_hash
from copperlint.solver.wire import (
    DEFAULT_CLEARANCE_NM,
    DEFAULT_EDGE_CLEARANCE_NM,
    DEFAULT_HOLE_CLEARANCE_NM,
    DEFAULT_HOLE_TO_HOLE_NM,
    DEFAULT_WIDTH_NM,
    NetRule,
    WireGroup,
    WireRules,
    WiringPlan,
    derive_wire_groups,
    plan_wiring,
)
from copperlint.tools.label_miner import ProjectNets, parse_project

WIRE_SCHEMA: Final = "copperlint/wire@0"
TOPO_RULE: Final = "PROX-DECAP-TOPO"
DRC_TIMEOUT_S: Final = 600.0
RATSNEST: Final = "unconnected_items"
NOT_REFILLED: Final = "zone fills are not refilled"
REFILL_MISSING: Final = "kicad-cli not found"

__all__ = [
    "WIRE_SCHEMA",
    "WireOutcome",
    "build_rules",
    "drc_delta",
    "select_groups",
    "summary_text",
    "wire_board",
]


@dataclass(slots=True)
class WireOutcome:
    result: dict[str, Any]
    out: Path
    result_path: Path
    text: str
    plan: WiringPlan


# --------------------------------------------------------------------------- rules from the project


def _project_doc(board: Path) -> dict[str, Any] | None:
    pro = board.with_suffix(".kicad_pro")
    if not pro.is_file():
        return None
    try:
        doc = json.loads(pro.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _mm(v: Any) -> int | None:
    return mm_to_nm(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _fab_mm(fab: Mapping[str, Any], *keys: str) -> int:
    values = fab.get("values")
    best = 0
    if isinstance(values, Mapping):
        for k in keys:
            entry = values.get(k)
            if isinstance(entry, Mapping) and isinstance(entry.get("hard_min"), (int, float)):
                best = max(best, mm_to_nm(entry["hard_min"]))
    return best


def build_rules(
    board: Path,
    text: str,
    static: BoardStatic,
    routing: Routing,
    fab: Mapping[str, Any],
    project: dict[str, Any] | None = None,
) -> WireRules:
    """Per-net width and clearance, hole / edge clearance and pour clearance for one board."""
    doc = project if project is not None else _project_doc(board)
    nets_cfg = parse_project(json.dumps(doc)) if doc is not None else ProjectNets()
    default_cls = nets_cfg.class_def("Default")
    fab_clear = _fab_mm(fab, "min_clearance_1oz", "min_clearance")
    fab_width = _fab_mm(fab, "min_track_width_1oz", "min_track_width")
    modal: dict[str, Counter[int]] = {}
    for t in routing.tracks:
        if t.net is not None:
            modal.setdefault(t.net, Counter())[t.width] += 1
    default_width = (_mm(default_cls.track_width_mm) if default_cls else None) or DEFAULT_WIDTH_NM
    default_clear = (_mm(default_cls.clearance_mm) if default_cls else None) or DEFAULT_CLEARANCE_NM
    per_net: dict[str, NetRule] = {}
    for n in static.nets:
        width, source = None, "default"
        clear: int | None = None
        for cname in nets_cfg.classes_of(n.name):
            cd = nets_cfg.class_def(cname)
            if cd is None:
                continue
            if width is None and _mm(cd.track_width_mm):
                width, source = _mm(cd.track_width_mm), "netclass"
            if clear is None and _mm(cd.clearance_mm):
                clear = _mm(cd.clearance_mm)
        if width is None and default_cls is not None and _mm(default_cls.track_width_mm):
            width, source = _mm(default_cls.track_width_mm), "netclass"
        if width is None and n.name in modal:
            counts = modal[n.name]
            width, source = max(sorted(counts), key=lambda w: counts[w]), "board"
        per_net[n.name] = NetRule(
            max(width or default_width, fab_width), max(clear or default_clear, fab_clear), source
        )
    ds: Mapping[str, Any] = {}
    if doc is not None:
        board_sec = doc.get("board")
        if isinstance(board_sec, dict):
            d = board_sec.get("design_settings")  # pyright: ignore[reportUnknownVariableType]
            rules_sec = d.get("rules") if isinstance(d, dict) else None  # pyright: ignore[reportUnknownVariableType]
            ds = rules_sec if isinstance(rules_sec, dict) else {}  # pyright: ignore[reportUnknownVariableType]
    hole = max(_mm(ds.get("min_hole_clearance")) or DEFAULT_HOLE_CLEARANCE_NM, 0)
    edge = max(
        _mm(ds.get("min_copper_edge_clearance")) or DEFAULT_EDGE_CLEARANCE_NM,
        _fab_mm(fab, "edge_clearance"),
    )
    min_clear = _mm(ds.get("min_clearance")) or 0
    zone = max(zone_clearances(text), default=0)
    default = NetRule(max(default_width, fab_width), max(default_clear, fab_clear, min_clear))
    nets = {k: NetRule(v.width, max(v.clearance, min_clear), v.source) for k, v in per_net.items()}
    return WireRules(
        default=default,
        nets=nets,
        hole_clearance=hole,
        edge_clearance=edge,
        zone_clearance=zone,
        min_width=max(fab_width, _mm(ds.get("min_track_width")) or 0),
        hole_to_hole=_mm(ds.get("min_hole_to_hole")) or DEFAULT_HOLE_TO_HOLE_NM,
    )


# --------------------------------------------------------------------------- groups


def select_groups(available: Sequence[WireGroup], spec: Sequence[str]) -> tuple[WireGroup, ...]:
    """Groups named in ``spec`` (ids; ``all`` or ``*`` = every group; a trailing ``*`` matches a prefix such
    as ``decap:*``). An id that matches nothing raises ``PipelineError`` naming what exists."""
    if not spec:
        raise PipelineError("no groups selected; pass --groups all or a list of group ids")
    chosen: dict[str, WireGroup] = {}
    for item in spec:
        if item in ("all", "*"):
            chosen.update({g.id: g for g in available})
            continue
        if item.endswith("*"):
            hit = [g for g in available if g.id.startswith(item[:-1])]
        else:
            hit = [g for g in available if g.id == item]
        if not hit:
            known = ", ".join(g.id for g in available) or "(none)"
            raise PipelineError(f"no group matches {item!r}; available: {known}")
        chosen.update({g.id: g for g in hit})
    return tuple(sorted(chosen.values(), key=lambda g: g.id))


# --------------------------------------------------------------------------- DRC


def _drc_items(report: Mapping[str, Any]) -> list[tuple[str, tuple[str, ...]]]:
    out: list[tuple[str, tuple[str, ...]]] = []
    for section in ("violations", "unconnected_items"):
        for v in report.get(section) or []:
            items = tuple(sorted(str(i.get("uuid", "")) for i in v.get("items") or []))
            out.append((str(v.get("type", "")), items))
    return out


def drc_delta(
    before_report: Mapping[str, Any], after_report: Mapping[str, Any], new_uuids: Sequence[str]
) -> dict[str, Any]:
    """DRC result of the copy against the input: counts per check type, and what the new tracks caused.

    ``clean`` is true when no finding other than a remaining ratsnest line (``unconnected_items``: a net
    that still has pads to join) involves a new track, and no check type other than that one has more
    findings than before."""
    new = set(new_uuids)
    b, a = _drc_items(before_report), _drc_items(after_report)
    cb, ca = Counter(t for t, _ in b), Counter(t for t, _ in a)
    on_new = sorted(
        (t, [u for u in items if u in new]) for t, items in a if t != RATSNEST and new.intersection(items)
    )
    types = sorted(set(cb) | set(ca))
    worse = sorted(t for t in types if t != RATSNEST and ca.get(t, 0) > cb.get(t, 0))
    return {
        "before": dict(sorted(cb.items())),
        "after": dict(sorted(ca.items())),
        "changed_types": {t: [cb.get(t, 0), ca.get(t, 0)] for t in types if cb.get(t, 0) != ca.get(t, 0)},
        "findings_on_new_tracks": [{"type": t, "new_items": u} for t, u in on_new],
        "worse_types": worse,
        "clean": not on_new and not worse,
    }


def run_drc_pair(
    board: Path, out: Path, project: dict[str, Any] | None, new_uuids: Sequence[str]
) -> dict[str, Any]:
    """DRC the input and the copy with the same project (net classes kept, every check an error)."""
    pj = minimal_project_json(project)
    cli = KicadCli()
    try:
        before = cli.run_drc(board, project_json=pj, timeout_s=DRC_TIMEOUT_S).report
        after = cli.run_drc(out, project_json=pj, timeout_s=DRC_TIMEOUT_S).report
    except KicadCliError as exc:
        raise PipelineError(str(exc)) from exc
    res = drc_delta(before, after, new_uuids)
    res["kicad_version"] = str(after.get("kicad_version", ""))
    return res


# --------------------------------------------------------------------------- result body


def _lint_rule(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
) -> dict[str, Any]:
    rs = default_ruleset()
    rep = lint(static, placement, routing, intent, fab, rs, facts=facts)
    body = rep["body"]
    s = body["summary"]
    row = s["by_rule"].get(TOPO_RULE, {})
    unknown = sum(1 for u in s["unknowns"] if str(u.get("kind", "")).startswith(TOPO_RULE))
    status = body["ruleset"]["rules"].get(TOPO_RULE, {}).get("status", "missing")
    return {
        "hard": s["hard"],
        "soft_cost": s["soft_cost"],
        "prox_decap_topo": {
            "status": status,
            "findings": row.get("count", 0),
            "instances_checked": row.get("instances_checked", 0),
            "instances_fired": row.get("instances_fired", 0),
            "unknown_unrouted": unknown,
        },
        "state_hash": body["state_hash"],
    }


def _pair_json(p: Any, static_origin: tuple[int, int]) -> dict[str, Any]:
    d: dict[str, Any] = {"group": p.group, "net": p.net, "from": p.a, "to": p.b}
    if p.status == "routed":
        d.update(
            layer=p.layer,
            shape=p.shape,
            width_mm=nm_to_mm(p.width_nm),
            length_mm=nm_to_mm(p.length_nm),
            tracks=[
                {
                    "uuid": t.uuid,
                    "start_mm": [
                        nm_to_mm(t.start[0] + static_origin[0]),
                        nm_to_mm(t.start[1] + static_origin[1]),
                    ],
                    "end_mm": [nm_to_mm(t.end[0] + static_origin[0]), nm_to_mm(t.end[1] + static_origin[1])],
                }
                for t in p.tracks
            ],
        )
    else:
        d["reason"] = p.reason
    return d


def build_body(
    static: BoardStatic,
    plan: WiringPlan,
    groups: Sequence[WireGroup],
    rules: WireRules,
    board_text_hash: str,
) -> dict[str, Any]:
    origin = static.origin
    routed = [p for p in plan.pairs if p.status == "routed"]
    unrouted = [p for p in plan.pairs if p.status == "unrouted"]
    connected = [p for p in plan.pairs if p.status == "connected"]
    per_group: dict[str, dict[str, int]] = {}
    for g in groups:
        per_group[g.id] = {"routed": 0, "unrouted": 0, "connected": 0}
    for p in plan.pairs:
        per_group[p.group][p.status] += 1
    notes: list[str] = []
    if plan.unfilled_zones:
        notes.append(
            f"{plan.unfilled_zones} zone(s) are not filled in the file; their later fill is not checked"
        )
    if plan.tracks:
        notes.append(f"{NOT_REFILLED}: refill the copy in KiCad before manufacturing")
    return {
        "input_hash": board_text_hash,
        "groups": [
            {
                "id": g.id,
                "kind": g.kind,
                "lead": static.footprints[g.lead].ref,
                "members": [static.footprints[m].ref for m in g.members],
                **per_group[g.id],
            }
            for g in groups
        ],
        "counts": {
            "routed": len(routed),
            "unrouted": len(unrouted),
            "connected": len(connected),
            "tracks": len(plan.tracks),
        },
        "routed": [_pair_json(p, origin) for p in routed],
        "unrouted": [_pair_json(p, origin) for p in unrouted],
        "already_connected": [_pair_json(p, origin) for p in connected],
        "rules": {
            "default": {
                "width_mm": nm_to_mm(rules.default.width),
                "clearance_mm": nm_to_mm(rules.default.clearance),
            },
            "hole_clearance_mm": nm_to_mm(rules.hole_clearance),
            "edge_clearance_mm": nm_to_mm(rules.edge_clearance),
            "zone_clearance_mm": nm_to_mm(rules.zone_clearance),
            "margin_mm": nm_to_mm(rules.margin),
            "width_sources": dict(sorted(Counter(r.source for r in rules.nets.values()).items())),
        },
        "notes": notes,
    }


# --------------------------------------------------------------------------- entry point


def wire_board(
    board: Path,
    out: Path,
    *,
    groups: Sequence[str] = ("all",),
    fab: str | Path | None = None,
    intent: Path | Mapping[str, Any] | None = None,
    result_path: Path | None = None,
    overwrite_copy: bool = False,
    lint_after: bool = False,
    verify_drc: bool = False,
    refill: bool = False,
) -> WireOutcome:
    """Wire the selected groups of ``board`` and write the copy ``out`` plus a result file. ``refill``: the
    copy's zones are refilled by kicad-cli (on copperlint's own temporary copy) before it is written."""
    check_output_path(board, out, overwrite_copy)
    text, read = _load_text_and_board(board)
    raw = board.read_bytes().decode("utf-8")
    static, placement, routing = read.static, read.placement, read.routing
    fab_doc, intent_doc = load_fab(fab), load_intent(intent)
    facts = _board_provider(raw, read, None)(static, placement, routing, intent_doc)
    available = derive_wire_groups(static, placement, routing, intent_doc, facts)
    chosen = select_groups(available, groups)
    project = _project_doc(board)
    rules = build_rules(board, raw, static, routing, fab_doc, project)
    t0 = time.monotonic()
    plan = plan_wiring(static, placement, routing, chosen, rules)
    wall = time.monotonic() - t0
    patched = add_tracks(raw, plan.tracks, static.origin)
    body = build_body(static, plan, chosen, rules, text_hash(raw))
    if refill:
        patched = _refill(patched, project, body["notes"])
    if lint_after:
        body["lint_before"] = _lint_rule(static, placement, routing, intent_doc, fab_doc, facts)
        from copperlint.io.kicad_file.reader import parse_board

        read2 = parse_board(patched)
        facts2 = _board_provider(patched, read2, None)(
            read2.static, read2.placement, read2.routing, intent_doc
        )
        body["lint_after"] = _lint_rule(
            read2.static, read2.placement, read2.routing, intent_doc, fab_doc, facts2
        )
    out.write_bytes(patched.encode("utf-8"))
    if verify_drc:
        body["drc"] = run_drc_pair(board, out, project, [t.uuid for t in plan.tracks if t.uuid])
    body = {k: v for k, v in body.items() if v is not None}
    doc: dict[str, Any] = {
        "schema": WIRE_SCHEMA,
        "envelope": {
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "wall_s": round(wall, 3),
            "tool": {"name": "copperlint", "version": __version__},
            "body_hash": body_hash(body),
        },
        "body": body,
    }
    rp = result_path if result_path is not None else out.with_name(out.name + ".wire.json")
    rp.write_text(json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return WireOutcome(doc, out, rp, patched, plan)


def _refill(text: str, project: dict[str, Any] | None, notes: list[str]) -> str:
    """``text`` refilled by kicad-cli; ``notes`` says so (or why not: kicad-cli is missing)."""
    try:
        cli = KicadCli()
    except KicadCliError:
        notes.append(f"{REFILL_MISSING}: the copy is not refilled")
        return text
    try:
        out = cli.refill(text, project_json=minimal_project_json(project), timeout_s=DRC_TIMEOUT_S)
        version = cli.version()
    except KicadCliError as exc:
        raise PipelineError(str(exc)) from exc
    notes[:] = [n for n in notes if not n.startswith(NOT_REFILLED)]
    notes.append(f"refilled with kicad-cli {version}")
    return out


def text_hash(text: str) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def summary_text(doc: Mapping[str, Any]) -> str:
    b = doc["body"]
    c = b["counts"]
    lines = [
        f"routed {c['routed']} pairs ({c['tracks']} tracks), unrouted {c['unrouted']}, "
        f"already connected {c['connected']}"
    ]
    for g in b["groups"]:
        lines.append(
            f"  {g['id']}: routed {g['routed']}, unrouted {g['unrouted']}, connected {g['connected']}"
        )
    for u in b["unrouted"]:
        lines.append(f"  unrouted {u['net']} {u['from']} -> {u['to']}: {u['reason']}")
    if "drc" in b:
        d = b["drc"]
        lines.append(
            f"DRC: {'clean' if d['clean'] else 'NEW FINDINGS'} on the new tracks; "
            f"changed types {d['changed_types']}"
        )
    if "lint_after" in b:
        for k in ("lint_before", "lint_after"):
            t = b[k]["prox_decap_topo"]
            lines.append(
                f"PROX-DECAP-TOPO {k[5:]}: {t['status']}, {t['findings']} findings, "
                f"{t['instances_fired']}/{t['instances_checked']} instances fired, "
                f"{t['unknown_unrouted']} unrouted"
            )
    for n in b["notes"]:
        lines.append(f"note: {n}")
    return "\n".join(lines) + "\n"
