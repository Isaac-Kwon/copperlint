# From schematic to placed board

Your schematic is done and you want a placed board. copperlint takes the board through ten stages, from the parts
of the schematic to a placement that passes KiCad's DRC, and shows at each moment which stage is next and how to do
it: in KiCad, in the copperlint window, on the command line or through a coding agent.

You can start at any stage. A stage's status is read from what is there (the board, the
[intent file](intent.md), the document store, the last lint and DRC), never from a record of what ran. A plan that
another planner wrote, parts you placed by hand, an outline drawn last week: all of them count the same as work
done here.

## The stages

| # | Stage | Done when | Who does it |
| --- | --- | --- | --- |
| 1 | Parts from the schematic | the board has parts and nets | you, in KiCad: Tools > Update PCB from Schematic (F8) |
| 2 | Board outline | there is one closed Edge.Cuts outline | you, in KiCad |
| 3 | Fab profile (optional) | the intent file names `project.fab_profile` | you |
| 4 | Datasheets (optional) | every IC part group has a stored datasheet | you: `copperlint documents add` |
| 5 | Plan | the intent file has entries | the [planner agent](planner.md), or a plan from elsewhere |
| 6 | Approve the plan | no proposed entry is left and the file has no errors | **you only**: `copperlint intent approve` |
| 7 | First placement | every movable part is on the board, every edge connector on its edge | the [placer](placer.md) |
| 8 | Clear the HARD findings | the lint report has no HARD finding | the placer, the [placer agent](placer-agent.md), or you |
| 9 | Edge connectors | the outline runs around each edge connector tab | you, in KiCad (offline: a placed copy) |
| 10 | DRC check | KiCad's DRC passes on this placement | copperlint runs `kicad-cli` |

Each status is one of: *done*, *to do*, *optional* (worth doing, nothing waits for it), *waiting* (an earlier
stage it needs is not done; the flow says which) or *skipped*. The **current** stage is the first one that is to do
or waiting. When none is left, the board is placed and checked, and routing in KiCad comes next.

New parts may sit anywhere beside the board after the update from the schematic: the first placement puts them on
it. An edge connector whose footprint carries its own Edge.Cuts tab (a PCIe or M.2 card edge) is placed on the
board edge with the tab facing out.

## Where you see it

**In the copperlint window.** The **Flow** tab lists the stages with their status; the current one is open. A line
under the header says what is next, on every tab. Buttons run what the window can do itself (the placer, DRC);
everything else comes with its command or prompt and a Copy button. Type your name once above the list to enable
**Skip this stage**.

**On the command line.**

```bash
copperlint flow BOARD.kicad_pcb            # where the board stands and how to do the next stage
copperlint flow BOARD.kicad_pcb --drc      # also run KiCad's DRC for the last stage
copperlint flow BOARD.kicad_pcb --json     # the same as JSON (schema copperlint/flow@0)
```

```text
  [done]  1. Parts from the schematic
              41 parts, 27 nets.
  [done]  2. Board outline
              The board has a closed Edge.Cuts outline.
  [opt ]  3. Fab profile
              No fab profile: the rule defaults are used for clearances.
  ...
> [todo]  5. Plan (design intent)
              No design intent yet: the placer would follow the rule defaults only.
  [wait]  6. Approve the plan
              Nothing to approve yet.
  ...
Next: Plan (design intent)
  - Plan with a coding agent:
      In Claude Code: /mcp__copperlint__plan_board (the copperlint-planner skill). It writes
      proposed entries only.
  - Import a plan made elsewhere:
      copperlint intent propose-merge --intent copperlint/design_intent.yaml --board BOARD.kicad_pcb
        --from PLAN.yaml --write
  - or skip it: copperlint flow BOARD.kicad_pcb --skip plan --by NAME
```

**Through a coding agent.** The MCP tool `get_flow` returns the same stages (without the window's buttons), and
`run_placer` runs the placer. The prompt `zero_to_placing` (in Claude Code: `/mcp__copperlint__zero_to_placing`)
walks an agent through the stages from wherever the board stands, and stops where you decide: it never approves
intent and never skips a stage. The skill `copperlint-flow` teaches the same; `copperlint install-skills` copies it.

## Starting in the middle

**A plan from another planner.** Any tool that writes a `copperlint/intent@0` file can make the plan. Bring it in as
proposed entries, then approve what you agree with:

```bash
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml          # show what changes
copperlint intent propose-merge --board BOARD.kicad_pcb --from PLAN.yaml --write  # merge it
copperlint intent approve --board BOARD.kicad_pcb --by "YOUR NAME" groups/BUCK anchors/J1
```

Nothing is approved on the way in: the merge takes entries marked `status: proposed` and refuses, with the reason,
any entry that arrives approved or would change an approved one. The `zero_to_placing` prompt takes the plan's path
as `plan_path` and does the merge at the plan stage.

**A board placed by hand.** The first placement is done once every movable part sits on the board; the flow goes
on with the HARD findings.

**Going on without a stage.** Fab profile, datasheets, plan, approval, edge connectors and the DRC check can be
skipped; parts, outline, placement and the HARD findings cannot. A skip is a person's action and records who and
when:

```bash
copperlint flow BOARD.kicad_pcb --skip plan --by "YOUR NAME" --note "rule defaults are enough here"
copperlint flow BOARD.kicad_pcb --unskip plan
```

Skips are kept in `copperlint/flow.yaml` beside the board (schema `copperlint/flow-state@0`). An agent session
cannot write it. A stage that is done stays done whatever the file says.

## The placer from the window or an agent

**Run the placer** (Flow tab, or `run_placer` for an agent) works on the board as it is in KiCad and sends the
result as one step: one KiCad commit, undone with one Ctrl+Z. Mode *scratch* places every movable part afresh (the
first placement); *improve* keeps the placement and lowers its cost.

- Locked parts, held parts (parts you moved in this session) and parts with copper attached stay where they are. A
  routed board therefore has little to move; the job result counts the parts kept and why (`frozen`).
- Parts you dropped beside the board (as after an update from the schematic) are parked, not held: the placer
  places them, and from then on an agent may move them too.
- The step is checked like any other: if it would raise the HARD count it is rolled back.
- If the board changes while the placer runs, nothing is applied and the job says so; run it again.

From the command line, `copperlint place BOARD -o COPY --mode scratch` writes a placed copy instead; see
[placer](placer.md).

## Edge connectors

A card-edge connector's tab adds board material outside the outline, so KiCad needs the board edge cut between the
tab's two ends. Once the connector sits on the edge, the edge-connectors stage lists those ends in board
coordinates: split the Edge.Cuts line there in KiCad and delete the piece between them. Offline,
`copperlint place ... --split-edge-tabs` does it in the placed copy.
