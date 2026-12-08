---
name: copperlint-flow
description: Take a KiCad board from a finished schematic to a placed, checked board with copperlint, stage by stage (parts, outline, datasheets, plan, approval, placement, HARD findings, edge connectors, DRC). Use when the user asks to "go from schematic to placement", "place this new board", "what is next for this board", or brings a plan made by another tool. Starts at whatever stage the board has reached. Not for routing.
---

# copperlint flow: schematic to placed board

You orchestrate. Each stage has its own tool or skill; your job is to find where the board stands, do the
stage that is next, stop where a person must decide, and say what comes after.

## Where the board stands

`get_flow` (MCP) or `copperlint flow BOARD` (terminal) lists ten stages with a status each: `done`, `todo`,
`optional`, `waiting` (an earlier stage it needs is not done) or `skipped` (a person chose to go on without
it). `current` is the first `todo` or `waiting` stage. Every status is read from the board, the intent file,
the document store and the last lint and DRC; nothing records which tool ran. So work done elsewhere counts:

- a plan written by another planner and merged into the intent file makes the plan stage done;
- parts the person placed by hand make the placement stage done;
- a stage the person skipped is out of the way.

Never redo a stage that is done. Read the flow again after every stage.

## The stages and who does them

| Stage | Who | How |
|---|---|---|
| parts | person, in KiCad | Tools > Update PCB from Schematic (F8); new parts may sit beside the board |
| outline | person, in KiCad | one closed Edge.Cuts shape; edge connector tabs need not touch it yet |
| fab (optional) | person | `project.fab_profile` in the intent file |
| datasheets (optional) | person | `copperlint documents add FILE --mpn PART` for the key parts |
| plan | you (planner) or another tool | the `copperlint-planner` skill / `plan_board` prompt; a plan from elsewhere comes in with `copperlint intent propose-merge --from PLAN.yaml --write` |
| approve | **person only** | `copperlint intent approve --by NAME ENTRY ...` |
| place | you | `run_placer {mode: "scratch"}`, wait with `get_job {wait_s: 60}` |
| refine | you | `run_placer {mode: "improve"}`, then the `copperlint-placer` skill loop |
| edges | person, in KiCad | cut the board edge at the tab ends the stage lists (offline: `copperlint place ... --split-edge-tabs` writes a copy) |
| check | you | `run_drc`, wait with `get_job {wait_s: 60}` |

## Gates (never cross)

- Never approve intent or edit an approved entry. At the approve stage, say which entries matter most and
  give the command; then wait.
- Never skip a stage yourself. Only the person skips: the Skip button of the copperlint window's Flow tab, or
  `copperlint flow BOARD --skip STAGE --by NAME` (the command refuses agent sessions).
- Never write the board file or any project file by hand. The placer's result reaches KiCad as one undoable
  step; offline sessions write only a separate copy.
- Locked and held parts (parts the person moved) never move; parts with copper attached stay too.

## Placing

`run_placer` returns a job; leave `mode` out and it picks scratch when most movable parts lie outside the
outline, else improve (`mode_reason` says why). Wait with `get_job {job, wait_s: 60}`, which returns early when the
stage changes and shows `progress`; never poll in a loop. `cancel_job` stops it and applies nothing. At `time_cap_s`
(default 120, up to 600) the best placement so far is applied and the result says `time_capped`. On a big board read
`get_lint_report {view: "summary"}` first. Its result lists `moved_refs`, `frozen` (parts kept in place, by reason),
`unplaceable`, the score before and after and `txn_state`. `rolled_back` means the step would have raised the
HARD count and was undone; `stale_state` means the board changed while the placer ran: read the flow and run
it once more. A board whose parts all carry copper has nothing to move: say so instead of retrying.

## Report

After each stage, one line: what is done, what comes next. At the end (current is null): which stages you did,
which were already done or skipped, what is left for the person, and that routing in KiCad comes next.
