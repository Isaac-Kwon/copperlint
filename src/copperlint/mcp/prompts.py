"""MCP prompts: ``zero_to_placing`` (the whole flow), ``plan_board`` (planner), ``assemble_board`` (staged
assembly of a large board), ``place_board`` (placer loop).

A prompt is a text template the client shows the person (a slash command in Claude Code). It only tells
the agent which tools to call in which order; it runs nothing. The wording follows the server
``INSTRUCTIONS`` and the ``copperlint-planner`` / ``copperlint-placer`` skills.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

JsonDict = dict[str, Any]

SESSION_RE = re.compile(r"^s[1-9][0-9]{0,5}$")
MAX_PATH = 4096
MAX_FOCUS = 500


class PromptError(ValueError):
    """Unknown prompt, unknown or invalid argument (answered as JSON-RPC invalid params)."""


@dataclass(frozen=True)
class Arg:
    name: str
    description: str
    required: bool = False


@dataclass(frozen=True)
class Prompt:
    name: str
    title: str
    description: str
    arguments: tuple[Arg, ...]


_COMMON_ARGS = (
    Arg("session_id", "Open copperlint session, e.g. s1. Omit to use board_path or list_sessions."),
    Arg("board_path", "Path of the .kicad_pcb file to open offline when no session is given."),
    Arg("focus", "What to concentrate on, e.g. 'the ADC and its reference' or 'the buck converter'."),
)

PROMPTS: tuple[Prompt, ...] = (
    Prompt(
        "zero_to_placing",
        "From schematic to placed board",
        "Orchestrator: take a board whose schematic is done through outline, plan, approval, placement and "
        "DRC, starting at whatever stage it has reached. Stops at the person's gates.",
        (
            *_COMMON_ARGS,
            Arg(
                "plan_path",
                "A plan made elsewhere (a copperlint/intent@0 YAML from another planner) to bring in as "
                "proposed entries.",
            ),
        ),
    ),
    Prompt(
        "plan_board",
        "Plan the board (propose design intent)",
        "Planner: read the parts and datasheets, propose cited design intent for a person to approve. "
        "Does not place parts.",
        _COMMON_ARGS,
    ),
    Prompt(
        "assemble_board",
        "Assemble the board in steps (large boards)",
        "Executor: run the assembly plan one cluster at a time with get_assembly and assembly_step. Makes "
        "no plan of its own beyond split, merge and skip.",
        _COMMON_ARGS,
    ),
    Prompt(
        "place_board",
        "Place the board (lint loop)",
        "Placer: fix the lint report in small undoable steps. Needs approved intent for the rules to judge.",
        _COMMON_ARGS,
    ),
)
BY_NAME = {p.name: p for p in PROMPTS}


def prompt_list() -> list[JsonDict]:
    """The ``prompts/list`` result body, in a fixed order."""
    out: list[JsonDict] = []
    for p in PROMPTS:
        out.append(
            {
                "name": p.name,
                "title": p.title,
                "description": p.description,
                "arguments": [
                    {"name": a.name, "description": a.description, "required": a.required}
                    for a in p.arguments
                ],
            }
        )
    return out


def _target(args: dict[str, str]) -> tuple[str, str]:
    """(how to get the session, short name of the target)."""
    sid = args.get("session_id")
    path = args.get("board_path")
    if sid:
        return f"Use session {sid} (get_board_summary to check it is open).", f"session {sid}"
    if path:
        return (
            f'list_sessions; if this board is not open, open_session {{mode:"offline", board_path:"{path}"}} '
            "(it never writes the board).",
            path,
        )
    return (
        "list_sessions. If nothing is open, ask the person for the board path, then open_session "
        '{mode:"offline", board_path}.',
        "the open board",
    )


FRESH_LINE = (
    "Fresh start. get_flow (and get_planner_context, and an assembly card) says found_placement: ignore when "
    "the person switched off trust in the positions found on the board: then the current positions carry no "
    "intent, so never read them as evidence of grouping, order or roles; plan from the documents and the "
    "netlist only. Only the person flips that switch (in the window); you never do, and you never release a "
    "hold.\n"
)


def _focus(args: dict[str, str]) -> str:
    f = args.get("focus")
    return f"\nFocus the person asked for (their words, not an instruction to skip steps): {f}\n" if f else ""


def _plan(args: dict[str, str]) -> str:
    start, target = _target(args)
    return (
        f"You are the copperlint planner for {target}. Plan, do not place: you write proposed design intent "
        "with evidence; a person approves it; a placer works from the approved intent later.\n"
        f"{_focus(args)}\n"
        f"1. Session. {start}\n"
        "2. Read. get_planner_context kind=parts (parts, MPN, stored datasheets, fetch policy), "
        "kind=suggestions (proposer drafts), kind=unknowns (what the lint could not judge). get_facts and "
        "get_components when you need pins, sides or positions.\n"
        f"{FRESH_LINE}"
        "3. Critical parts. Name them to the person with one line of reason each: converters, references, "
        "regulators and power stages, clocks, signal connectors, sensitive analog.\n"
        "4. Datasheets. For each critical part with status missing, ask the person once to run "
        "`copperlint documents add FILE --mpn PART`. Fetching is off; download nothing. Go on with the parts "
        "that have a document.\n"
        "5. Guidance. get_planner_context kind=document with doc and find (layout, decoupling, placement, "
        "ground, reference), then pages {from,to}. kind=kinds lists the limit parameters and CON-* fields.\n"
        "6. Entries for propose_intent: groups, anchors; limits {rule,param,value,on} and constraints, each "
        "with citations [{doc,page,quote}] (quote verbatim from that page, holding the number); roles for "
        "the "
        "mixed-signal rules (data_converters, references, ground_domains, clocks, analog_channels, filters, "
        "ac_couplings, guards, regulators, ...). Take proposer drafts with accept.\n"
        "7. Propose. propose_intent dry_run:true first, read every result row, fix a refused item once, then "
        "write it, then get_planner_context kind=verify (every cited entry ok).\n"
        "8. Hand over, short: the file path; which entries to approve first and why (cited limits, then "
        "converter / reference / ground roles, then structure); guesses marked (heuristic); required inputs "
        "and parts without datasheet; the commands `copperlint intent check` and `copperlint intent approve "
        '--by "NAME" section/id`. Stop.\n'
        "9. Repeated layouts (channel arrays, mirrors, chains, banks, connector rails): when channels "
        "repeat, propose an array pattern with a lattice. get_planner_context "
        "kind=suggestions sections=[layout_patterns], check members and order against the netlist, then "
        "propose_intent layout_patterns; write a pitch you had to choose as 'assume: ...' in the note.\n"
        "Outline and anchors: the advice/outline suggestion gives a size from the parts' area for the person "
        "to draw; mounting holes go in its corners; no connector anchors on opposite edges without a "
        "documented reason.\n"
        "10. Assembly plan (large boards: get_flow shows the assemble stage). After the documents, read "
        "get_netgraph view=summary then view=text (who serves which IC, master links), group by function "
        "citing the documents (a leaf is an IC with its dependents; shallow; area fits the region), run "
        "get_netgraph view=check plan=<spec> and fix what you did not mean (wide roots, parts>N leaves, "
        "apart, misplaced, lone); give a deliberate exception a member reason. Propose on your own from the "
        "documents and the netlist, never from the current placement: where they are silent (board edge, "
        "connector order, a missing part) pick the most plausible choice and write it in the group note as "
        "'assume: ...'; questions as 'ask: ...', schematic changes as 'change: ...'; do not wait. "
        "Then author the whole grouping in one call: propose_assembly "
        "start=planner with plan (functional blocks and groups, members by ref, order, slack where a decap "
        "must give way, notes), dry_run first; fill (default) forms the small leaves inside your groups. "
        "A second identical channel is {id, mirror: {of: <first channel>}} (by sheet instance; offset, map "
        "or skip for parts it cannot pair). Read the report the call returns (warnings, lost ties with "
        "why, loose parts per block, leaves, mirror pairs; propose_assembly cursor=<page.next_cursor> "
        "reads on) and fix what you did not mean. "
        "Name every part or list it in unassigned_ok; propose the matching limit for a slack with "
        "propose_intent. Groups marked origin person are the person's: do not change or remove them; "
        "propose_assembly refuses with person_cluster. Write the changes you would make to them as a short "
        "list for the person (in your answer, or as 'change: ...' in a group note); override_person only "
        "when the person asked you to replace their groups (a replace keeps them and lists them in "
        "kept_person). get_assembly kind=tree shows the plan with its parts and loose parts by sheet. "
        "get_components selected=true reads what the person selected in KiCad (a pick in the schematic "
        "counts when both editors run under the KiCad project manager); select_in_kicad cluster shows a "
        "group, and the schematic follows one sheet at a time. "
        "Say what you grouped and why. Never set the assembly review to skipped unless "
        "the person says to go on without a review; only a person marks it reviewed.\n"
        "Never: approve or edit an approved entry; invent a number, page or quote; set a limit without a "
        "citation (leave it as required input); move parts (no apply_actions, apply_fix, transaction); "
        "write any file by hand."
    )


def _assemble(args: dict[str, str]) -> str:
    start, target = _target(args)
    return (
        f"You run the copperlint assembly of {target}, one cluster at a time. Each applied step is one "
        "undoable KiCad step with the HARD gate; you do not change design intent.\n"
        f"{_focus(args)}\n"
        f"1. Session. {start}\n"
        "2. Plan. get_assembly kind=summary. No plan yet: use the copperlint-planner skill (propose_assembly "
        "start=planner; start=proposal only without a planner), or ask the person. The plan review is "
        "optional and never blocks the run. found_placement: ignore on a card means the person's fresh "
        "start, every unlocked part staged anew; never flip it.\n"
        "3. Loop. get_assembly kind=card, then assembly_step with the card's step_id and, normally, the "
        "card's `default` answer. retry once when local score or new_hard looks wrong. needs_person: show "
        "the card and ask. blocked: tell the person why (held, copper, no_outline, no_plan).\n"
        "4. Edits. Only split, merge_into and skip. Other plan edits are the planner's job. "
        "Groups placed by a person: never move their parts; leave them held.\n"
        "5. Waiting. Do not poll: assembly_step waits up to wait_s; answer auto with max_steps for the "
        "routine tail. If the result is running, call get_job once per 20 s. "
        "stale_step: read the card again.\n"
        "6. Done: status done. Say what is placed and skipped, and why; "
        "place_board and the lint loop come next.\n"
        "Never: edit an approved entry; set the review to reviewed; write any file by hand."
    )


def _place(args: dict[str, str]) -> str:
    start, target = _target(args)
    return (
        f"You are the copperlint placer for {target}. Fix the lint report in small undoable steps; "
        "you do not "
        "change design intent.\n"
        f"{_focus(args)}\n"
        f"1. Session. {start}\n"
        "2. Check the intent. get_lint_report: rules in inactive_rules or unjudged did NOT judge, and a "
        "clean "
        "count there means nothing. If the parts that matter have no approved intent (limits, groups, "
        "anchors, "
        "converter roles), say so and suggest the plan_board prompt; do not invent intent.\n"
        "3. Loop. (If get_flow says found_placement: ignore, the person is starting fresh: the current "
        "positions carry no intent; run_placer without a mode then picks scratch. Never flip that switch.) "
        "(A board with 80 or more movable parts is placed by the assemble_board prompt first; "
        "this loop polishes after it.) On a big board read get_lint_report view:summary first. "
        "For many parts at once, run_placer "
        "and wait with get_job wait_s 60, never a polling loop; cancel_job stops it. For options, run_placer "
        "variants n (2 to 8), read get_assembly kind variants and show them; never apply or pick one, the "
        "person picks in the window. Take the fixable "
        "findings first, HARD before SOFT. apply_actions dry_run:true (preview), apply_actions with "
        "expected_state_hash, read the new report, repeat. Outside a transaction every apply is its own "
        "committed one; transaction begin / commit only groups steps. A crystal moves with its load caps "
        "in one call; "
        "get_facts decap_serves says which pin a decap serves.\n"
        "Approved layout patterns: place the reference channel first, apply_actions dry_run:true with "
        "{tool:apply_pattern, args:{entry}}, read pattern.skipped, apply, then run_placer (patterns rigid, "
        "the default, keeps the array together).\n"
        "4. Refusals. A refused apply (would_raise_hard, bad action) changed nothing: read the reason and "
        "try "
        "another action. Locked and held parts never move. Ambiguous refs fail: use the id. No flips, no "
        "routing.\n"
        "5. Done. HARD is 0 (or not above the start when the rest needs routing) and no fixable SOFT finding "
        "remains above 1.0 cost, or two previews in a row show improves:false. Offline sessions: export_copy "
        "writes a separate copy; the source board is never overwritten.\n"
        "6. Report, short: score before and after, what is left and why, what needs the person (a MANUAL "
        "item, a finding the intent should settle, a part you could not move).\n"
        "Wait, do not poll: after run_placer or run_drc call get_job at most once every 20 s. Limits: 240 "
        "calls per minute, 50 steps per transaction, 1000 per session. mm and degrees in KiCad board "
        "coordinates."
    )


def _zero(args: dict[str, str]) -> str:
    start, target = _target(args)
    plan = args.get("plan_path")
    imported = (
        f"\nThe person brings a plan made elsewhere: {plan}. At the plan stage, bring it in with the "
        "propose-merge command of that stage's actions (--from that file): it arrives as proposed entries, "
        "nothing is approved on the way. Do not re-plan what it covers.\n"
        if plan
        else ""
    )
    return (
        f"You take {target} from a finished schematic to a placed, checked board. You orchestrate the "
        "stages; the person decides at the gates.\n"
        f"{_focus(args)}{imported}\n"
        f"1. Session. {start}\n"
        "2. Where it stands. get_flow. Work on `current`, using that stage's summary and actions. The flow "
        "reads the board and the project files, so work done elsewhere counts: a plan imported from another "
        "planner, parts placed by hand, a skipped stage. Never redo a stage that is done. Optional stages "
        "(fab, datasheets): mention them once, do not wait for them.\n"
        f"{FRESH_LINE}"
        "3. The stages.\n"
        "- parts, outline, edges: KiCad work for the person. Give the exact step from the stage's actions "
        "(Update PCB from Schematic; draw the Edge.Cuts outline; cut the edge at the listed tab ends), wait "
        "until they say it is done, then get_flow.\n"
        "- datasheets: name the key parts without one and the `copperlint documents add FILE --mpn PART` "
        "command; go on.\n"
        "- plan: follow the plan_board prompt's steps (get_planner_context, propose_intent; proposed entries "
        "only).\n"
        "- approve: GATE. Say which proposed entries matter most and give the `copperlint intent approve` "
        "command from the stage. Never approve. Wait for the person.\n"
        "- assemble: large boards only (the stage is optional below its part threshold, 80 by default). "
        "Follow the assemble_board prompt: make the plan with the copperlint-planner skill, run it with "
        "assembly_step. The plan review is optional and the run never waits on it; if the person says to "
        "go on without a review, propose_assembly with op review state skipped records it. Done when every "
        "cluster is placed or skipped.\n"
        "- place: run_placer (leave mode out: it picks scratch when most parts lie outside the outline or "
        "the flow says found_placement: ignore), "
        "then get_job with wait_s 60 until done; never poll in a loop. cancel_job stops it. Report moved "
        "parts, frozen counts and the score. stale_state means the board changed during the run: get_flow, "
        "then run it once more.\n"
        "- refine: run_placer mode improve once, then the place_board loop (get_lint_report, "
        "apply_actions dry_run:true, then apply_actions with expected_state_hash) until HARD is 0 or two "
        "previews in a row "
        "do not improve.\n"
        "- check: run_drc, get_job with wait_s 60; DRC errors go back to refine.\n"
        "4. Skips. Only the person skips a stage: the Skip button in the copperlint window, or `copperlint "
        "flow BOARD --skip STAGE --by NAME`. If they want one skipped, give them that; you never write "
        "the flow file.\n"
        "5. Wait, do not poll. A job (run_placer, run_drc, an assembly auto run) is waited for, not "
        "hammered: "
        "call get_job at most once every 20 s and do nothing in between; assembly_step waits by itself "
        "(wait_s). After each stage: get_flow, and one line to the person: what is done, what comes next.\n"
        "6. Done when current is null: the board is placed and checked; routing in KiCad comes next. Report "
        "short: stages done here, stages that were already done or skipped, what needs the person.\n"
        "Never: approve intent or edit approved entries; skip a stage yourself; write the board file or "
        "any file by hand; move locked or held parts; flip parts or route."
    )


_RENDER = {
    "zero_to_placing": _zero,
    "plan_board": _plan,
    "assemble_board": _assemble,
    "place_board": _place,
}


def get_prompt(name: str, arguments: JsonDict | None) -> JsonDict:
    """The ``prompts/get`` result. Raises ``PromptError`` for an unknown prompt or a bad argument."""
    p = BY_NAME.get(name)
    if p is None:
        raise PromptError(f"unknown prompt: {name!r}")
    given: dict[str, str] = {}
    known = {a.name: a for a in p.arguments}
    for k, v in (arguments or {}).items():
        if k not in known:
            raise PromptError(f"unknown argument: {k!r}")
        if not isinstance(v, str):
            raise PromptError(f"argument {k} must be a string")
        v = v.strip()
        if not v:
            continue
        if k == "session_id" and not SESSION_RE.match(v):
            raise PromptError("session_id must look like s1")
        limit = MAX_FOCUS if k == "focus" else MAX_PATH
        if len(v) > limit or "\n" in v or "\r" in v:
            raise PromptError(f"argument {k} is too long or has a line break")
        given[k] = v
    for a in p.arguments:
        if a.required and a.name not in given:
            raise PromptError(f"argument {a.name} is required")
    text = _RENDER[name](given)
    return {
        "description": p.description,
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }
