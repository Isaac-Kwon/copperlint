"""The I/O side of the router (mirrors ``wiring.py``): route a board into a separate copy.

``copperlint route BOARD -o COPY`` never writes ``BOARD``. It writes at most three files: the copy (refused
when it is the input, exists without ``--overwrite-copy``, or lies in a private folder of this repository),
a result file in the ``copperlint/route@0`` shape, and ``<copy stem>.kicad_dru`` with copperlint's managed
block when some pad joins its pour differently from the zone's default.

The copy gets the pour zones, then the tracks, then the vias; existing copper is never changed. With
``kicad-cli`` the zones are refilled on copperlint's own temporary copy, with the join rules and a canary
rule that proves KiCad read them; a net poured on two or more layers then gets stitching vias and a second
refill, and the connections of every net are counted on the refilled copy. Without ``kicad-cli`` (or with
``--no-refill``) the zones are written unfilled and poured nets are ``poured_unverified``.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from copperlint import __version__, _native
from copperlint.copper import CopperModel
from copperlint.copper.kernels import idist
from copperlint.core.model import BoardStatic, Placement, Routing, Track, Via
from copperlint.core.units import mm_to_nm, nm_to_mm
from copperlint.intent.dru import DruError, find_block, merge_block, remove_block, wrap_block
from copperlint.intent.entries import content_hash
from copperlint.io.kicad_file.kicad_cli import KicadCli, KicadCliError, minimal_project_json
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import add_tracks, add_vias, add_zones, named_zones
from copperlint.pipeline import (
    PipelineError,
    _board_provider,  # pyright: ignore[reportPrivateUsage]
    _load_text_and_board,  # pyright: ignore[reportPrivateUsage]
    default_ruleset,
    load_fab,
    load_intent,
)
from copperlint.placing import check_output_path
from copperlint.pouring import _via_rule  # pyright: ignore[reportPrivateUsage]
from copperlint.rules.engine import lint
from copperlint.rules.report import body_hash
from copperlint.solver.pour import POUR_PREFIX, StitchSettings, plan_stitching
from copperlint.solver.route import RouteOptions, RouteResult, maze, route_board
from copperlint.solver.route.budget import SHARES
from copperlint.solver.route.joins import (
    STARVED,
    TRACE,
    Guard,
    Join,
    JoinPlan,
    plan_joins,
    starved_pads,
    starved_tracks,
    via_joins,
)
from copperlint.solver.route.plan import POUR
from copperlint.solver.route.zones import ZonePlan
from copperlint.solver.wire import WireRules
from copperlint.tools.label_miner import ProjectNets, parse_project
from copperlint.wiring import (
    _project_doc,  # pyright: ignore[reportPrivateUsage]
    build_rules,
    drc_delta,
    text_hash,
)

ROUTE_SCHEMA: Final = "copperlint/route@0"
LINT_RULES: Final = ("ROUTE-OPEN", "ROUTE-VIA", "TOMBSTONE")
"""Counted before and after; an id this build does not register is left out."""
DRC_TIMEOUT_S: Final = 600.0
REPAIR_ROUNDS: Final = 3
"""Heuristic: passes that join the pads a refilled pour left apart."""
FANOUT: Final = "fanout"
"""``joins[].source`` of a pad that reaches its plane by a fanout via."""
NO_RULES: Final = "(version 1)\n"
STAGES: Final = ("negotiate", "legal", "ripup", "retry", "joins")
"""The work-unit stages of one run, in order (``stats.units``)."""


class _Timed:
    """A kicad-cli handle that adds the wall time of every refill / DRC call to ``wall`` (envelope only)."""

    def __init__(self, inner: KicadCli) -> None:
        self.inner = inner
        self.wall = 0.0

    def refill_drc(self, *args: Any, **kwargs: Any) -> Any:
        t = time.monotonic()
        try:
            return self.inner.refill_drc(*args, **kwargs)
        finally:
            self.wall += time.monotonic() - t

    def run_drc(self, *args: Any, **kwargs: Any) -> Any:
        t = time.monotonic()
        try:
            return self.inner.run_drc(*args, **kwargs)
        finally:
            self.wall += time.monotonic() - t


def _stage_units(result: RouteResult) -> dict[str, int]:
    """Units per stage of the kernel call and the retries (stages 1..4), as the kernel reports them."""
    return {n: int(result.units.get(n, 0)) for n in STAGES[:4]}


__all__ = [
    "ROUTE_SCHEMA",
    "RouteOutcome",
    "partition_zones_json",
    "route_file",
    "sim_rows_nm",
    "summary_text",
]


@dataclass(slots=True)
class RouteOutcome:
    result: dict[str, Any]
    out: Path
    result_path: Path
    dru_path: Path | None
    text: str


# --------------------------------------------------------------------------- inputs and files


def _dru_target(board: Path, out: Path) -> Path:
    path = out.with_suffix(".kicad_dru")
    if path.resolve() == board.with_suffix(".kicad_dru").resolve():
        raise PipelineError(
            "the copy would share the input board's .kicad_dru; give the copy another name or folder"
        )
    return path


def _dru_text(path: Path, body: str) -> str | None:
    """The new content of the rules file next to the copy, or None when it is not to be written."""
    existing = path.read_bytes().decode("utf-8") if path.is_file() else None
    try:
        if body:
            return merge_block(existing, wrap_block(body))
        if existing is not None and find_block(existing) is not None:
            return remove_block(existing)  # an earlier run's rules no longer apply
    except DruError as exc:
        raise PipelineError(f"{path.name}: {exc}") from exc
    return None


def _check_result(board: Path, path: Path, others: tuple[Path, ...], overwrite: bool) -> None:
    """The result never replaces the copy, its rules or a file of the input board's project."""
    target = path.resolve()
    if target in tuple(p.resolve() for p in others):
        raise PipelineError("the result file must not be the copy or its rules file")
    name = target.name.casefold()
    project = target.parent == board.resolve().parent and (
        target.stem.casefold() == board.stem.casefold()
        or target.suffix.casefold().startswith(".kicad_")
        or name in ("fp-lib-table", "sym-lib-table")
    )
    if project:
        raise PipelineError(f"the result file must not be a file of the input board's project: {path.name}")
    check_output_path(board, path, overwrite)


