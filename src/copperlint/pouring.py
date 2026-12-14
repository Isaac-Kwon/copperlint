"""The I/O side of ground pours (mirrors ``wiring.py``): plan zones and stitching vias, write a separate copy.

``copperlint pour BOARD -o COPY --net GND`` never writes ``BOARD``: the copy (refused when it is the input,
exists without ``--overwrite-copy``, or lies in a private folder of this repository) gets

1. one zone per pour layer, ``copperlint:pour:<net>:<layer>``, on the board outline, and for the ``split``
   policy keepout rule areas ``copperlint:split:*`` (or region zones of a second ground net);
2. a refill by ``kicad-cli`` on copperlint's own temporary copy (never the person's file);
3. stitching vias of the net, ids derived from net and position, then a second refill;

next to a result file in the ``copperlint/pour@0`` shape with the lint of the ground-plane rules before and
after, and the DRC delta against the input refilled the same way. Without ``kicad-cli`` (or with
``--no-refill``) the zones are written unfilled, stitching is skipped and the result says so. ``--replace``
first removes what an earlier run wrote (zones and rule areas by name, vias whose id recomputes from their
own net and position); without it an existing ``copperlint:pour:*`` zone is refused.

``copperlint refill BOARD -o COPY`` only refills the zones of a copy. ``copperlint wire ... --refill`` refills
the wired copy.

Where the numbers come from
* zone clearance: the net's clearance as ``wire`` reads it (net class, fab profile, design rules);
* zone minimum width: the net class track width when the project sets one, else KiCad's 0.25 mm, never below
  the fab or project minimum track width;
* stitching via: the net class via size and drill, else 0.6 / 0.3 mm, raised to the fab profile's minimums.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from copperlint import __version__
from copperlint.core.model import BoardStatic
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.io.kicad_file.kicad_cli import KicadCli, KicadCliError, minimal_project_json
from copperlint.io.kicad_file.reader import ReadResult, parse_board
from copperlint.io.kicad_file.writer import (
    add_rule_areas,
    add_vias,
    add_zones,
    file_vias,
    named_zones,
    remove_items,
)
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
from copperlint.rules.registry import REGISTRY, RuleSet
from copperlint.rules.report import body_hash
from copperlint.solver.pour import (
    DEFAULT_BRIDGE_MARGIN_NM,
    DEFAULT_FENCE_BAND_NM,
    DEFAULT_MIN_THICKNESS_NM,
    DEFAULT_PITCH_NM,
    DEFAULT_SPLIT_GAP_NM,
    DEFAULT_VIA_DRILL_NM,
    DEFAULT_VIA_SIZE_NM,
    POUR_PREFIX,
    SPLIT_PREFIX,
    PourPlan,
    PourSettings,
    StitchPlan,
    StitchSettings,
    fence_pitch,
    plan_pour,
    plan_stitching,
    stitch_uuid,
)
from copperlint.solver.wire import WireRules
from copperlint.tools.label_miner import parse_project
from copperlint.wiring import (
    _fab_mm,  # pyright: ignore[reportPrivateUsage]
    _project_doc,  # pyright: ignore[reportPrivateUsage]
    build_rules,
    drc_delta,
    text_hash,
)

POUR_SCHEMA: Final = "copperlint/pour@0"
GROUND_RULES: Final = ("ISLAND", "PLANE-FRAG", "STITCH", "EMC-EDGE-STITCH", "GND-POLICY", "RET-PATH")
"""Rules reported before and after; an id that is not registered in this build is listed as such."""
DRC_TIMEOUT_S: Final = 600.0
FILL_SLACK_NM: Final = 10_000
"""KiCad's fill edge lies up to its arc error (5 um by default) beyond the edge clearance: twice that."""

__all__ = [
    "GROUND_RULES",
    "POUR_SCHEMA",
    "PourOutcome",
    "pour_board",
    "refill_board",
    "summary_text",
]


@dataclass(slots=True)
class PourOutcome:
    result: dict[str, Any]
    out: Path
    result_path: Path
    text: str
    plan: PourPlan
    stitch: StitchPlan | None


# --------------------------------------------------------------------------- inputs


def _layers(spec: str, static: BoardStatic) -> tuple[str, ...]:
    copper = static.stackup.copper_layers
    if spec.strip() in ("all", "*"):
        return tuple(copper)
    names = [s.strip() for s in spec.split(",") if s.strip()]
    bad = [n for n in names if n not in copper]
    if bad or not names:
        raise PipelineError(
            f"unknown copper layer(s) {', '.join(bad) or '(none)'}; the board has {', '.join(copper)}"
        )
    return tuple(n for n in copper if n in names)


