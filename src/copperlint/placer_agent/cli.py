"""``copperlint agent-place``: drive the placement loop with a model the user configured."""

from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from copperlint.placer_agent.loop import Budgets, RunResult, open_log, run_loop
from copperlint.placer_agent.providers import (
    PROVIDER_NAMES,
    Provider,
    ProviderConfig,
    ProviderError,
    build_provider,
    is_local,
)
from copperlint.placer_agent.toolclient import McpHttpClient, ToolError, Tools

EXIT_OK = 0
EXIT_HARD = 1
EXIT_ERROR = 2
_D = Budgets()


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "agent-place",
        help="place with a model you configured (bounded choices, every step previewed and undoable)",
        description="Drives the placement loop through the daemon. The model picks numbered fixes from the "
        "lint report; the tool previews, applies only what improves the score and rolls back the rest. "
        "Board data goes only to the endpoint you name. Offline output is a separate copy.",
    )
    p.add_argument(
        "board", nargs="?", type=Path, help=".kicad_pcb to work on offline (omit to attach to a session)"
    )
    p.add_argument("-o", "--out", type=Path, help="path of the new .kicad_pcb copy (offline)")
    p.add_argument(
        "--session", help="attach to this daemon session (live or offline) instead of opening BOARD"
    )
    p.add_argument("--intent", type=Path, help="design intent YAML for a board opened offline")
    p.add_argument("--fab", help="fab profile name or path")
    p.add_argument(
        "--hybrid", action="store_true", help="run the deterministic placer first, then let the model polish"
    )
    p.add_argument("--place-mode", choices=("improve", "readjust", "scratch"), default="improve")
    p.add_argument("--seed", type=int, default=1, help="placer seed (hybrid)")
    p.add_argument("--place-budget", type=int, help="placer candidate budget (hybrid)")
    g = p.add_argument_group("model (flags win over COPPERLINT_AGENT_* variables)")
    g.add_argument(
        "--provider", choices=PROVIDER_NAMES, help="none (always fix 0), openai (chat completions), anthropic"
    )
    g.add_argument(
        "--endpoint",
        help="base URL (openai default http://127.0.0.1:11434/v1, anthropic https://api.anthropic.com)",
    )
    g.add_argument("--model", help="model name")
    g.add_argument(
        "--api-key-env",
        metavar="NAME",
        help="NAME of the environment variable holding the key (never the key)",
    )
    g.add_argument(
        "--request-timeout", type=float, dest="timeout_s", help="seconds per model request (default 120)"
    )
    g.add_argument(
        "--allow-http",
        action="store_true",
        help="allow plain http to another machine (a LAN you trust); this machine and Tailscale addresses "
        "never need it",
    )
    b = p.add_argument_group("budgets")
    b.add_argument("--max-turns", type=int, default=_D.max_turns)
    b.add_argument("--max-tokens", type=int, default=_D.max_tokens, help="input plus output tokens")
    b.add_argument("--wall-s", type=float, default=_D.wall_s, help="wall-clock seconds for the whole loop")
    b.add_argument("--top", type=int, default=_D.top, help="findings shown to the model per turn")
    b.add_argument(
        "--min-cost",
        type=float,
        default=_D.min_cost,
        help="SOFT findings below this cost are not offered",
    )
    b.add_argument("--max-picks", type=int, default=_D.max_picks)
    p.add_argument(
        "--log", type=Path, help="JSON-lines log of what was sent and answered (default: beside the copy)"
    )
    p.add_argument("--result", type=Path, help="write the run summary JSON here")
    p.add_argument("--overwrite-copy", action="store_true", help="replace an existing output copy and log")


def _budgets(ns: argparse.Namespace) -> Budgets:
    return Budgets(
        max_turns=ns.max_turns,
        max_tokens=ns.max_tokens,
        wall_s=ns.wall_s,
        top=max(1, min(ns.top, 50)),
        min_cost=ns.min_cost,
        max_picks=max(1, ns.max_picks),
    )


def summary_text(res: RunResult, arm: str) -> str:
    a, b = res.score_start, res.score_end
    if not a or not b:
        return f"{arm}: stopped ({res.stop_reason})\n"
    return (
        f"{arm}: {res.stop_reason}; {res.turns} turns, {res.steps_applied} steps applied, "
        f"{res.steps_rejected} rejected, {res.invalid_replies} unusable replies, "
        f"{res.tokens_in + res.tokens_out} tokens, {res.wall_s:.1f} s\n"
        f"HARD {a['hard']} -> {b['hard']}   "
        f"magnitude {a['hard_magnitude_mm']:g} -> {b['hard_magnitude_mm']:g} mm"
        f"   SOFT {a['soft_cost']:g} -> {b['soft_cost']:g}\n"
    )


def open_offline(tools: Tools, board: Path, intent: Path | None, fab: str | None) -> str:
    args: dict[str, Any] = {"mode": "offline", "board_path": str(board.resolve()), "fresh": True}
    if intent is not None:
        args["intent_path"] = str(intent.resolve())
    if fab:
        args["fab"] = fab
    opened = tools.call("open_session", args)
    if opened.get("txn"):
        raise ToolError("open_session", "txn_open", "a transaction is already open in this session")
    return str(opened["session"])


