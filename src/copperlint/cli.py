"""Command-line entry point.

Exit codes: 0 clean, 1 HARD violations found, 2 usage or input error.
"""

import argparse
import json
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from copperlint import __version__

if TYPE_CHECKING:
    from copperlint.solver.place.explain import Recorder

EXIT_CLEAN = 0
EXIT_HARD = 1
EXIT_ERROR = 2
SUMMARY_ROWS = 10


def summary_text(report: dict[str, Any], warnings: Sequence[str] = (), notes: Sequence[str] = ()) -> str:
    """Summary-first text: score line, per-rule counts, top findings, gaps."""
    body = report["body"]
    s = body["summary"]
    lines = [
        f"HARD {s['hard']}  (magnitude {s['hard_magnitude']} mm)   SOFT cost {s['soft_cost']}",
        f"state {body['state_hash']}",
    ]
    by_rule = s["by_rule"]
    if by_rule:
        lines.append("")
        lines.append("By rule:")
        for rule_id in sorted(by_rule):
            r = by_rule[rule_id]
            extra = f"magnitude {r['magnitude']} mm" if "magnitude" in r else f"cost {r['cost']}"
            lines.append(f"  {rule_id:<28} {r['count']:>5}  {extra}")
    top = body["violations"][:SUMMARY_ROWS]
    if top:
        lines.append("")
        lines.append(f"Top {len(top)} of {body['page']['total']}:")
        for v in top:
            refs = ",".join(v["refs"])
            lines.append(f"  {v['id']}  {v['tier']:<4} {refs}  {v['hint']}")
    cov = s["coverage"]
    lines.append("")
    lines.append(
        f"Coverage: {cov['checked']}/{cov['catalog_rows']} catalogue rows checked, {cov['manual']} manual"
    )
    unknowns = s["unknowns"]
    if unknowns:
        lines.append(f"Unknowns: {len(unknowns)}")
    m = s["manual"]
    if any(m.values()):
        lines.append(
            f"Manual items: {m['unattested']} unattested, {m['attested']} attested, "
            f"{m['stale']} stale, {m['failed']} failed"
        )
    sims = body.get("needs_sim", [])
    if sims:
        lines.append(f"needs simulation: {len(sims)} coupled run(s) within the allowance (body.needs_sim)")
    for n in notes:
        lines.append(f"note: {n}")
    for w in warnings:
        lines.append(f"warning: {w}")
    return "\n".join(lines) + "\n"