def _via_rule(project: Mapping[str, Any] | None, net: str, fab: Mapping[str, Any]) -> tuple[int, int, str]:
    """Via size and drill of ``net`` (net class, else the default) raised to the fab minimums."""
    size, drill, source = DEFAULT_VIA_SIZE_NM, DEFAULT_VIA_DRILL_NM, "default"
    if project is not None:
        cfg = parse_project(json.dumps(project))
        ns: Any = project.get("net_settings")
        classes: Any = ns.get("classes") if isinstance(ns, Mapping) else None
        table: dict[str, Mapping[str, Any]] = {}
        for c in classes if isinstance(classes, list) else []:  # pyright: ignore[reportUnknownVariableType]
            if isinstance(c, Mapping) and isinstance(c.get("name"), str):  # pyright: ignore[reportUnknownMemberType]
                table[str(c["name"])] = c  # pyright: ignore[reportUnknownArgumentType]
        for cname in [*cfg.classes_of(net), "Default"]:
            c = table.get(cname)
            d, h = (c.get("via_diameter"), c.get("via_drill")) if c is not None else (None, None)
            if isinstance(d, (int, float)) and isinstance(h, (int, float)) and d > h > 0:
                size, drill, source = mm_to_nm(d), mm_to_nm(h), "netclass"
                break
    drill = max(drill, _fab_mm(fab, "min_via_drill", "min_drill_diameter"))
    size = max(size, _fab_mm(fab, "min_via_diameter"), drill + 2 * _fab_mm(fab, "min_annular_ring_1oz"))
    return size, drill, source


def _min_thickness(rules: WireRules, net: str) -> int:
    r = rules.for_net(net)
    base = r.width if r.source == "netclass" else DEFAULT_MIN_THICKNESS_NM
    return max(base, rules.min_width)


def _our_vias(text: str) -> list[str]:
    """Uuids of the vias whose id recomputes from their own net and position (written by a pour run)."""
    return sorted(
        v.uuid
        for v in file_vias(text)
        if v.net is not None and v.uuid is not None and v.uuid == stitch_uuid(v.net, v.at[0], v.at[1])
    )


# --------------------------------------------------------------------------- lint


def _ruleset(max_freq_mhz: float | None) -> tuple[RuleSet, list[str]]:
    rs = default_ruleset()
    notes: list[str] = []
    if max_freq_mhz is not None and "EMC-EDGE-STITCH" in REGISTRY:
        try:
            rs = rs.with_param_overrides([f"EMC-EDGE-STITCH.max_freq_mhz={max_freq_mhz}"])
        except ValueError as exc:
            notes.append(f"EMC-EDGE-STITCH does not take max_freq_mhz here: {exc}")
    return rs, notes


def _lint_rows(
    text: str,
    read: ReadResult,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    rs: RuleSet,
) -> dict[str, Any]:
    static, placement, routing = read.static, read.placement, read.routing
    facts = _board_provider(text, read, None)(static, placement, routing, intent)
    body = lint(static, placement, routing, intent, fab, rs, facts=facts)["body"]
    s = body["summary"]
    rules: dict[str, Any] = {}
    for rid in GROUND_RULES:
        if rid not in REGISTRY:
            continue
        row = s["by_rule"].get(rid, {})
        rules[rid] = {
            "status": body["ruleset"]["rules"].get(rid, {}).get("status", "missing"),
            "findings": int(row.get("count", 0)),
            "unknowns": sum(1 for u in s["unknowns"] if str(u.get("kind", "")).startswith(rid)),
        }
    return {"hard": s["hard"], "soft_cost": s["soft_cost"], "rules": rules, "state_hash": body["state_hash"]}


# --------------------------------------------------------------------------- result body


def _pt_mm(p: tuple[int, int], origin: tuple[int, int]) -> list[float]:
    return [nm_to_mm(p[0] + origin[0]), nm_to_mm(p[1] + origin[1])]


