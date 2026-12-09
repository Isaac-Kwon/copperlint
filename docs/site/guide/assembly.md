# Staged assembly of large boards

A board with many parts is too much for one placer run, and a small local model gets no foothold on it. Staged
assembly builds the board in pieces instead: small groups of parts are placed first, then the groups are put
together, then whatever is left.

## How it works

- **A plan, smallest to largest.** The plan is a list of *clusters*. The smallest are *leaves*: an IC with the parts
  a placement rule ties to it (its decoupling capacitors, load capacitors, input capacitor, feedback network, ESD
  parts, filters). Function builds the levels above: a regulator block, an analog channel, a power section. Parts that
  no rule ties to anything are not forced into a leaf; they are placed last, in a fill step.
- **Bodies are elastic.** A staged cluster moves as one piece, but its parts may drift a little from their ideal spot.
  The slack is set per cluster and grows stage by stage. This is only a search limit: how far is too far is still
  decided by the lint (for example the decoupling-capacitor distance). A capacitor that has to sit farther away for a
  plane or a via gets a proposed per-part limit that you approve.
- **Staging beside the outline.** A cluster is first built beside the board outline, where there is room, and then put
  on the board. The only exception is a cluster whose main part is locked, held or routed: it is built around that
  part where it stands.
- **Every step is checked.** Each step is one undoable change (one undo in KiCad). If it would raise the HARD count, it
  is rolled back. Locked and held parts are never moved. The check counts: a step that clears more findings than it
  adds still applies, so the card names the HARD findings it would add (`new_hard_refs`, a floor candidate's row too)
  and its note says how many, the step's log entry carries `new_hard`, and the summary counts such steps under
  `new_hard`.
- **Routed parts stay.** A part with a track end or a via on one of its pads is held by its copper: no step moves it,
  because its tracks would stay behind. Only copper of the pad's own net counts, and a track only on the pad's own
  copper layer (a via or a through-hole pad spans every layer). Stray copper, or another net's copper, under a pad
  holds nothing, so a part a step puts over it can still move in later steps. Nor do tracks of its own nets that a
  step put the part onto: the run made that contact, so later steps may still move it. A track you draw to such a part
  afterwards, or moving it by hand, makes its copper hold it again. The placer does the same (`--move-routed` is off
  by default). Each step card lists such parts of the step, and the summary counts them.
  There is no switch to move them anyway: to let the run move a routed part, delete its tracks and vias in KiCad
  first.
- **A fully routed board stops at once.** When the tracks hold every part the run could move (every part with a net
  that is not locked, held or mechanical), no step has anything to do. The run stops with `copper` instead of
  walking through empty steps: the card says *N parts stay where their tracks hold them; remove those tracks in KiCad
  to let them move*, `auto` and the command line report `stopped: copper`, and a step answer is refused. On a routed
  board this is the usual case. An anchor step that still has a part to put on its anchor runs first.

The plan is a file, `copperlint/assembly.yaml`, beside the design intent. It is not design intent and needs no
approval. The board file is never written by it.

## Who makes the plan

The grouping comes from a planner, usually a coding agent such as Claude Code. If an agent helped design the circuit,
it already knows what each part is for. The planner first reads the project documentation, the datasheets and the
schematic. Then it writes the whole grouping in one call: blocks, function groups, their members, the order, slack and
notes. The automation does only the small parts inside the planner's groups. It gathers decoupling capacitors,
regulator parts and parts on dedicated pins under their IC. It never moves a part out of the group the planner put it
in. Parts that no group names stay loose and are listed as *unassigned*, so nothing is dropped silently.

When no planner is at hand (the command line, tests), the automatic proposal makes the whole plan instead.

## Reviewing the plan (optional)

You may read the plan and mark it *reviewed* in the copperlint window. The run never waits for this. If you tell a
coding agent to go on without a review, it records the review as *skipped* with its own name. Only you can set
*reviewed*. The plan shows which of the two it is.

## With Claude Code over MCP

Claude Code (or any MCP client) plans and runs the assembly with four pieces:

- `get_assembly` reads the plan: the proposal, the plan, one cluster, the current step as a small *card*, a summary.
- `propose_assembly` writes the plan. `start: planner` with `plan` takes the planner's whole grouping in one call
  (YAML text or an object; members by reference). `fill` (on by default) lets the automation form the small leaves
  inside each group. The answer lists the unassigned parts. `start: proposal` writes the automatic draft instead.
  Edit operations change a plan later, up to 200 in one call, checked as one sequence: add, remove (the members go to
  the parent block), move members, merge into another cluster, nesting, order, regions, slack, and a note on why. Use
  `dry_run` to check without writing. Pass `expected_doc_hash` so that an edit made in the meantime is not
  overwritten.
- `assembly_step` answers the current card: accept, choose one of the candidates, retry, split, merge into another
  cluster, or skip. `auto` runs the default policy for a number of steps.
- The prompt `assemble_board` (in Claude Code: `/mcp__copperlint__assemble_board`) walks through all of it.

The default policy needs no model: it accepts a stage with no HARD finding, retries up to three times, splits a large
cluster that will not fit, and skips what it cannot place. A cluster that fails twice for a model asks you.

## Regions

A region in the plan (a corner, an end of an edge, a band along an edge, or any polygon) holds the group that names it
and every group under it. The run keeps each part's courtyard inside its region in every step; a connector that hangs
over the board edge on purpose counts only with what of it lies inside the board's bounding box. When a region is too small for what it
holds, the step says so and the fill waits for you rather than place a part outside. The summary lists the parts that
lie outside their regions.

## Same input, same board

Every step stops on a *work budget*: the number of candidate placements its search may try, scaled by the number of
parts for the fill and the refine. The same board, plan and seed therefore give the same board on any machine and
under any load; a faster machine only gets there sooner. The budgets are plan parameters:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `split.stage_budget` | 200000 | candidates each placer run of a stage may try |
| `place.settle_budget` | 50000 | candidates each settle of a floor candidate may try |
| `work.fill_budget` | 400000 | candidates the fill may try, at least |
| `work.refine_budget` | 1000000 | candidates each placer run of the refine may try, at least |
| `work.part_budget` | 4000 | the fill and refine budgets grow to this many candidates per part they handle |
| `split.stage_time_cap_s` | 3600 | wall-clock safety stop of a stage or floor step, seconds |

Behind every step sits a wall-clock *safety stop* that only ends a search gone astray: `split.stage_time_cap_s` for
a stage or floor step, a fixed hour for each placer run of the fill and the refine. When it fires, the step still applies the best result it found, but that result depends
on the machine's speed and load, so it is not reproducible. It is never silent: the card says *stopped by time (not
reproducible)* and has `time_capped: true`, the step's log entry is marked, `get_assembly view=summary` counts such
steps under `time_capped`, and `auto` lists them under `time_capped`. Retry the step, or raise its work budget if it
needs more. Such a card's id also names its result: prepared again (say after you undo a change), the search may end
elsewhere, and the card then gets a new id, so the chat shows it as a new card and refuses an answer to the old one.

