# Staged assembly of large boards

A board with many parts is too much for one placer run, and a small local model cannot handle it at once. Staged
assembly builds the board in pieces instead: small groups of parts are placed first, then the groups are put
together, then whatever is left.

## How it works

- **A plan, smallest to largest.** The plan is a list of *clusters*. The smallest are *leaves*: an IC with the parts
  a placement rule ties to it (its decoupling capacitors, load capacitors, input capacitor, feedback network, ESD
  parts, filters). Function builds the levels above: a regulator block, an analog channel, a power section. Parts that
  no rule ties to an IC are not forced into a leaf: they are built with their block, or placed last, in a fill step.
- **Bodies are elastic.** A staged cluster moves as one piece, but its parts may drift a little from their ideal spot.
  The slack is set per cluster and grows stage by stage. This is only a search limit: how far is too far is still
  decided by the lint (for example the decoupling-capacitor distance). A capacitor that has to sit farther away for a
  plane or a via gets a proposed per-part limit that you approve.
- **Staging beside the outline.** A cluster is first built beside the board outline, where there is room, and then put
  on the board. The exception is a cluster whose main part already sits on the board: it is built around that part
  where it stands, and its other parts that sit on the board stay where they are. When the parts on the board were
  put there at random, the plan's `placement: untrusted` places every movable part afresh, leaving only locked, held
  and routed parts where they are (see [planning](planning.md#when-the-parts-sit-anywhere)).
- **Every step is checked.** Each step is one undoable change (one undo in KiCad). If it would raise the number of
  HARD findings, it is rolled back. Locked and held parts are never moved. Only the total counts, so a step that
  clears more HARD findings than it adds still applies. The card then names the findings it adds (`new_hard_refs`,
  also on each floor candidate's row) and its note says how many; the step's log entry carries `new_hard`, and the
  summary counts such steps under `new_hard`.
- **Compaction.** After the last floor step and before the fill, a compact step pulls the placed bodies (a staged
  cluster moves as one piece) closer together. Each body, the farthest from the centre first, tries grid-snapped steps
  toward the centre of the parts on the board and toward the bodies it shares pins with, and a step is kept only when
  no HARD count or magnitude rises and the placer's objective falls. Locked, held and routed parts and other fixed
  bodies stay where they are, and every body stays in its region. It uses no random numbers and has a work budget
  (`work.compact_budget`, 0 turns the step off), so the same board, plan and seed still give the same board. It works
  on what PLACE-SPREAD measures (the hull around the free parts against the area they need); it does not promise that
  the rule passes.
- **Routed parts stay.** A part with a track end or a via on one of its pads is held by its copper: no step moves it,
  because its tracks would stay behind. Only copper of the pad's own net counts, and a track only on the pad's own
  copper layer (a via or a through-hole pad spans every layer). Stray copper, or another net's copper, under a pad
  holds nothing, so a part a step puts over it can still move in later steps. Tracks of its own nets do not hold it
  either when a step put the part onto them: the run made that contact, so later steps may still move it. A track you
  draw to such a part afterwards, or moving it by hand, makes its copper hold it again. The standalone placer behaves
  the same way (`--move-routed` is off by default). Each step card lists the routed parts of that step, and the
  summary counts them. Unlike the placer, staged assembly has no switch to move them: to let the run move a routed
  part, delete its tracks and vias in KiCad first.
- **A fully routed board stops early.** When the tracks hold every part the run could move (every part with a net,
  except locked, held and mechanical parts), no step has anything to do. The run stops with `copper` instead of
  walking through empty steps: the card says *N parts stay where their tracks hold them; remove those tracks in KiCad
  to let them move*, `auto` and the command line report `stopped: copper`, and a step answer is refused. On a routed
  board this is the usual case. An anchor step that still has a part to put on its anchor runs first.

The plan is a file, `copperlint/assembly.yaml`, beside the design intent. It is not design intent and needs no
approval. Writing the plan changes nothing on the board.

## Who makes the plan

The grouping comes from a planner, usually an LLM: Claude Code over MCP, or the AI chat in the *Planner* role. It
reads the project documents and the netlist graph, checks the whole grouping (blocks, function groups, their
members, the order, regions and notes) and then writes it in one call. [Planning a large board](planning.md) walks
through it. The automation does only the small parts inside the planner's groups: it gathers decoupling capacitors,
regulator parts and parts on dedicated pins under their IC. It never moves a part out of the group the planner put
it in. Parts that no group names stay loose and are listed as *unassigned*, so nothing is dropped silently.

When no planner is at hand (the command line, tests), the automatic proposal makes the whole plan instead: one leaf
per IC with the parts a rule ties to it, blocks from approved intent entries and from the schematic's sheets. A sheet
block that is too large to build as one piece (too many parts outside its leaves, or too wide for the board) is split
along the ICs it holds; each part goes with the IC it is wired to most, and the note of each new cluster says why.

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

## The steps of a run

A run goes through the plan in a fixed order. Each step shows a *card*: the step, what the search found and the
answers it takes.

| Step | Does | Answers |
| --- | --- | --- |
| anchor | puts anchored parts on their anchors and edge connectors on the board edge | accept, skip |
| stage | builds one cluster as one piece beside the board | accept, retry, split, merge into another cluster, skip |
| floor | offers sites on the board for that piece | choose a site, retry, split, skip |
| compact | pulls the placed bodies closer together (once, after the last floor) | accept, skip |
| fill | places the loose parts | accept, retry, skip |
| refine | runs the placer over the whole board to polish it | accept, retry, skip |

Stage and floor repeat for each cluster in the plan's order. *Retry* searches again with another seed, *split* halves
a leaf or dissolves a block into its children, *skip* leaves the cluster to the fill.

`auto` answers with the default policy, which needs no model:

- anchor, compact and refine: accept;
- stage: accept when the cluster has no HARD finding; otherwise split a block or a cluster of three or more parts,
  and skip the rest;
- floor: choose the first site that adds no HARD finding; with none, retry once pushing placed parts aside, then split
  a block or skip a leaf;
- fill: accept, or retry once with the placed clusters a little looser when it adds HARD findings; when a region
  has no room for its parts, wait for you;
- a leaf's stage or a floor that its work budget or safety stop cut short is retried; after three failed answers on
  a cluster the policy only splits or skips.

The order in which the floor steps take the clusters is the plan's order by default (`place.floor_order: plan`). With
`place.floor_order: connected` (a plan parameter, opt-in) the next cluster after those with a pinned seed or a large
part is the one that shares the most pins with what is already placed, which tends to shorten the nets between groups
(the HPWL rule). The default is unchanged and the parameter is part of the plan hash only when it is set.

`auto` stops when the plan is done, after the number of steps you gave, or when a step waits for you (`stopped:
needs_person`) or copper holds every part (`stopped: copper`).

## Regions

A region in the plan (a corner, an end of an edge, a band along an edge, or any polygon) holds the group that names it
and every group under it ([planning](planning.md#4-give-groups-a-region) shows how to write one). The run keeps each
part's courtyard inside its region in every step; for a connector that overhangs the board edge on purpose, only the
part of it inside the board's bounding box is checked. When a region is too small for what it holds, the step says so
and the fill waits for you rather than place a part outside. The summary lists the parts that lie outside their
regions.

## Room for tracks between parts

The steps do not pack parts courtyard to courtyard: they ask for the width of one track plus its clearance
between neighbouring courtyards, so that a track fits between the pads of two parts instead of changing layers. Both
numbers come from the Default net class of the KiCad project beside the board; without a project the gap is 0.4 mm. It is a preference, not a limit: where a
decoupling capacitor has to sit close to its pin, or the board is full, parts end closer. The value is the plan
parameter `place.part_gap_mm` (0 packs as tightly as the HARD rules allow). A `gap_mm` your intent sets for the rule
DFA-SPACE is used instead. The [placer](placer.md) keeps the same gap when you run it on the assembled board, so it
does not close the room again. Lint reports do not change: DFA-SPACE itself still asks for no extra gap by default.

## Same input, same board

Every step has a *work budget*: the most candidate placements its search may try (scaled by the number of parts for
the fill and the refine). A search ends when it is done or its budget is spent, not when a time runs out (except
for the safety stop below). The same board, plan and seed therefore give the same board on any machine and
under any load; a faster machine only gets there sooner. The budgets are plan parameters:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `split.stage_budget` | 200000 | candidates each placer run of a stage may try |
| `place.settle_budget` | 50000 | candidates each settle of a floor candidate may try |
| `work.compact_budget` | 20000 | candidates the compact step may try; 0 turns the step off |
| `work.fill_budget` | 400000 | candidates the fill may try, at least |
| `work.refine_budget` | 1000000 | candidates each placer run of the refine may try, at least |
| `work.part_budget` | 4000 | the fill and refine budgets grow to this many candidates per part they handle |
| `split.stage_time_cap_s` | 3600 | wall-clock safety stop of a stage or floor step, seconds |

Behind every step sits a wall-clock *safety stop* that only ends a search gone astray: `split.stage_time_cap_s` for
a stage or floor step, a fixed hour for each placer run of the fill and the refine. When it fires, the step still
applies the best result it found, but that result depends on the machine's speed and load, so it is not
reproducible. It is never silent: the card says *stopped by time (not
reproducible)* and has `time_capped: true`, the step's log entry is marked, `get_assembly view=summary` counts such
steps under `time_capped`, and `auto` lists them under `time_capped`. Retry the step; if a stage or floor step keeps
hitting the safety stop, raise `split.stage_time_cap_s`. For such a step the card id also depends on the result: if
the step is prepared again (say after you undo a change), the search may end differently and the card gets a new id,
so the chat shows it as a new card and refuses an answer to the old one.

A plan file written before the work budgets carries `split.stage_time_cap_s: 30`, which was the stage's normal stop
then: the old default, written into every plan, not a choice. A plan with exactly 30 and no `work` group is therefore
read as the 3600 s safety stop, and `get_assembly view=summary` says so under `notes` (*old 30 s stage limit read as
the 3600 s safety stop*). The plan file is not rewritten: it keeps its bytes and its plan hash. To keep a 30 s stop on
purpose, write the `work` group too (even at its defaults, `{"op": "params", "params": {"work": {}}}`; the plan then
keeps it) or another value such as 31.

## Answering steps: the chat, the window and you

Besides Claude Code, two places run the steps:

- The **Assembler** role of the [AI chat](ai-chat.md#assembler) lets a small local model answer one card at a time
  by picking a number from a short menu.
- The **Assembly** tab of the window shows the plan, the current card and its answers, draws clusters on the board
  picture or in KiCad, and lets copperlint decide a number of steps.

A step waits for a person when a model failed on it twice, or when a region has no room for the parts it holds.
Neither a model nor the default policy can answer it. The chat and the Assembly tab show it with one button per
answer, copperlint's own pick marked; *Let copperlint decide the rest* sends that pick as your answer and lets the
policy go on until the next step that needs you. Only a person logged in to the copperlint window can send such an
answer, never an MCP client or the chat's model.

Each answer names the card it was given on (`card_id`). The card id changes when the board, the plan or the held
parts change, so an answer to a card that is no longer current is refused and the current card is shown instead.
[AI chat](ai-chat.md#a-step-that-waits-for-you) has the details and what this does and does not protect against.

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
| `--candidates N` | assemble the board N ways (1 to 8), route each and keep the one that routes best (see below) |
| `--candidates-lns` | route the candidates with the large-neighbourhood search, as `copperlint route --lns` does |
| `--overwrite-copy` | replace an existing output copy |

The exit code is 0 when no HARD finding involves a movable part, 1 when one does, and 2 for a usage or input error.

### Several candidates

```bash
copperlint assemble BOARD.kicad_pcb --out build/assembled --candidates 4
```

The first candidate is the assembly as it runs without the option. For each further one, copperlint takes the finished
blocks of the first, arranges them on the board anew for short wires (a small floorplan, a different seed each time)
and assembles again with each block searched first near its place in that floorplan. A block with a locked or anchored
part, or with a region, stays where it is, and a block that finds no clean site near its place is placed as usual.

Every candidate is then routed. The one kept is the first in this order: the run finished, fewest HARD findings, fewest
open connections, lowest SOFT cost of the routed copy. The ordinary assembly is one of the candidates, so the kept
board never leaves more connections open than it does with the same routing options, unless the other one removes a
HARD finding. The report lists all of them, and `candidates/0`, `candidates/1`, ... in the output folder hold the
placed and the routed copy of each.

This takes several times as long as one assembly, because each candidate is assembled and routed; up to four run at
the same time. Judge with `--candidates-lns` when you will route with `--lns`: the order can differ.

## In the flow and in the window

The *assemble* stage of [the flow](flow.md) sits between the approval of the design intent and the first placement.
It is optional on boards with fewer than 80 movable parts and *todo* from 80 on, until every cluster is placed or
skipped. When many parts change in KiCad at once (for
example after *Update PCB from Schematic*), the window shows a banner and copperlint does not move them until you
choose: hold them where they are, or leave them movable.