def _cmd_lint(ns: argparse.Namespace) -> int:
    from copperlint.pipeline import PipelineError, lint_board

    try:
        res = lint_board(
            ns.board,
            fab=ns.fab,
            intent=ns.intent,
            drc=ns.drc,
            project_exclusions=not ns.no_project_exclusions,
            params=ns.param,
        )
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    report = res.report
    if ns.output is not None:
        try:
            ns.output.write_text(
                json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            print(f"error: cannot write {ns.output}: {exc}", file=sys.stderr)
            return EXIT_ERROR
    if ns.summary or ns.output is not None:
        sys.stdout.write(summary_text(report, res.warnings, res.notes))
    else:
        json.dump(report, sys.stdout, sort_keys=True, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        for n in res.notes:
            print(f"note: {n}", file=sys.stderr)
        for w in res.warnings:
            print(f"warning: {w}", file=sys.stderr)
    return EXIT_HARD if report["body"]["summary"]["hard"] else EXIT_CLEAN


def _cmd_facts(ns: argparse.Namespace) -> int:
    from copperlint.pipeline import PipelineError, board_facts

    try:
        facts = board_facts(ns.board)
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    json.dump(facts, sys.stdout, sort_keys=True, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return EXIT_CLEAN


class _Progress:
    """Writes where a placer run is to stderr every ``every`` seconds (0: never), from its own thread."""

    def __init__(self, every: float, write: Callable[[str], object] | None = None) -> None:
        self.every = every
        self.write = write
        self.done = threading.Event()
        self.thread: threading.Thread | None = None
        self.progress: Callable[[], dict[str, Any]] | None = None
        self.started = time.monotonic()
        if every > 0:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def watch(self, recorder: "Recorder") -> None:
        self.progress = recorder.progress

    def line(self) -> str:
        p = self.progress() if self.progress else {"stage": "preparing", "stage_index": 0}
        where = f"{p['stage']} ({p['stage_index']}/{p['stages']})" if p["stage_index"] else p["stage"]
        count = f", {p['candidates_used']} candidates" if "candidates_used" in p else ""
        return f"place: {where}{count}, {time.monotonic() - self.started:.0f} s\n"

    def _run(self) -> None:
        while not self.done.wait(self.every):
            (self.write or sys.stderr.write)(self.line())

    def close(self) -> None:
        self.done.set()
        if self.thread is not None:
            self.thread.join()


def _cmd_place(ns: argparse.Namespace) -> int:
    from copperlint.pipeline import PipelineError
    from copperlint.placing import DEFAULT_BUDGET, place_board
    from copperlint.placing import summary_text as place_summary
    from copperlint.solver.place import PlaceConfig

    cfg = PlaceConfig(
        mode=ns.mode,
        seed=ns.seed,
        max_candidates=ns.budget if ns.budget is not None else DEFAULT_BUDGET,
        anneal=ns.anneal,
        move_routed=ns.move_routed,
        lock_packed_groups=ns.lock_packed_groups,
        time_cap_s=ns.time_cap,
    )
    report = _Progress(ns.progress_every)
    try:
        outcome = place_board(
            ns.board,
            ns.out,
            fab=ns.fab,
            intent=ns.intent,
            config=cfg,
            result_path=ns.result,
            moves_path=ns.moves,
            overwrite_copy=ns.overwrite_copy,
            keep_routing=ns.keep_routing,
            split_edge_tabs_in_copy=ns.split_edge_tabs,
            patterns=ns.patterns,
            on_recorder=report.watch,
        )
    except (PipelineError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        report.close()
    sys.stdout.write(place_summary(outcome.result))
    for note in outcome.pattern_notes:
        sys.stdout.write(f"  pattern {note}\n")
    for warning in outcome.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    sys.stdout.write(f"wrote {outcome.out} and {outcome.result_path}\n")
    # findings that involve only locked or anchored parts are not the placer's to fix
    return EXIT_HARD if outcome.result["body"]["hard_split"]["after"]["movable"] else EXIT_CLEAN


def _cmd_wire(ns: argparse.Namespace) -> int:
    from copperlint.pipeline import PipelineError
    from copperlint.wiring import summary_text as wire_summary
    from copperlint.wiring import wire_board

    groups = [g for item in ns.groups for g in item.split(",") if g]
    try:
        outcome = wire_board(
            ns.board,
            ns.out,
            groups=groups,
            fab=ns.fab,
            intent=ns.intent,
            result_path=ns.result,
            overwrite_copy=ns.overwrite_copy,
            lint_after=ns.lint,
            verify_drc=ns.verify_drc,
            refill=ns.refill,
        )
    except (PipelineError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    sys.stdout.write(wire_summary(outcome.result))
    sys.stdout.write(f"wrote {outcome.out} and {outcome.result_path}\n")
    drc = outcome.result["body"].get("drc")
    return EXIT_HARD if drc is not None and not drc["clean"] else EXIT_CLEAN


def _cmd_route(ns: argparse.Namespace) -> int:
    from copperlint.pipeline import PipelineError
    from copperlint.routing import pitch_from_mm, route_file
    from copperlint.routing import summary_text as route_summary
    from copperlint.solver.route import RouteOptions

    def names(items: list[str] | None) -> tuple[str, ...]:
        return tuple(n for item in items or [] for n in item.split(",") if n)

    try:
        options = RouteOptions(
            nets=names(ns.nets) or None,
            pour=names(ns.pour),
            pour_layers=names(ns.pour_layers),
            layers=names(ns.layers),
            include_proposed=ns.include_proposed,
            seed=ns.seed,
            lns=ns.lns,
            budget=ns.budget,
            pitch=pitch_from_mm(ns.pitch),
            zones=ns.zones,
            yield_by_speed=ns.yield_by_speed,
            detour_reference=ns.detour_reference,
        )
        outcome = route_file(
            ns.board,
            ns.out,
            options=options,
            fab=ns.fab,
            intent=ns.intent,
            refill=ns.refill,
            verify_drc=ns.verify_drc,
            lint_after=ns.lint,
            result_path=ns.result,
            overwrite_copy=ns.overwrite_copy,
        )
    except (PipelineError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    sys.stdout.write(route_summary(outcome.result))
    written = [outcome.out, outcome.result_path, *([outcome.dru_path] if outcome.dru_path else [])]
    sys.stdout.write(f"wrote {', '.join(str(p) for p in written)}\n")
    drc = outcome.result["body"].get("drc")
    return EXIT_HARD if drc is not None and not drc["clean"] else EXIT_CLEAN


def _cmd_refill(ns: argparse.Namespace) -> int:
    from copperlint.pipeline import PipelineError
    from copperlint.pouring import refill_board

    try:
        version = refill_board(ns.board, ns.out, overwrite_copy=ns.overwrite_copy)
    except (PipelineError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    sys.stdout.write(f"refilled with kicad-cli {version}; wrote {ns.out}\n")
    return EXIT_CLEAN


def _cmd_pour(ns: argparse.Namespace) -> int:
    from copperlint.pipeline import PipelineError
    from copperlint.pouring import pour_board
    from copperlint.pouring import summary_text as pour_summary

    nets = [n for item in ns.net for n in item.split(",") if n]
    try:
        outcome = pour_board(
            ns.board,
            ns.out,
            nets=nets,
            layers=ns.layers,
            policy=ns.policy,
            stitch=not ns.no_stitch,
            pitch_mm=ns.stitch_pitch_mm,
            edge_fence=ns.edge_fence,
            max_freq_mhz=ns.max_freq_mhz,
            fence_band_mm=ns.fence_band_mm,
            split_gap_mm=ns.split_gap_mm,
            bridge_margin_mm=ns.bridge_margin_mm,
            replace=ns.replace,
            refill=not ns.no_refill,
            fab=ns.fab,
            intent=ns.intent,
            result_path=ns.result,
            overwrite_copy=ns.overwrite_copy,
        )
    except (PipelineError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    sys.stdout.write(pour_summary(outcome.result))
    sys.stdout.write(f"wrote {outcome.out} and {outcome.result_path}\n")
    drc = outcome.result["body"].get("drc")
    return EXIT_HARD if drc is not None and not drc["clean"] else EXIT_CLEAN


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # argparse exits 2 by default; keep that, say it plainly
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        raise SystemExit(EXIT_ERROR)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(f"copperlint {__version__}")
        return 0
    parser = _Parser(prog="copperlint")
    sub = parser.add_subparsers(dest="command", required=True)
    v = sub.add_parser("view", help="open a lint report in the copperlint window (through the daemon)")
    v.add_argument("report", type=Path)
    v.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)  # removed: see view()
    lt = sub.add_parser("lint", help="lint a .kicad_pcb file")
    lt.add_argument("board", type=Path)
    lt.add_argument("--fab", help="fab profile name (from fab_profiles/) or path to a profile file")
    lt.add_argument("--intent", type=Path, help="design intent YAML")
    lt.add_argument("--drc", action="store_true", help="also run kicad-cli DRC and merge its findings")
    lt.add_argument(
        "--no-project-exclusions",
        action="store_true",
        help="ignore the DRC exclusions in the .kicad_pro beside the board",
    )
    lt.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="RULE.name=value",
        help="override a rule parameter, e.g. HARD-OVERLAP.min_gap_mm=0.1 (repeatable)",
    )
    lt.add_argument("-o", "--output", type=Path, help="write the full JSON report here")
    lt.add_argument("--summary", action="store_true", help="print the text summary instead of JSON")
    f = sub.add_parser("facts", help="print the derived board facts as JSON")
    f.add_argument("board", type=Path)
    from copperlint.render.cli import add_parser as add_render_parser

    add_render_parser(sub)
    pl = sub.add_parser("place", help="place a board with the deterministic placer; writes a separate copy")
    pl.add_argument("board", type=Path)
    pl.add_argument("-o", "--out", type=Path, required=True, help="path of the new .kicad_pcb copy")
    pl.add_argument("--mode", choices=("improve", "readjust", "scratch"), default="improve")
    pl.add_argument("--seed", type=int, default=1)
    pl.add_argument("--budget", type=int, help="cap on candidate evaluations (default 2000000)")
    pl.add_argument("--fab", help="fab profile name or path")
    pl.add_argument("--intent", type=Path, help="design intent YAML")
    pl.add_argument("--anneal", action="store_true", help="add the annealing stage (off by default)")
    pl.add_argument("--move-routed", action="store_true", help="also move parts that have copper attached")
    pl.add_argument(
        "--keep-routing",
        action="store_true",
        help="scratch mode: keep the old tracks, vias and zone fills in the copy "
        "(default: remove those of the nets whose parts moved; needs --move-routed)",
    )
    pl.add_argument(
        "--time-cap",
        type=float,
        metavar="SECONDS",
        help="stop searching after this many seconds (the result is then not reproducible and says so)",
    )
    pl.add_argument(
        "--progress-every",
        type=float,
        default=10.0,
        metavar="SECONDS",
        help="print the stage and candidate count to stderr this often (default 10; 0: never)",
    )
    pl.add_argument(
        "--lock-packed-groups",
        action="store_true",
        help="write a KiCad lock on the parts of the groups a scratch run packed (in the copy only)",
    )
    pl.add_argument(
        "--split-edge-tabs",
        action="store_true",
        help="cut the board edge between the ends of each edge connector tab that sits on it, so the tab "
        "closes the outline (in the copy only)",
    )
    pl.add_argument(
        "--patterns",
        choices=("rigid", "off"),
        default="rigid",
        help="rigid (default): an approved array or mirror already in shape moves as one body",
    )
    pl.add_argument("--result", type=Path, help="result file (default: <out>.place.json)")
    pl.add_argument("--moves", type=Path, help="write the accepted-move log (JSON lines) here")
    pl.add_argument("--overwrite-copy", action="store_true", help="replace an existing output copy")
    wi = sub.add_parser(
        "wire",
        help="join pad pairs inside placement groups with straight or L tracks; writes a separate copy",
    )
    wi.add_argument("board", type=Path)
    wi.add_argument("-o", "--out", type=Path, required=True, help="path of the new .kicad_pcb copy")
    wi.add_argument(
        "--groups",
        action="append",
        required=True,
        metavar="ID[,ID...]",
        help="groups to wire: 'all', exact ids (decap:<key>, xtal:<key>, intent ids) or a prefix ending in *",
    )
    wi.add_argument("--fab", help="fab profile name or path")
    wi.add_argument("--intent", type=Path, help="design intent YAML (approved groups)")
    wi.add_argument("--result", type=Path, help="result file (default: <out>.wire.json)")
    wi.add_argument(
        "--lint", action="store_true", help="also lint before and after and report PROX-DECAP-TOPO"
    )
    wi.add_argument(
        "--verify-drc",
        action="store_true",
        help="run kicad-cli DRC on input and copy; exit 1 on new findings",
    )
    wi.add_argument(
        "--refill",
        action="store_true",
        help="refill the zones of the copy with kicad-cli (on copperlint's own temporary copy)",
    )
    wi.add_argument("--overwrite-copy", action="store_true", help="replace an existing output copy")
    ro = sub.add_parser("route", help="route a board with tracks, vias and pours; writes a separate copy")
    ro.add_argument("board", type=Path)
    ro.add_argument("-o", "--out", type=Path, required=True, help="path of the new .kicad_pcb copy")
    ro.add_argument(
        "--nets",
        action="append",
        metavar="all|NET[,NET...]",
        help="nets to route (default: the intent's routing entries, else all)",
    )
    ro.add_argument(
        "--pour", action="append", metavar="NET[,NET...]", help="also pour these nets (ground nets always)"
    )
    ro.add_argument(
        "--pour-layers", action="append", metavar="LAYER[,...]", help="pour layers (default: last layer)"
    )
    ro.add_argument("--layers", action="append", metavar="LAYER[,...]", help="track layers (default all)")
    ro.add_argument("--include-proposed", action="store_true", help="use proposed routing entries too")
    ro.add_argument(
        "--refill",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="refill the zones of the copy with kicad-cli (default on when it is found)",
    )
    ro.add_argument(
        "--verify-drc",
        action="store_true",
        help="run kicad-cli DRC on input and copy; exit 1 on new findings",
    )
    ro.add_argument("--lint", action="store_true", help="also lint before and after")
    ro.add_argument("--seed", type=int, default=0, help="seeds the large-neighbourhood search (--lns)")
    ro.add_argument(
        "--lns",
        action="store_true",
        help="search the open nets with a large-neighbourhood search and re-run the kernel on copper "
        "the exact check refuses (default: off)",
    )
    ro.add_argument(
        "--units",
        "--budget",
        dest="budget",
        type=int,
        default=0,
        help="cap on work units (search expansions), shared out over the router stages "
        "negotiate, legal, ripup, retry and joins; 0 = no cap (default). --budget is the same option",
    )
    ro.add_argument("--pitch", type=float, metavar="MM", help="grid pitch (default: from the rules)")
    ro.add_argument(
        "--zones",
        choices=("off", "cost", "wall"),
        default=None,
        help="partition zones: keep nets out of the analog / digital partitions they are foreign to, by "
        "a wall with a relaxed retry (wall) or a search price (cost); default: the intent's zone_mode, "
        "else off",
    )
    ro.add_argument(
        "--yield",
        dest="yield_by_speed",
        choices=("analog_first", "faster", "slower", "off"),
        default=None,
        help="with zones: who gives way where the zones leave a conflict; analog_first (analog, reference "
        "and hi-Z nets never do, the slower digital net first), faster, slower or off; default: the "
        "intent's yield_by_speed, else analog_first",
    )
    ro.add_argument(
        "--detour-reference",
        dest="detour_reference",
        choices=("on", "off"),
        default=None,
        help="with zones: fast and medium nets pay what RET-PATH, RET-VIA and STACK-REF would report where "
        "their route leaves its reference plane (on) or route as before (off); default: the intent's "
        "detour_reference, else on",
    )
    ro.add_argument("--fab", help="fab profile name or path")
    ro.add_argument("--intent", type=Path, help="design intent YAML (routing entries)")
    ro.add_argument("--result", type=Path, help="result file (default: <out>.route.json)")
    ro.add_argument("--overwrite-copy", action="store_true", help="replace an existing output copy")
    rf = sub.add_parser("refill", help="refill every zone of a board with kicad-cli; writes a separate copy")
    rf.add_argument("board", type=Path)
    rf.add_argument("-o", "--out", type=Path, required=True, help="path of the new .kicad_pcb copy")
    rf.add_argument("--overwrite-copy", action="store_true", help="replace an existing output copy")
    po = sub.add_parser(
        "pour",
        help="pour a ground net (zones, split keepouts, stitching vias); writes a separate copy",
    )
    po.add_argument("board", type=Path)
    po.add_argument("-o", "--out", type=Path, required=True, help="path of the new .kicad_pcb copy")
    po.add_argument(
        "--net",
        action="append",
        required=True,
        metavar="NET[,NET...]",
        help="ground net to pour; a second net only with an approved two-domain ground_domains entry",
    )
    po.add_argument(
        "--layers",
        default="F.Cu,B.Cu",
        help="copper layers to pour, comma separated, or 'all' (default F.Cu,B.Cu)",
    )
    po.add_argument(
        "--policy",
        choices=("auto", "solid", "split"),
        default="auto",
        help="auto (default): split when an approved partition asks for split_at_boundary, else solid",
    )
    po.add_argument("--split-gap-mm", type=float, help="width of the split keepouts (default 1)")
    po.add_argument(
        "--bridge-margin-mm",
        type=float,
        help="the split stays open this far around a boundary part's courtyard (default 1)",
    )
    po.add_argument("--stitch-pitch-mm", type=float, help="stitching via grid pitch (default 10)")
    po.add_argument("--no-stitch", action="store_true", help="place no stitching vias")
    po.add_argument(
        "--edge-fence", action="store_true", help="also place a via fence along the board edge (lambda/20)"
    )
    po.add_argument(
        "--max-freq-mhz", type=float, help="highest frequency on the board (sets the fence pitch)"
    )
    po.add_argument("--fence-band-mm", type=float, help="edge band the fence sits in (default 2)")
    po.add_argument(
        "--replace",
        action="store_true",
        help="first remove the zones, split areas and stitching vias an earlier pour run wrote",
    )
    po.add_argument(
        "--no-refill", action="store_true", help="write the zones unfilled (no kicad-cli; no stitching)"
    )
    po.add_argument("--fab", help="fab profile name or path")
    po.add_argument("--intent", type=Path, help="design intent YAML (partitions, ground domains)")
    po.add_argument("--result", type=Path, help="result file (default: <out>.pour.json)")
    po.add_argument("--overwrite-copy", action="store_true", help="replace an existing output copy")
    from copperlint.daemon.cli import add_parsers as add_daemon_parsers

    add_daemon_parsers(sub)
    from copperlint.placer_agent.cli import add_parser as add_agent_place_parser

    add_agent_place_parser(sub)
    from copperlint.tools.intent_cli import add_parser as add_intent_parser

    add_intent_parser(sub)
    from copperlint.tools.dru_cli import add_parser as add_dru_parser

    add_dru_parser(sub)
    from copperlint.tools.documents_cli import add_parser as add_documents_parser

    add_documents_parser(sub)
    from copperlint.tools.skills_cli import add_parser as add_skills_parser

    add_skills_parser(sub)
    from copperlint.flow.cli import add_parser as add_flow_parser

    add_flow_parser(sub)
    from copperlint.assemble_cli import add_parser as add_assemble_parser

    add_assemble_parser(sub)
    try:
        ns = parser.parse_args(args)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ERROR
    if ns.command == "view":
        from copperlint.dashboard.viewer import view

        if ns.no_browser:
            from copperlint.daemon.cli import NO_URL_HELP

            print(f"error: --no-browser was removed. {NO_URL_HELP}", file=sys.stderr)
            return EXIT_ERROR
        return view(ns.report)
    if ns.command == "lint":
        return _cmd_lint(ns)
    if ns.command == "facts":
        return _cmd_facts(ns)
    if ns.command == "place":
        return _cmd_place(ns)
    if ns.command == "wire":
        return _cmd_wire(ns)
    if ns.command == "route":
        return _cmd_route(ns)
    if ns.command == "refill":
        return _cmd_refill(ns)
    if ns.command == "pour":
        return _cmd_pour(ns)
    if ns.command == "agent-place":
        from copperlint.placer_agent.cli import run as agent_place

        return agent_place(ns)
    if ns.command == "assemble":
        from copperlint.assemble_cli import run as run_assemble

        return run_assemble(ns)
    if ns.command == "render":
        from copperlint.render.cli import run as run_render

        return run_render(ns)
    if ns.command in (
        "serve",
        "stop",
        "status",
        "app",
        "mcp-config",
        "mcp-stdio",
        "mcp-connections",
        "plugin-action",
        "install-plugin",
    ):
        from copperlint.daemon.cli import run as run_daemon

        return run_daemon(ns)
    if ns.command == "intent":
        from copperlint.tools.intent_cli import run as run_intent

        return run_intent(ns)
    if ns.command in ("documents", "constraints"):
        from copperlint.tools.documents_cli import run as run_documents

        return run_documents(ns)
    if ns.command == "install-skills":
        from copperlint.tools.skills_cli import run as run_skills

        return run_skills(ns)
    if ns.command == "flow":
        from copperlint.flow.cli import run as run_flow

        return run_flow(ns)
    if ns.command == "dru":
        from copperlint.tools.dru_cli import run as run_dru

        return run_dru(ns)
    return EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main())