def _check_names(static: BoardStatic, options: RouteOptions) -> None:
    missing = [n for n in (*(options.nets or ()), *options.pour) if n != "all" and n not in static.net_index]
    if missing:
        raise PipelineError(f"net(s) not on the board: {', '.join(missing)}")
    copper = static.stackup.copper_layers
    bad = [n for n in (*options.layers, *options.pour_layers) if n not in copper]
    if bad:
        raise PipelineError(f"unknown copper layer(s) {', '.join(bad)}; the board has {', '.join(copper)}")


def _cli() -> KicadCli | None:
    try:
        return KicadCli()
    except KicadCliError:
        return None


def _dangling(report: Mapping[str, Any]) -> set[str]:
    """Uuids of the items KiCad reports as dangling tracks or vias."""
    return {
        str(item.get("uuid", ""))
        for v in report.get("violations") or []
        if v.get("type") in ("via_dangling", "track_dangling")
        for item in v.get("items") or []
    }


def _prune_dangling(
    refill: Callable[[Sequence[Track], Sequence[Via]], tuple[str, Mapping[str, Any]]],
    text: str,
    report: Mapping[str, Any],
    tracks: Sequence[Track],
    vias: Sequence[Via],
) -> tuple[str, Mapping[str, Any], list[Track], list[Via]]:
    """Take out the new ``tracks`` and ``vias`` the refilled board leaves dangling (a drop via the fill does
    not reach, then its stub), refilling after each round. ``refill`` builds and refills the board with the
    items given. Items of the input are never removed."""
    kept_tracks, kept_vias = list(tracks), list(vias)
    while gone := _dangling(report) & {i.uuid for i in (*kept_tracks, *kept_vias) if i.uuid}:
        kept_tracks = [t for t in kept_tracks if t.uuid not in gone]
        kept_vias = [v for v in kept_vias if v.uuid not in gone]
        text, report = refill(kept_tracks, kept_vias)
    return text, report, kept_tracks, kept_vias


def _open_nets(text: str, nets: Sequence[str]) -> tuple[str, ...]:
    """Which of ``nets`` still have pads apart on the board ``text``."""
    now = parse_board(text)
    model = CopperModel(now.static, now.placement, now.routing)
    return tuple(n for n in sorted(nets) if len(model.net(n).pad_components()) > 1)


# --------------------------------------------------------------------------- lint