A plan file written before the work budgets carries `split.stage_time_cap_s: 30`, which was the stage's normal stop
then: the old default, written into every plan, not a choice. A plan with exactly 30 and no `work` group is therefore
read as the 3600 s safety stop, and `get_assembly view=summary` says so under `notes` (*old 30 s stage limit read as
the 3600 s safety stop*). The plan file is not rewritten: it keeps its bytes and its plan hash. To keep a 30 s stop on
purpose, write the `work` group too (even at its defaults, `{"op": "params", "params": {"work": {}}}`; the plan then
keeps it) or another value such as 31.

## The chat assembler role

The chat in the window will get an assembler role that uses the same tools, so a local model can work through a plan
one small card at a time. It is not available yet.

## On the command line

```bash
copperlint assemble BOARD.kicad_pcb --out build/assembled
```

The command works offline on a separate copy. It never writes the source board, and it refuses an output folder that
is the board's own folder. It makes a plan with the proposer when there is none (or with `--propose`), runs the default
policy, and writes into the output folder:

- the placed copy of the board;
- the plan, `copperlint/assembly.yaml`;
- a short report, `assembly-report.md` and `assembly-report.json`: steps, skipped clusters, HARD findings before and
  after, and time. `time_capped` is true when `--time-cap` stopped the run or a step's safety stop cut it
  (`steps.time_capped` counts those steps); the result is then not reproducible.

| Option | Meaning |
| --- | --- |
| `--plan PATH` | use this plan (default: `copperlint/assembly.yaml` beside the board, if there is one) |
| `--propose` | ignore any plan file and make a new proposal |
| `--policy default` | the step policy (the only one so far) |
| `--max-steps N` | stop after N steps |
| `--seed N` | seed of the plan; the same seed gives the same result |
| `--time-cap S` | stop starting new steps after S seconds (the result is then not reproducible) |
| `--intent PATH`, `--fab NAME` | design intent and fab profile, as for `copperlint place` |
| `--overwrite-copy` | replace an existing output copy |

The exit code is 0 when no HARD finding involves a movable part, 1 when one does, and 2 for a usage or input error.

## In the flow and in the window

The *assemble* stage of [the flow](flow.md) sits between the approval and the first placement. It is optional below 80
movable parts and *todo* above, until every cluster is placed or skipped. When many parts change in KiCad at once (for
example after *Update PCB from Schematic*), the window shows a banner and copperlint does not move them until you
choose: hold them where they are, or leave them movable.