def _plan_json(plan: PourPlan, origin: tuple[int, int]) -> dict[str, Any]:
    own = dict(plan.region_nets)
    return {
        "zones": [
            {
                "name": z.name,
                "uuid": z.uuid,
                "net": z.net,
                "layer": z.layer,
                "priority": z.priority,
                "kind": z.kind,
                **({"partition": z.partition} if z.partition is not None else {}),
                "points": len(z.outline),
            }
            for z in plan.zones
        ],
        "rule_areas": [
            {
                "name": a.name,
                "uuid": a.uuid,
                "partition": a.partition,
                "layers": list(a.layers),
                "outline_mm": [_pt_mm(p, origin) for p in a.outline],
            }
            for a in plan.areas
        ],
        "partitions": [
            {
                "id": p.id,
                "kind": p.kind,
                "ground_policy": p.ground_policy,
                "region_source": p.region_source,
                "bridges": list(p.bridge_refs),
                **({"own_net": own[p.id]} if p.id in own else {}),
            }
            for p in plan.partitions
        ],
    }


# --------------------------------------------------------------------------- entry points


def _cli() -> tuple[KicadCli | None, str]:
    try:
        return KicadCli(), ""
    except KicadCliError as exc:
        return None, str(exc)


def pour_board(
    board: Path,
    out: Path,
    *,
    nets: Sequence[str],
    layers: str = "F.Cu,B.Cu",
    policy: str = "auto",
    stitch: bool = True,
    pitch_mm: float | None = None,
    edge_fence: bool = False,
    max_freq_mhz: float | None = None,
    fence_band_mm: float | None = None,
    split_gap_mm: float | None = None,
    bridge_margin_mm: float | None = None,
    replace: bool = False,
    refill: bool = True,
    fab: str | Path | None = None,
    intent: Path | Mapping[str, Any] | None = None,
    result_path: Path | None = None,
    overwrite_copy: bool = False,
) -> PourOutcome:
    """Pour ``nets`` into a copy of ``board`` (see the module docstring)."""
    check_output_path(board, out, overwrite_copy)
    if edge_fence and (max_freq_mhz is None or max_freq_mhz <= 0):
        raise PipelineError("--edge-fence needs --max-freq-mhz (the highest frequency on the board)")
    if not nets:
        raise PipelineError("name the ground net to pour with --net")
    _text, read0 = _load_text_and_board(board)
    raw = board.read_bytes().decode("utf-8")
    fab_doc, intent_doc = load_fab(fab), load_intent(intent)
    for n in nets:
        if n not in read0.static.net_index:
            raise PipelineError(f"net {n!r} is not on the board")
    notes: list[str] = []

    # 0. an earlier run's items
    ours_zones = named_zones(raw, POUR_PREFIX)
    ours_areas = named_zones(raw, SPLIT_PREFIX)
    ours_vias = _our_vias(raw)
    replaced = {"zones": 0, "rule_areas": 0, "vias": 0}
    base = raw
    if any(not keep for _, keep in ours_zones) and not replace:
        raise PipelineError(
            "the board already holds copperlint:pour zones; pass --replace to remove them (and the split "
            "areas and stitching vias of that run) first"
        )
    if replace:
        base, replaced = remove_items(
            raw, zone_prefix=POUR_PREFIX, area_prefix=SPLIT_PREFIX, via_uuids=ours_vias
        )
    elif ours_areas or ours_vias:
        notes.append("copperlint:split areas or stitching vias of an earlier run are kept (no --replace)")
    read = parse_board(base) if base is not raw else read0
    static, placement, routing = read.static, read.placement, read.routing
    project = _project_doc(board)
    rules = build_rules(board, base, static, routing, fab_doc, project)
    pour_layers = _layers(layers, static)

    # 1. zones and split areas
    settings = PourSettings(
        tuple(nets),
        pour_layers,
        policy,
        clearance=rules.for_net(nets[0]).clearance,
        min_thickness=max(_min_thickness(rules, n) for n in nets),
        split_gap=mm_to_nm(split_gap_mm) if split_gap_mm is not None else DEFAULT_SPLIT_GAP_NM,
        bridge_margin=mm_to_nm(bridge_margin_mm)
        if bridge_margin_mm is not None
        else DEFAULT_BRIDGE_MARGIN_NM,
        net_clearance={n: rules.for_net(n).clearance for n in nets},
    )
    t0 = time.monotonic()
    try:
        plan = plan_pour(static, placement, routing, intent_doc, settings)
    except ValueError as exc:
        raise PipelineError(str(exc)) from exc
    notes.extend(plan.notes)
    own_nets = {n for _, n in plan.region_nets}
    board_net = next(n for n in nets if n not in own_nets)  # plan_pour checked there is exactly one
    origin = static.origin
    text = add_rule_areas(add_zones(base, plan.zones, origin), plan.areas, origin)
    wall = time.monotonic() - t0

    # 2. refill
    pj = minimal_project_json(project)
    cli, why = _cli() if refill else (None, "--no-refill")
    refill_doc: dict[str, Any] = {"state": "not_refilled", "runs": 0}
    after_drc: dict[str, Any] | None = None
    if cli is not None:
        try:
            text, run = cli.refill_drc(text, project_json=pj, timeout_s=DRC_TIMEOUT_S)
            after_drc = run.report
            refill_doc = {
                "state": "refilled",
                "runs": 1,
                "kicad_version": str(run.report.get("kicad_version", "")),
            }
        except KicadCliError as exc:
            raise PipelineError(str(exc)) from exc
    else:
        refill_doc["reason"] = why
        notes.append(f"zones are written unfilled ({why}): refill the copy in KiCad (press B)")

    # 3. stitching
    via_size, via_drill, via_source = _via_rule(project, board_net, fab_doc)
    pitch = mm_to_nm(pitch_mm) if pitch_mm is not None else DEFAULT_PITCH_NM
    band = mm_to_nm(fence_band_mm) if fence_band_mm is not None else DEFAULT_FENCE_BAND_NM
    fpitch = fence_pitch(round(max_freq_mhz * 1000)) if edge_fence and max_freq_mhz else None
    edge_gap = max(rules.edge_clearance, rules.for_net(board_net).clearance)
    reach = via_size // 2 + rules.for_net(board_net).clearance + rules.margin
    inset = max(band // 2, edge_gap + reach + FILL_SLACK_NM)
    stitch_doc: dict[str, Any] = {
        "state": "off",
        "pitch_mm": nm_to_mm(pitch),
        "via": {"size_mm": nm_to_mm(via_size), "drill_mm": nm_to_mm(via_drill), "source": via_source},
    }
    if fpitch is not None:
        stitch_doc["fence"] = {
            "pitch_mm": nm_to_mm(fpitch),
            "max_freq_mhz": max_freq_mhz,
            "band_mm": nm_to_mm(band),
            "inset_mm": nm_to_mm(inset),
        }
        if inset > band:
            notes.append(
                f"the fence sits {nm_to_mm(inset)} mm inside the edge, beyond the {nm_to_mm(band)} mm band "
                "(edge clearance and via size need it)"
            )
    splan: StitchPlan | None = None
    if not stitch:
        stitch_doc["reason"] = "--no-stitch"
    elif cli is None:
        stitch_doc["state"] = "skipped"
        stitch_doc["reason"] = "zones are not filled"
    else:
        read2 = parse_board(text)
        t1 = time.monotonic()
        splan = plan_stitching(
            read2.static,
            read2.placement,
            read2.routing,
            rules,
            StitchSettings(
                board_net, pour_layers, via_size, via_drill, pitch, fpitch, inset, read2.static.origin
            ),
        )
        wall += time.monotonic() - t1
        text = add_vias(text, splan.vias, read2.static.origin)
        placed = {"grid": splan.kinds.count("grid"), "fence": splan.kinds.count("fence")}
        stitch_doc.update(
            state="placed",
            candidates=dict(sorted(splan.candidates.items())),
            placed=placed,
            rejected=dict(splan.rejected),
        )
        if splan.vias:
            try:
                text, run = cli.refill_drc(text, project_json=pj, timeout_s=DRC_TIMEOUT_S)
            except KicadCliError as exc:
                raise PipelineError(str(exc)) from exc
            after_drc = run.report
            refill_doc["runs"] = 2
        if plan.region_nets:
            notes.append("stitching vias are placed for the board net only")

    # 4. write, lint, DRC
    out.write_bytes(text.encode("utf-8"))
    rs, lint_notes = _ruleset(max_freq_mhz if edge_fence else None)
    notes.extend(lint_notes)
    read_after = parse_board(text)
    lint_doc = {
        "before": _lint_rows(raw, read0, intent_doc, fab_doc, rs),
        "after": _lint_rows(text, read_after, intent_doc, fab_doc, rs),
        "not_registered": [r for r in GROUND_RULES if r not in REGISTRY],
    }
    new_ids = [z.uuid for z in plan.zones] + [a.uuid for a in plan.areas]
    new_ids += [v.uuid for v in (splan.vias if splan else ()) if v.uuid]
    body: dict[str, Any] = {
        "input_hash": text_hash(raw),
        "nets": list(nets),
        "layers": list(pour_layers),
        "policy": {"requested": policy, "used": plan.policy},
        **_plan_json(plan, origin),
        "vias": [
            {"uuid": v.uuid, "xy_mm": _pt_mm(v.at, origin), "kind": k}
            for v, k in zip(splan.vias if splan else (), splan.kinds if splan else (), strict=True)
        ],
        "stitching": stitch_doc,
        "refill": refill_doc,
        "replaced": replaced,
        "rules": {
            "clearance_mm": nm_to_mm(settings.clearance),
            "min_thickness_mm": nm_to_mm(settings.min_thickness),
            "thermal_gap_mm": nm_to_mm(settings.thermal_gap),
            "thermal_bridge_width_mm": nm_to_mm(settings.thermal_bridge),
            "edge_clearance_mm": nm_to_mm(rules.edge_clearance),
            "hole_clearance_mm": nm_to_mm(rules.hole_clearance),
            "split_gap_mm": nm_to_mm(settings.split_gap),
            "bridge_margin_mm": nm_to_mm(settings.bridge_margin),
        },
        "lint": lint_doc,
        "notes": notes,
    }
    if cli is not None and after_drc is not None:
        try:
            # the baseline is the input without an earlier run's items, refilled the same way, so stale
            # fills in the input neither hide nor add findings
            before = cli.refill_drc(base, project_json=pj, timeout_s=DRC_TIMEOUT_S)[1].report
        except KicadCliError as exc:
            raise PipelineError(str(exc)) from exc
        drc = drc_delta(before, after_drc, new_ids)
        drc["kicad_version"] = str(after_drc.get("kicad_version", ""))
        body["drc"] = drc
    doc: dict[str, Any] = {
        "schema": POUR_SCHEMA,
        "envelope": {
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "wall_s": round(wall, 3),
            "tool": {"name": "copperlint", "version": __version__},
            "body_hash": body_hash(body),
        },
        "body": body,
    }
    rp = result_path if result_path is not None else out.with_name(out.name + ".pour.json")
    rp.write_text(json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return PourOutcome(doc, out, rp, text, plan, splan)


def refill_board(board: Path, out: Path, *, overwrite_copy: bool = False) -> str:
    """Write a refilled copy of ``board`` to ``out``; returns the kicad-cli version used."""
    check_output_path(board, out, overwrite_copy)
    _load_text_and_board(board)  # a readable board, or a clear error
    raw = board.read_bytes().decode("utf-8")
    cli, why = _cli()
    if cli is None:
        raise PipelineError(f"cannot refill: {why}")
    try:
        new = cli.refill(raw, project_json=minimal_project_json(_project_doc(board)), timeout_s=DRC_TIMEOUT_S)
        version = cli.version()
    except KicadCliError as exc:
        raise PipelineError(str(exc)) from exc
    out.write_bytes(new.encode("utf-8"))
    return version


def summary_text(doc: Mapping[str, Any]) -> str:
    b = doc["body"]
    st, rf = b["stitching"], b["refill"]
    lines = [
        f"policy {b['policy']['used']} (asked {b['policy']['requested']}); "
        f"{len(b['zones'])} zone(s), {len(b['rule_areas'])} split area(s), {len(b['vias'])} stitching via(s)",
        f"refill: {rf['state']}"
        + (f" with kicad-cli {rf['kicad_version']}" if rf.get("kicad_version") else ""),
        f"stitching: {st['state']}" + (f" ({st['reason']})" if st.get("reason") else ""),
    ]
    if st.get("rejected"):
        lines.append("  candidates rejected: " + ", ".join(f"{k} {v}" for k, v in st["rejected"].items()))
    for z in b["zones"]:
        lines.append(f"  zone {z['name']} (priority {z['priority']})")
    lint_doc = b["lint"]
    for rid, row in lint_doc["after"]["rules"].items():
        before = lint_doc["before"]["rules"].get(rid, {})
        lines.append(
            f"{rid}: {row['status']}, findings {before.get('findings', 0)} -> {row['findings']}, "
            f"unknowns {before.get('unknowns', 0)} -> {row['unknowns']}"
        )
    if lint_doc["not_registered"]:
        lines.append("not in this build: " + ", ".join(lint_doc["not_registered"]))
    if "drc" in b:
        d = b["drc"]
        lines.append(f"DRC: {'clean' if d['clean'] else 'NEW FINDINGS'}; changed types {d['changed_types']}")
    for n in b["notes"]:
        lines.append(f"note: {n}")
    return "\n".join(lines) + "\n"