def _lint_row(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    body = lint(static, placement, routing, intent, fab, default_ruleset(), facts=facts)["body"]
    s = body["summary"]
    row: dict[str, Any] = {"hard": s["hard"], "soft_cost": s["soft_cost"], "state_hash": body["state_hash"]}
    for rid in LINT_RULES:
        if rid in body["ruleset"]["rules"]:
            row[rid] = int(s["by_rule"].get(rid, {}).get("count", 0))
    tomb = [
        {"ref": v["refs"][0], "ratio": v["measured"]}
        for v in body["violations"]
        if str(v.get("rule", "")) == "TOMBSTONE"
    ]
    return row, tomb


def _tombstone_after(
    read: Any,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
    guards: Sequence[Guard],
    guarded: list[dict[str, Any]],
    notes: list[str],
) -> list[dict[str, Any]]:
    """TOMBSTONE alone on the refilled copy (tracks the repair passes added included). A part over the limit
    that the guard did not fix (widen / spokes) is recorded as ``unresolved`` in the guard list."""
    full = default_ruleset()
    only = replace(full, rules=tuple(r for r in full.rules if r.id == "TOMBSTONE"))
    body = lint(read.static, read.placement, read.routing, intent, fab, only, facts=facts)["body"]
    fixed = {g.ref for g in guards if g.action in ("widen", "spokes")}
    out: list[dict[str, Any]] = []
    for v in body["violations"]:
        if str(v.get("rule", "")) != "TOMBSTONE":
            continue
        ref = v["refs"][0]
        out.append({"ref": ref, "ratio": v["measured"]})
        if ref not in fixed:
            guarded[:] = [g for g in guarded if g["ref"] != ref or g["action"] != "none"]
            if not any(g["ref"] == ref for g in guarded):
                guarded.append({"ref": ref, "ratio_pred": v["measured"], "action": "unresolved"})
            notes.append(
                f"{ref}: tombstone ratio {v['measured']:.1f} on the refilled copy, not fixed by the guard"
            )
    return out


MAX_REFS: Final = 16
SIM_RULES: Final = ("MS-DIG-AWAY", "MS-CLK-ADC", "NOISE-3W")
"""The rules that list coupled runs they pass as needing a simulation."""


def _hard_rows(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """The HARD findings alone (their rows), in the lint's order."""
    full = default_ruleset()
    hard = replace(full, rules=tuple(r for r in full.rules if r.tier == "HARD"))
    body = lint(static, placement, routing, intent, fab, hard, facts=facts)["body"]
    return [v for v in body["violations"] if v.get("tier") == "HARD"]


def _needs_sim(
    static: BoardStatic,
    placement: Placement,
    routing: Routing,
    intent: Mapping[str, Any],
    fab: Mapping[str, Any],
    facts: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """The coupled runs of the routed copy that the three band rules pass but do not judge (the lint's
    ``needs_sim`` rows from a lint of those rules alone), lengths in nm. Reporting only."""
    full = default_ruleset()
    only = replace(full, rules=tuple(r for r in full.rules if r.id in SIM_RULES))
    return sim_rows_nm(lint(static, placement, routing, intent, fab, only, facts=facts)["body"])


def sim_rows_nm(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The ``needs_sim`` rows of a lint report body in the route document's shape (lengths in nm)."""
    out: list[dict[str, Any]] = []
    for row in body.get("needs_sim", []):
        item: dict[str, Any] = {
            "id": row["id"],
            "rule": row["rule"],
            "victim": row["victim"],
            "aggressor": row["aggressor"],
        }
        if "link" in row:
            item["link"] = row["link"]
        item.update(
            {
                "layers": list(row["layers"]),
                "coupled_nm": mm_to_nm(row["coupled_mm"]),
                "allow_nm": mm_to_nm(row["allow_mm"]),
                "gap_nm": mm_to_nm(row["gap_mm"]),
                "widths_nm": [mm_to_nm(w) for w in row["widths_mm"]],
                "at_nm": [mm_to_nm(c) for c in row["at_mm"]],
                "reasons": list(row["reasons"]),
            }
        )
        if "records" in row:
            item["records"] = list(row["records"])
        out.append(item)
    return out


def _hard_rises(
    before_rows: Sequence[Mapping[str, Any]],
    after_rows: Sequence[Mapping[str, Any]],
    nets_json: Sequence[Mapping[str, Any]],
    board_nets: Collection[str] | None = None,
) -> list[dict[str, Any]]:
    """The HARD findings of the routed copy that are new or larger than on the input: connections the router
    closed although a HARD rule breaks. Reporting only; sorted by net, rule, finding."""
    was = {str(r["id"]): mm_to_nm(r["magnitude_mm"]) for r in before_rows}
    routed = {str(n["net"]): int(n["routed_connections"]) for n in nets_json if n["routed_connections"] > 0}
    names_on_board = frozenset(board_nets if board_nets is not None else (str(n["net"]) for n in nets_json))
    out: list[dict[str, Any]] = []
    for row in after_rows:
        now = mm_to_nm(row["magnitude_mm"])
        before = was.get(str(row["id"]), 0)
        if str(row["id"]) in was and now <= before:
            continue
        names: list[str | None] = []
        for label in row.get("nets", []):
            # a series chain is labelled ``A+B``: split it as the length rule does (the label is no board
            # net and every part is one), then take each routed part
            parts = str(label).split("+")
            if (
                label in names_on_board
                or "+" not in str(label)
                or not all(p in names_on_board for p in parts)
            ):
                parts = [str(label)]
            for part in parts:
                if part in routed and part not in names:
                    names.append(part)
        for name in names or [None]:
            out.append(
                {
                    "net": name,
                    "rule": str(row["rule"]),
                    "finding": str(row["id"]),
                    "magnitude_nm": now,
                    "rise_nm": now - before,
                    "connections": 0 if name is None else routed[name],
                    "refs": sorted(str(r) for r in row.get("refs", []))[:MAX_REFS],
                }
            )
    out.sort(key=lambda e: (e["net"] or "", e["rule"], e["finding"]))
    return out


# --------------------------------------------------------------------------- result body


def _join_json(j: Join) -> dict[str, Any]:
    d: dict[str, Any] = {"pad": j.pad, "path": j.path, "net": j.net, "join": j.join, "source": j.source}
    if j.spoke_width is not None:
        d["spoke_width_mm"] = nm_to_mm(j.spoke_width)
    if j.gap is not None:
        d["gap_mm"] = nm_to_mm(j.gap)
    return d


def _guard_json(g: Guard) -> dict[str, Any]:
    d: dict[str, Any] = {"ref": g.ref, "ratio_pred": g.ratio_ppm / 1_000_000, "action": g.action}
    if g.width is not None:
        d["width_mm"] = nm_to_mm(g.width)
    return d


def _fanout_joins(joins: Sequence[Join], result: RouteResult) -> list[Join]:
    """Pads that reach their plane by a fanout via say so in their join."""
    if not result.fanout_pads:
        return list(joins)
    kept = {v.uuid for v in result.vias}
    return [
        replace(j, source=FANOUT)
        if j.join == TRACE and result.fanout_pads.get((j.pad, j.path), "") in kept
        else j
        for j in joins
    ]


def _planes_json(result: RouteResult) -> list[dict[str, Any]]:
    return [
        {
            "layer": r.layer,
            "net": r.net,
            "role": r.role,
            "source": r.source,
            "regions": [{"partition": pid, "net": net} for pid, net in r.regions],
        }
        for r in result.planes
    ]


def _nets_json(
    result: RouteResult,
    joined: JoinPlan,
    stitched: Sequence[Via],
    model: CopperModel | None,
    project: Mapping[str, Any] | None,
    notes: list[str],
) -> list[dict[str, Any]]:
    """``model`` is the refilled copy's copper: connections are then counted there."""
    classes = parse_project(json.dumps(project)) if project is not None else ProjectNets()
    out: list[dict[str, Any]] = []
    for n in result.nets:
        tracks = [t for t in joined.tracks if t.net == n.name]
        routed, status = n.routed_connections, n.status
        if model is not None:
            routed = len(model.net_pads(n.name)) - len(model.net(n.name).pad_components())
            routed = max(min(routed, n.connections), 0)
            if routed == n.connections:
                status = "poured" if n.method == POUR else "routed"
            else:
                status = "partial" if routed else "unrouted"
                if not n.unrouted:
                    notes.append(
                        f"net {n.name}: {n.connections - routed} connection(s) open after the refill"
                    )
        layers = {t.layer for t in tracks} | {z.layer for z in joined.zones if z.net == n.name}
        unrouted: list[dict[str, Any]] = []
        closed = model is not None and routed == n.connections  # the refilled pour reached them
        for u in () if closed else n.unrouted:
            row: dict[str, Any] = {
                "from": u.from_pin,
                "to": u.to_pin,
                "reason": u.reason,
                "blockers": list(u.blockers),
            }
            if u.nearest_nm is not None:
                row["nearest_mm"] = nm_to_mm(u.nearest_nm)
            unrouted.append(row)
        out.append(
            {
                "net": n.name,
                "class": next(iter(classes.classes_of(n.name)), "Default"),
                "method": n.method,
                "status": status,
                "connections": n.connections,
                "routed_connections": routed,
                "segments": len(tracks),
                "length_mm": nm_to_mm(sum(idist(t.start, t.end) for t in tracks)),
                "vias": sum(1 for v in (*result.vias, *stitched) if v.net == n.name),
                "layers": sorted(layers),
                "width_mm": nm_to_mm(n.width_nm),
                "unrouted": unrouted,
            }
        )
        if result.planes:
            out[-1]["fanout_vias"] = sum(
                1 for v in result.vias if v.net == n.name and v.uuid in result.fanout_ids
            )
    return out


# --------------------------------------------------------------------------- entry point


def route_file(
    board: Path,
    out: Path,
    *,
    options: RouteOptions | None = None,
    fab: str | Path | None = None,
    intent: Path | Mapping[str, Any] | None = None,
    refill: bool = True,
    verify_drc: bool = False,
    lint_after: bool = False,
    result_path: Path | None = None,
    overwrite_copy: bool = False,
) -> RouteOutcome:
    """Route ``board`` into the copy ``out`` (see the module docstring)."""
    options = options or RouteOptions()
    check_output_path(board, out, overwrite_copy)
    dru_path = _dru_target(board, out)
    rp = result_path if result_path is not None else out.with_name(out.name + ".route.json")
    _check_result(board, rp, (out, dru_path), overwrite_copy)
    _text, read = _load_text_and_board(board)
    raw = board.read_bytes().decode("utf-8")
    static, placement, routing = read.static, read.placement, read.routing
    fab_doc, intent_doc = load_fab(fab), load_intent(intent)
    _check_names(static, options)
    provider = _board_provider(raw, read, None)
    facts = provider(static, placement, routing, intent_doc)
    project = _project_doc(board)
    rules: WireRules = build_rules(board, raw, static, routing, fab_doc, project)
    sizes = {n.name: _via_rule(project, n.name, fab_doc)[:2] for n in static.nets}
    # the via sizes come from the project's net classes; every other option is the caller's
    options = replace(options, vias=sizes, default_via=_via_rule(project, "", fab_doc)[:2])
    ruleset = default_ruleset()

    t0 = time.monotonic()
    native_before = maze.NATIVE_CALLS[0]
    result = route_board(static, placement, routing, intent_doc, fab_doc, facts, rules, options, ruleset)
    pour_nets = frozenset(n.name for n in result.nets if n.method == POUR)
    joined = plan_joins(
        static,
        placement,
        routing,
        intent_doc,
        fab_doc,
        facts,
        rules,
        result.zones,
        result.tracks,
        result.vias,
        pour_nets,
        options.include_proposed,
    )
    wall = time.monotonic() - t0
    stage_units = _stage_units(result)
    joins_units = 0
    repair_relaxed: list[tuple[str, str, str]] = []
    repair_s = 0.0
    budget_units: int = result.costs["budget"]
    # the join loop takes its share (thousandths, default all) of the units the routing stages left
    share = {**SHARES, **options.shares}["joins"]
    joins_cap = (budget_units - sum(stage_units.values())) * share // 1000 if budget_units > 0 else 0
    notes = [*result.notes, *joined.notes]

    # zones an earlier run wrote are reused, not added twice
    present = {name for name, keepout in named_zones(raw, POUR_PREFIX) if not keepout}
    zones = [z for z in joined.zones if z.name not in present]
    for z in zones:
        if any(
            e.name.startswith(POUR_PREFIX) and e.net != z.net and e.priority == 0 and z.layer in e.layers
            for e in routing.zones
        ):
            raise PipelineError(f"{z.layer} already has a copperlint pour of another net; remove it first")
    if len(zones) != len(joined.zones):
        notes.append("copperlint:pour zones already on the board are reused")
    origin = static.origin
    text = add_vias(add_tracks(add_zones(raw, zones, origin), joined.tracks, origin), result.vias, origin)

    dru = _dru_text(dru_path, joined.rules)
    rules_text = dru if dru is not None else NO_RULES
    pj = minimal_project_json(project)
    found = _cli() if refill else None
    cli = _Timed(found) if found is not None else None
    after_drc: dict[str, Any] | None = None
    stitched: list[Via] = []
    stitching: dict[str, Any] | None = None
    if cli is None:
        why = "--no-refill" if not refill else "kicad-cli not found"
        if joined.zones:
            notes.append(f"zones are written unfilled ({why}): refill the copy in KiCad (press B)")
        elif result.planes:
            notes.append(
                f"the planes are the board's own zones and were not refilled ({why}): "
                "refill the copy in KiCad (press B) before checking it"
            )
    else:
        try:
            text, run = cli.refill_drc(text, project_json=pj, timeout_s=DRC_TIMEOUT_S, extra_rules=rules_text)
            after_drc = run.report
            layered: dict[str, list[str]] = {}
            for z in joined.zones:
                layered.setdefault(z.net, []).append(z.layer)
            counts: Counter[str] = Counter()
            for net, layers in sorted(layered.items()):
                if len(layers) < 2:
                    continue
                now = parse_board(text)
                size, drill = sizes[net]
                plan = plan_stitching(
                    now.static,
                    now.placement,
                    now.routing,
                    rules,
                    StitchSettings(net, tuple(layers), size, drill, origin=now.static.origin),
                )
                text = add_vias(text, plan.vias, now.static.origin)
                stitched += plan.vias
                counts["placed"] += len(plan.vias)
                counts["candidates"] += sum(plan.candidates.values())
                counts["rejected"] += sum(plan.rejected.values())
            if counts:
                stitching = {k: counts[k] for k in ("candidates", "placed", "rejected")}
            if stitched:
                text, run = cli.refill_drc(
                    text, project_json=pj, timeout_s=DRC_TIMEOUT_S, extra_rules=rules_text
                )
                after_drc = run.report

            def again(tracks: Sequence[Track], vias: Sequence[Via]) -> tuple[str, Mapping[str, Any]]:
                board_text = add_tracks(add_zones(raw, zones, origin), tracks, origin)
                done, run = cli.refill_drc(
                    add_vias(board_text, vias, origin),
                    project_json=pj,
                    timeout_s=DRC_TIMEOUT_S,
                    extra_rules=rules_text,
                )
                return done, run.report

            text, report, tracks, vias = _prune_dangling(
                again, text, run.report, joined.tracks, (*result.vias, *stitched)
            )
            pruned_vias = len(result.vias) + len(stitched) - len(vias)
            pruned_tracks = len(joined.tracks) - len(tracks)
            # A pour does not reach every pad: tracks of other nets cut it up, and a drop via can land in an
            # island the fill removes. What is still apart after the refill is joined with tracks.
            repaired = 0
            for round_no in range(REPAIR_ROUNDS + 1):
                apart = _open_nets(text, tuple(layered))
                if not apart:
                    break
                if round_no == REPAIR_ROUNDS:
                    notes.append(f"join loop: {', '.join(apart)} still apart after {REPAIR_ROUNDS} rounds")
                    break
                units_left = joins_cap - joins_units if budget_units > 0 else 0
                if budget_units > 0 and units_left <= 0:
                    notes.append("join loop: the unit budget is spent")
                    break
                now = parse_board(text)
                t_more = time.monotonic()
                more = route_board(
                    now.static,
                    now.placement,
                    now.routing,
                    intent_doc,
                    fab_doc,
                    facts,
                    rules,
                    replace(options, nets=apart, exclude_nets=(), trace_only=True, budget=max(units_left, 0)),
                    ruleset,
                )
                repair_s += time.monotonic() - t_more
                joins_units += more.expansions_used
                repair_relaxed += more.relaxed
                had = {t.uuid for t in tracks} | {v.uuid for v in vias}
                new_tracks = [t for t in more.tracks if t.uuid not in had]
                new_vias = [v for v in more.vias if v.uuid not in had]
                if not new_tracks and not new_vias:
                    # the router found nothing: drop a via beside each pad of the smaller pieces instead
                    pieces = [
                        pad
                        for net in apart
                        for comp in sorted(
                            CopperModel(now.static, now.placement, now.routing).net(net).pad_components(),
                            key=lambda c: (-len(c), c),
                        )[1:]
                        for pad in comp
                    ]
                    new_tracks, new_vias, left = via_joins(
                        now.static, now.placement, now.routing, rules, pieces, sizes
                    )
                    if left:
                        notes.append(f"join loop: no via position joins pad(s) {', '.join(left)}")
                    if not new_tracks and not new_vias:
                        notes.append(f"join loop: no track reaches the pads of {', '.join(apart)}")
                        break
                tracks, vias = [*tracks, *new_tracks], [*vias, *new_vias]
                text, report = again(tracks, vias)
                text, report, tracks, vias = _prune_dangling(again, text, report, tracks, vias)
                repaired += 1
            # A pad KiCad leaves with fewer than two spokes gets a track join (source "starved").
            now = parse_board(text)
            starved = starved_pads(
                CopperModel(now.static, now.placement, now.routing), report, now.static.origin, tuple(layered)
            )
            if starved:
                extra, left = starved_tracks(now.static, now.placement, now.routing, rules, starved)
                if extra:
                    tracks = [*tracks, *extra]
                    text, report = again(tracks, vias)
                    text, report, tracks, vias = _prune_dangling(again, text, report, tracks, vias)
                    names = {
                        f"{now.static.footprints[r.fp].ref}.{now.static.footprints[r.fp].pads[r.pad].number}"
                        for r in starved
                    }
                    joined = replace(
                        joined,
                        joins=tuple(
                            replace(j, join=TRACE, source=STARVED, spoke_width=None, gap=None)
                            if j.pad in names and j.pad not in left
                            else j
                            for j in joined.joins
                        ),
                    )
                if left:
                    notes.append(f"starved thermal pad(s) no track reaches: {', '.join(left)}")
            after_drc = dict(report)
            if pruned_vias or pruned_tracks:
                notes.append(
                    f"removed {pruned_vias} dangling via(s) and {pruned_tracks} track(s) after the refill"
                )
            if repaired:
                notes.append("pads the refilled pour left apart were joined with tracks")
            kept = {v.uuid for v in vias}
            stitch_ids = {v.uuid for v in stitched}
            stitched = [v for v in stitched if v.uuid in kept]
            if stitching is not None:
                stitching["placed"] = len(stitched)
            joined = replace(joined, tracks=tuple(tracks))
            result = replace(result, vias=tuple(v for v in vias if v.uuid not in stitch_ids))
        except KicadCliError as exc:
            raise PipelineError(str(exc)) from exc

    read_after = parse_board(text)
    facts_after = _board_provider(text, read_after, None)(
        read_after.static, read_after.placement, read_after.routing, intent_doc
    )
    model = None
    if cli is not None:
        model = CopperModel(read_after.static, read_after.placement, read_after.routing)
    nets = _nets_json(result, joined, stitched, model, project, notes)
    hard_rises = _hard_rises(
        _hard_rows(static, placement, routing, intent_doc, fab_doc, facts),
        _hard_rows(
            read_after.static, read_after.placement, read_after.routing, intent_doc, fab_doc, facts_after
        ),
        nets,
        [n.name for n in static.nets],
    )

    needs_sim = _needs_sim(
        read_after.static, read_after.placement, read_after.routing, intent_doc, fab_doc, facts_after
    )

    out.write_bytes(text.encode("utf-8"))
    if dru is not None:
        dru_path.write_bytes(dru.encode("utf-8"))
        if board.with_suffix(".kicad_dru").is_file():
            notes.append("the input's own .kicad_dru is not copied next to the copy")

    connections = sum(n["connections"] for n in nets)
    routed = sum(n["routed_connections"] for n in nets)
    joined = replace(joined, joins=tuple(_fanout_joins(joined.joins, result)))
    kinds = Counter(j.join for j in joined.joins)
    files = {"copy": out.name, "result": rp.name}
    if dru is not None:
        files["dru"] = dru_path.name
    intent_body = {k: v for k, v in intent_doc.items() if k != "attestations"}
    costs = {k: v for k, v in result.costs.items() if k not in ("iterations", "budget")}
    body: dict[str, Any] = {
        "input_hash": text_hash(raw),
        "intent_hash": content_hash(intent_body),
        "fab": str(fab_doc.get("name", "none")),
        "fab_hash": content_hash(fab_doc),
        "project_hash": text_hash(pj),
        "seed": options.seed,
        "kernel_version": _native.KERNEL_VERSION,
        "reproducible": True,
        "params": {
            "pitch_mm": nm_to_mm(result.pitch_nm),
            "costs": costs,
            "iterations": result.costs["iterations"],
            "budget": result.costs["budget"],
            "units": result.costs["budget"],
            **({"lns": True} if options.lns else {}),
            "classes": [
                {
                    "width_mm": nm_to_mm(c.width),
                    "clearance_mm": nm_to_mm(c.clearance),
                    "via_mm": nm_to_mm(c.via),
                    "drill_mm": nm_to_mm(c.drill),
                }
                for c in result.classes
            ],
        },
        "stats": {
            "iterations_run": result.iterations_run,
            "expansions_used": result.expansions_used,
            "overused_final": result.overused_final,
            "exact_rejects": result.exact_rejects,
            "retries": result.retries,
            "units": {**stage_units, "joins": joins_units},
            **({"lns": dict(result.lns)} if result.lns else {}),
            **(
                {"zone_relaxed": result.zone_relaxed + len(repair_relaxed)}
                if result.partition_zones is not None
                else {}
            ),
        },
        "counts": {
            "nets": len(nets),
            "connections": connections,
            "routed": routed,
            "unrouted": connections - routed,
            "partial_nets": sum(1 for n in nets if n["status"] == "partial"),
            "tracks": len(joined.tracks),
            "vias": len(result.vias) + len(stitched),
            "zones": len(zones),
            "joins": {k: kinds[k] for k in ("thermal", "solid", "trace")},
            "force_closed": len(hard_rises),
            "needs_sim": len(needs_sim),
        },
        "nets": nets,
        "force_closed": hard_rises,
        "needs_sim": needs_sim,
        "joins": [_join_json(j) for j in joined.joins],
        "tombstone": {"guarded": [_guard_json(g) for g in joined.guards]},
        "pours": [{"name": z.name, "net": z.net, "layer": z.layer} for z in joined.zones],
        "files": files,
    }
    if result.planes:
        roles = {r.layer: r.role for r in result.planes}
        for pour in body["pours"]:
            if pour["layer"] in roles:
                pour["role"] = roles[pour["layer"]]
        body["planes"] = _planes_json(result)
        body["counts"]["fanout_vias"] = sum(n["fanout_vias"] for n in nets)
    if result.partition_zones is not None:
        body["partition_zones"] = partition_zones_json(
            result.partition_zones, (*result.relaxed, *repair_relaxed)
        )
    if stitching is not None:
        body["stitching"] = stitching
    if after_drc is not None:
        body["refill"] = {"kicad_version": str(after_drc.get("kicad_version", ""))}

    if verify_drc:
        new = [t.uuid for t in joined.tracks if t.uuid] + [z.uuid for z in zones]
        new += [v.uuid for v in (*result.vias, *stitched) if v.uuid]
        try:
            checker = cli or _Timed(KicadCli())
            if after_drc is not None:
                before = checker.refill_drc(
                    raw, project_json=pj, timeout_s=DRC_TIMEOUT_S, extra_rules=NO_RULES
                )[1].report
                after = after_drc
            else:
                before = checker.run_drc(board, project_json=pj, timeout_s=DRC_TIMEOUT_S).report
                after = checker.run_drc(out, project_json=pj, timeout_s=DRC_TIMEOUT_S, extra_rules=dru).report
        except KicadCliError as exc:
            raise PipelineError(str(exc)) from exc
        body["drc"] = drc_delta(before, after, new)
        body["drc"]["kicad_version"] = str(after.get("kicad_version", ""))
    if cli is not None:
        body["tombstone"]["after"] = _tombstone_after(
            read_after, intent_doc, fab_doc, facts_after, joined.guards, body["tombstone"]["guarded"], notes
        )
    if lint_after:
        body["lint_before"] = _lint_row(static, placement, routing, intent_doc, fab_doc, facts)[0]
        row, _tomb = _lint_row(
            read_after.static, read_after.placement, read_after.routing, intent_doc, fab_doc, facts_after
        )
        body["lint_after"] = row
    body["notes"] = list(dict.fromkeys(notes))

    doc: dict[str, Any] = {
        "schema": ROUTE_SCHEMA,
        "envelope": {
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "wall_s": round(wall + repair_s, 3),
            "wall_split": {
                "route_s": round(wall + repair_s, 3),
                "kicad_s": round(cli.wall if cli is not None else 0.0, 3),
            },
            "tool": {"name": "copperlint", "version": __version__},
            "native": maze.NATIVE_CALLS[0] > native_before,
            "body_hash": body_hash(body),
        },
        "body": body,
    }
    rp.write_text(json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return RouteOutcome(doc, out, rp, dru_path if dru is not None else None, text)


def pitch_from_mm(mm: float | None) -> int:
    """``--pitch`` in nm (0: derived from the rule classes)."""
    if mm is None:
        return 0
    if mm < 0.05:
        raise PipelineError("--pitch is at least 0.05 mm")
    return mm_to_nm(mm)


def forced_count(entries: Sequence[Mapping[str, Any]]) -> int:
    """Connections named by force-closed entries, each net counted once (the entry count when that is 0).
    For the summary text only: every count field (route@0 ``counts.force_closed``, variants@0
    ``route_metrics.force_closed``) counts entries."""
    per_net = {str(e["net"]): int(e["connections"]) for e in entries if e["net"] is not None}
    return sum(per_net.values()) or len(entries)


SIM_SUMMARY_ROWS: Final = 10
_SIM_REASON: Final = {"near_allowance": "near allowance", "sensitive_victim": "sensitive net"}


def sim_line(e: Mapping[str, Any]) -> str:
    """One needs-simulation item of route@0 as a summary line (English, like the rest of the summary)."""
    why = ", ".join(_SIM_REASON.get(str(r), str(r)) for r in e["reasons"])
    return (
        f"{e['victim']} / {e['aggressor']} on {', '.join(e['layers']) or '-'}: "
        f"{nm_to_mm(e['coupled_nm']):.3f} mm coupled, gap {nm_to_mm(e['gap_nm']):.3f} mm, "
        f"allowance {nm_to_mm(e['allow_nm']):.3f} mm ({e['rule']}, {why})"
    )


def partition_zones_json(plan: ZonePlan, relaxed: Sequence[tuple[str, str, str]]) -> dict[str, Any]:
    """route@0 ``body.partition_zones``: the plan's summary, the relaxed connections ``(net, zone, cause)`` in
    commit order, and per net with one of them its counts by cause and, with a yield order, the yield rank,
    factor and rank source that made it a net that may give way or not."""
    per_net: dict[str, Counter[str]] = {}
    for net, _zone, cause in relaxed:
        per_net.setdefault(net, Counter())[cause] += 1
    why = plan.yield_of()
    rows: list[dict[str, Any]] = []
    for net, c in sorted(per_net.items()):
        row: dict[str, Any] = {
            "net": net,
            "relaxed": sum(c.values()),
            "yielded": c["yield"],
            "unzoned": c["unzoned"],
        }
        if net in why:
            rank, factor, source = why[net]
            row.update(rank=rank, factor=factor, source=source)
        rows.append(row)
    return {
        **plan.summary(),
        "relaxed": [{"net": net, "zone": zone, "cause": cause} for net, zone, cause in relaxed],
        "per_net": rows,
    }


def summary_text(doc: Mapping[str, Any]) -> str:
    b = doc["body"]
    c = b["counts"]
    j = c["joins"]
    lines = [
        f"routed {c['routed']} of {c['connections']} connections on {c['nets']} nets "
        f"({c['tracks']} tracks, {c['vias']} vias, {c['zones']} zones)",
        f"pad joins: {j['thermal']} thermal, {j['solid']} solid, {j['trace']} by track",
    ]
    forced = b.get("force_closed", [])
    forced_rows = 0
    if forced:
        n = len(forced)
        block = [
            f"FORCE-CLOSED: {n} {'entry' if n == 1 else 'entries'} on {forced_count(forced)} connection(s) "
            "closed although they break a HARD rule:"
        ]
        for e in forced:
            what = (
                f"breaks {e['rule']}"
                if e["magnitude_nm"] == 0
                else f"{e['rule']} over by {nm_to_mm(e['magnitude_nm']):.3f} mm"
            )
            name = e["net"] or "<no routed net>"
            block.append(f"  {name}: {what} ({e['finding']}); closed anyway, see the lint report")
        lines[1:1] = block
        forced_rows = len(block)
    sims = b.get("needs_sim", [])
    if sims:
        at = 1 + forced_rows
        sim_block = [f"NEEDS SIMULATION: {len(sims)} coupled run(s) the lint passes:"]
        sim_block += [f"  {sim_line(e)}" for e in sims[:SIM_SUMMARY_ROWS]]
        if len(sims) > SIM_SUMMARY_ROWS:
            sim_block.append(f"  ... and {len(sims) - SIM_SUMMARY_ROWS} more (body.needs_sim)")
        lines[at:at] = sim_block
    pz = b.get("partition_zones")
    if pz is not None:
        lines.append(
            f"partition zones ({pz['mode']}): {len(pz['zones'])} zone(s), {pz['walled_pairs']} walled and "
            f"{pz['priced_pairs']} priced net pair(s), {b['stats'].get('zone_relaxed', 0)} connection(s) "
            "routed through a wall"
        )
        for c in pz["cost_only"]:
            lines.append(f"  zone {c['zone']}: net {c['net']} priced, not walled ({c['reason']})")
        why = {"yield": " (it gave way)", "unzoned": " (routed once more without its zones)"}
        for r in pz.get("relaxed", []):
            lines.append(
                f"  zone {r['zone']}: net {r['net']} routed through the wall{why.get(r.get('cause'), '')}"
            )
    for n in b["nets"]:
        if n["status"] not in ("routed", "poured"):
            lines.append(
                f"  {n['net']}: {n['status']}, {n['routed_connections']}/{n['connections']} ({n['method']})"
            )
        for u in n["unrouted"]:
            lines.append(f"    {u['from'] or n['net']} -> {u['to']}: {u['reason']}")
    for g in b["tombstone"]["guarded"]:
        if g["action"] != "none":
            lines.append(
                f"  tombstone guard {g['ref']}: {g['action']} (predicted ratio {g['ratio_pred']:.1f})"
            )
    if "drc" in b:
        d = b["drc"]
        lines.append(f"DRC: {'clean' if d['clean'] else 'NEW FINDINGS'}; changed types {d['changed_types']}")
    if "lint_after" in b:
        for k in ("lint_before", "lint_after"):
            row = b[k]
            found = ", ".join(f"{r} {row[r]}" for r in LINT_RULES if r in row)
            lines.append(f"lint {k[5:]}: HARD {row['hard']}, SOFT cost {row['soft_cost']}; {found}")
    for n in b["notes"]:
        lines.append(f"note: {n}")
    return "\n".join(lines) + "\n"
