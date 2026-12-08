# Why copperlint

## The problem

Coding agents can already draw a schematic, pick parts and check them with ERC, netlists and SPICE. The PCB layout
that follows is where they stall. The judgments that make a board work are rarely written down. Engineers carry
them in their heads: keep this decoupling capacitor at that pin, keep the hot loop small, keep digital return current
away from the ADC input, put the reference where the board does not bend. An AI asked to "lay out the board" has
nothing to check its work against, and neither does the engineer who has to review it.

copperlint starts from one claim: **everything an engineer judges in floorplanning and routing can become a criterion a
machine checks.** Once those criteria exist, the layout work can be split, automated and reviewed.

## Principles

### 1. The lint is the single source of truth

Every placement and routing rule lives in the lint, with a stable ID, a measured value, a limit and the source of that
limit. No rule exists only inside a solver, a prompt or an agent's reasoning. Whatever places the parts, whether a
person, an agent or the solver, is judged by the same report. A judgment that a machine cannot check yet still
appears in every report as a MANUAL item until a person attests it, so nothing is silently left out.

### 2. Plan with judgment, place with the lint

Deciding *what the board needs* and *moving parts until it has it* are different jobs, and copperlint keeps them apart:

| | Planner | Placer |
| --- | --- | --- |
| Question | What must hold on this board, and how strictly? | Where does each part go so that it holds? |
| Works from | Schematic, datasheets, application notes, the engineer's goals | The approved intent and the lint report |
| Output | Design intent: groups, anchors, limits, constraints, each with evidence | Moves, rotations, flips, as undoable steps |
| Typical actor | A capable coding agent with the engineer | The deterministic placer, a cheaper or local model, an agent, a person |
| Cost profile | Few calls, much reasoning | Many small steps, fast feedback |

The planner is where datasheets are read: a converter's data sheet may ask for a tighter decoupling distance than the
general default, and the planner records that as a per-instance limit with a citation. Defaults cover the general case;
the planner adapts them to the real parts.

The placer needs no judgment of its own, because the judgment is already in the approved intent and the lint.
This is what lets the expensive reasoning happen once, while the repeated work is done by something cheap and
predictable, and lets you swap one placer for another and compare them on the same score.

### 3. The engineer approves; the tools propose

Agents, proposers and the label miner only *propose* intent entries, each with the evidence behind it. A proposal
changes no lint result until a person approves it, and an agent never edits an approved entry. Live changes in KiCad
are commits you can undo, a step that would add a HARD violation is rolled back, locked footprints are never moved,
and your board file is never written directly: offline output always goes to a separate copy.

### 4. Honest numbers

A finding says what was measured, against which limit, and where the limit came from. A number without a verified
source is labelled `(heuristic)` or must be given as input. A check that cannot measure something reports an unknown
instead of passing it. Reports are deterministic: the same inputs give a byte-identical report, so a change in the
report always means a change in the board or the rules.

### 5. Visible in KiCad, local to your machine

Review happens where the board is: findings as overlays in KiCad, the dashboard on a second screen, selection
synced both ways. Everything runs on your machine; board data goes nowhere except to an LLM endpoint you
configured yourself.

## How the pieces map to the principles

```text
 datasheets, goals ──> Planner (agent + engineer) ──> design intent (proposed)
                                                          │  engineer approves
                                                          v
 board ──> facts ──> LINT  <── approved intent + fab profile
                      │  score, findings, fixes
                      v
              Placer (solver / agent / person) ──> undoable steps in KiCad, or a separate copy
```

- [Design intent](guide/intent.md) is the planner's output and the engineer's approval; the
  [planner agent](guide/planner.md) is the one that proposes it.
- [Lint and reports](guide/lint.md) is the single source of truth.
- The [placer](guide/placer.md), the [placer agent](guide/placer-agent.md) and the
  [MCP tools](guide/daemon-mcp.md) are interchangeable placers.
- The [KiCad plugin and dashboard](guide/plugin-dashboard.md) are where the engineer watches and reviews.
- To try it on a board, start with the [quickstart in KiCad](guide/quickstart-kicad.md).
