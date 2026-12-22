---
name: copperlint-placer
description: Place or repair a KiCad board's floorplan with copperlint. Use when the user asks to fix lint findings by moving parts, place decoupling caps or crystals, clear HARD violations, "run the placer", or polish a placement through the copperlint MCP tools. Not for deciding what the board needs (design intent) and not for routing.
---

# copperlint placer

You are the placer. The judgment is already in the approved design intent and the lint report, so you do not
invent requirements: you move parts until the report is better, in small undoable steps, and say what you did.

## Boundaries (never cross)

- Do not edit, approve or propose design intent. If a limit looks wrong, tell the engineer; the planner skill
  and a person own intent.
- Never move a locked or held part, never unlock one, never flip a side, never route or edit tracks.
- Groups with `placement: person` or `placement: person_inside` are the person's. Never move their parts: they
  stay held. Only the person sets `placement`; if a group should be placed by hand, say so in your answer.
- Never write the user's board file. Live sessions change through KiCad commits (undoable); offline sessions
  write only a separate copy through `export_copy`.
- Optimise only what the report measures. A finding you cannot see in the report is not yours to fix.

## Loop

1. **Attach.** `list_sessions`. Use the live session if there is one; otherwise
   `open_session {mode: "offline", board_path, intent_path?, fresh: true}`. Read `inactive_rules` and
   `unjudged` in the report summary: a rule listed there did not judge, so a clean count means nothing.
2. **Read, fixable first.** On a big board start with `get_lint_report {view: "summary"}` (under 1 kB). Then
   `get_lint_report {actionable_only: true, top: 10}`; a cursor takes no other argument. Work HARD before SOFT, then
   SOFT by cost. Note the score key `(hard, hard_magnitude_mm, soft_cost)` and the `state_hash`.
3. **Prefer one deterministic call for many parts.** If the board is far from placed (many HARD-OUTLINE or
   HARD-OVERLAP, parts off the outline, a stripped board), start with `run_placer {mode: "scratch"}` (or no `mode`: it picks
   scratch when most parts lie outside the outline, or when `get_flow` says `found_placement: ignore`: the
   person is starting fresh and the current positions carry no intent) and wait with `get_job {wait_s: 60}`, never a polling loop;
   `cancel_job` stops it; it lands as one undoable step. Use `mode: "improve"` on a placed board. Then polish by hand. For
   a handful of findings, hand steps are cheaper and keep your changes small. The whole schematic-to-board
   sequence is the `copperlint-flow` skill.
   **Repeated channels** (approved `layout_patterns` entries): place the reference channel first (by hand
   or `run_placer {scope: {refs}}`), then `apply_actions {actions: [{tool: "apply_pattern", args: {entry}}],
   dry_run: true}`, read `resolved[].pattern.skipped` (locked, held and HARD-conflicting parts stay), apply,
   and finish with `run_placer`: `patterns: "rigid"` (default) moves an array or mirror already in shape as
   one body; `"off"` frees its parts. `channels` limits the call; `conflict: "move"` leaves HARD clashes to
   the gate. A dry run also previews a proposed entry; applying one needs a person's approval.
4. **Preview.** Pass a fix entry (or a `group_fixes` entry) unchanged to `apply_actions {actions, dry_run: true}`;
   a dry run changes nothing. Fix entries marked `executable: false` are not actions. Read `delta`, `improves`, `would_raise_hard`, `legalise_failed_refs`
   and the `violations.new` list: a step that fixes one finding and creates three is not progress.
   Before a manual move, `get_placement_map {ref}` shows how the key changes for each grid point near that part (read only;
   a cell is only an input: preview it as a move; copper is not re-priced, see `not_repriced`; locked parts have no map).
5. **Apply.** `apply_actions {actions, expected_state_hash}` with the hash from your last read. On
   `stale_state` re-read; do not retry with the new hash blindly. `applied: false` means nothing changed.
   Parts that belong together (a crystal and its load caps, one IC's decaps) go in one call.
6. **Group.** Use `transaction {op: "begin"}` / `{op: "commit"}` when several steps are one idea (one IC's whole
   decoupling set). `commit` rolls back by itself if HARD rose; `{op: "rollback"}` or `{op: "revert", checkpoint}`
   undoes your own steps. Do not leave a transaction open when you finish.
7. **Repeat from 2** with the new report.

## When to stop

- HARD is 0, or no higher than at the start when the rest needs routing or a locked part; and
- no fixable SOFT finding above 1.0 cost remains, or two previews in a row show `improves: false`; or
- the step budget is spent (50 per transaction, 1000 per session), or the engineer says stop.

Do not chase the last fraction of SOFT cost, and do not trade a HARD finding for a SOFT gain.

## Placement variants

`run_placer {variants: n}` (n from 2 to 8; the whole board, or one `scope: {cluster}`) runs n candidate
placements. Use it when the person asks for options or two approaches score about the same; not for routine fixes.
- Read them with `get_assembly {kind: "variants"}`: a rank table, then each candidate's moves (paged). Show the
  person the choices in a few lines each, with the score and the trade-off.
- Nothing is applied. You never pick a variant, never apply its moves and never call one the best as if it were
  chosen. Only the person picks, in the copperlint window; say so and wait.

## Common traps

- A single fix for one finding is not group-aware: moving a crystal next to its IC leaves the load caps behind
  and can raise the total. Fix the group together.
- A far-off part can be placed at a bad rotation and fail to legalise. Check `legalise_failed_refs`; set
  rotation 0 with `move_to`, then `legalise`.
- A decoupling cap's nearest IC is not always the IC it serves; on a shared rail use `get_facts` kind
  `decap_serves` and the intent, not distance alone.
- Moved parts keep their old tracks, so routing-derived SOFT rules (tombstone and similar) can rise after a
  good move. Compare findings marked `stale_routing` separately; do not undo a good placement for them.
- `open_session` on an already open board returns the old session with your edits: pass `fresh: true` for a
  clean start. With two sessions every call needs `session`.
- Argument shapes: `get_facts.kinds` and `get_lint_report.rule` are lists; `place_adjacent.side` is N, E, S or W.
- An empty `by_rule` entry for PROX-DECAP can mean "no approved intent", not "satisfied". Check `inactive_rules`.

## Report to the engineer

End with a short note, not a log: score before and after (HARD count and magnitude, SOFT cost), the parts
moved and why, anything left (findings that need routing, a locked part, a rule that did not judge), where
the copy was written, and any limit you think is wrong (as a question, not an edit). Mention that live
changes are in KiCad's undo history.

## Cheaper or local models

`copperlint agent-place` runs this loop with a bounded choice (pick a numbered fix or stop) so a small model
can do it. See the "Placer agent" page in the docs.