def attach(tools: Tools, wanted: str | None) -> tuple[str, str]:
    sessions = [s for s in tools.call("list_sessions", {}).get("sessions", []) if isinstance(s, dict)]
    pick = [s for s in sessions if wanted is None or s.get("session") == wanted]
    if len(pick) != 1:
        names = ", ".join(f"{s.get('session')} ({s.get('mode')})" for s in sessions) or "none"
        raise ToolError(
            "list_sessions", "no_session", f"need exactly one session to attach to; open: {names}"
        )
    s = pick[0]
    summary = tools.call("get_board_summary", {"session": s["session"]})
    if summary.get("txn"):
        raise ToolError(
            "get_board_summary", "txn_open", "a transaction is already open; commit or roll it back first"
        )
    return str(s["session"]), str(s.get("mode", ""))


def export_to(tools: Tools, session: str, out: Path) -> list[str]:
    parent = out.resolve().parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".copperlint-export-", dir=parent))
    dest = tmp / "export"
    try:
        res = tools.call("export_copy", {"session": session, "dest_dir": str(dest)})
        shutil.copyfile(res["path"], out)
        return [str(r) for r in res.get("moved_refs", [])]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(ns: argparse.Namespace) -> int:
    from copperlint.daemon.runtime import Paths, ensure_daemon
    from copperlint.pipeline import PipelineError
    from copperlint.placing import check_output_path

    cfg = ProviderConfig.from_env(
        provider=ns.provider,
        endpoint=ns.endpoint,
        model=ns.model,
        api_key_env=ns.api_key_env,
        timeout_s=ns.timeout_s,
        allow_http=ns.allow_http,
    )
    board: Path | None = ns.board
    out: Path | None = ns.out
    if board is None and ns.session is None and out is not None:
        print("error: -o needs a BOARD", file=sys.stderr)
        return EXIT_ERROR
    if board is not None and out is None:
        print("error: give -o OUT, the separate copy to write", file=sys.stderr)
        return EXIT_ERROR
    if board is not None and ns.session is not None:
        print("error: give BOARD or --session, not both", file=sys.stderr)
        return EXIT_ERROR
    if ns.hybrid and board is None:
        print("error: --hybrid needs BOARD (the placer works on an offline board)", file=sys.stderr)
        return EXIT_ERROR
    try:
        provider: Provider = build_provider(cfg)
        if board is not None and out is not None:
            check_output_path(board, out, ns.overwrite_copy)
        log_path = ns.log
        if log_path is None:
            log_path = (
                out.with_name(out.name + ".agent.jsonl") if out else Path("copperlint-agent-place.jsonl")
            )
        check_output_path(board or Path("."), log_path, True)
        log = open_log(log_path, ns.overwrite_copy)
    except (ProviderError, PipelineError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if provider.endpoint:
        where = "this machine" if is_local(provider.endpoint) else provider.endpoint
        how = {"tailnet": " over Tailscale", "http": " over plain http, unencrypted"}
        where += how.get(getattr(provider, "transport", ""), "")
        print(
            f"board data will be sent to {where} ({provider.name}, model {provider.model})", file=sys.stderr
        )
    work = Path(tempfile.mkdtemp(prefix=".copperlint-agent-", dir=out.resolve().parent)) if out else None
    res: RunResult | None = None
    try:
        session_board = board
        solver_text = ""
        solver_info: dict[str, Any] = {}
        if ns.hybrid:
            from copperlint.placing import place_board
            from copperlint.placing import summary_text as place_summary
            from copperlint.solver.place import PlaceConfig

            assert work is not None and board is not None and out is not None
            placed = work / board.name
            pcfg = PlaceConfig(
                mode=ns.place_mode,
                seed=ns.seed,
                **({"max_candidates": ns.place_budget} if ns.place_budget else {}),
            )
            outcome = place_board(
                board, placed, fab=ns.fab, intent=ns.intent, config=pcfg, result_path=work / "place.json"
            )
            solver_text = place_summary(outcome.result)
            body = outcome.result["body"]
            solver_info = {
                "score_before": body["score_before"],
                "score_after": body["score_after"],
                "wall_s": outcome.result["envelope"]["wall_s"],
                "moved": len(body["moved"]),
                "mode": body["mode"],
            }
            shutil.copyfile(work / "place.json", out.with_name(out.name + ".place.json"))
            session_board = placed
        info = ensure_daemon(Paths.from_env())
        tools = McpHttpClient(info)
        if session_board is not None:
            session, mode = open_offline(tools, session_board, ns.intent, ns.fab), "offline"
        else:
            session, mode = attach(tools, ns.session)
        log.write(
            {
                "kind": "run",
                "schema": "copperlint/agent-place-log@0",
                "provider": provider.name,
                "model": provider.model,
                "endpoint": provider.endpoint,
                "mode": mode,
                "hybrid": bool(ns.hybrid),
                "budgets": dataclasses.asdict(_budgets(ns)),
            }
        )
        res = run_loop(tools, provider, session, _budgets(ns), log)
        res.solver = solver_info
        moved: list[str] = []
        if out is not None and mode == "offline":
            moved = export_to(tools, session, out)
    except (PipelineError, ValueError, OSError, RuntimeError, ToolError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        log.close()
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
    if solver_text:
        sys.stdout.write("solver:\n" + solver_text)
    sys.stdout.write(summary_text(res, "hybrid" if ns.hybrid else provider.name))
    if out is not None:
        sys.stdout.write(f"wrote {out} ({len(moved)} parts moved) and {log_path}\n")
    if ns.result is not None:
        ns.result.write_text(json.dumps(res.as_dict(), sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return EXIT_HARD if res.score_end and res.score_end["hard"] else EXIT_OK
