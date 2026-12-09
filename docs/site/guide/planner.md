# Planner agent

copperlint splits layout work into *planning* and *placing* (see [why copperlint](../philosophy.md)). The planner
is the agent that decides what the board needs: it reads the schematic facts and the datasheets, and writes
[design intent](intent.md) that a person approves. The placer, which moves parts, comes later and works from
what you approved.

## What the planner does

1. Opens the board (offline, it never writes your file) and reads the parts, the stored datasheets, drafts
   from the proposers and the rules that could not judge something.
2. Picks the critical parts: converters, references, regulators, clocks, connectors, sensitive analog.
3. Asks you to add the datasheet of each one, then reads the layout pages.
4. Turns guidance into entries: groups, anchors, per-part limits and constraints, and the mixed-signal sections
   (`data_converters`, `references`, `ground_domains`, `clocks`, `regulators`, ...). Every limit carries a
   citation: the document, the page and a quote copied from it. copperlint checks that the quote is on the page
   and holds the number, and refuses the entry otherwise.
5. Writes them as `status: proposed` and tells you which to approve first and why.

It never approves, never edits an approved entry, never moves a part and never downloads documents. A value
the datasheet does not give is left as a question to you, or marked `(heuristic)` where it is only a structural
choice; the rule defaults stay in force meanwhile.

On a large board (80 or more movable parts) the planner also writes the assembly plan: which parts are built
together, in which order, and where on the board they go. See [planning a large board](planning.md).

## Install the skill

The repository ships a skill for Claude Code (other agents can read the same files). The easiest way: in the
copperlint window open the **Agents** tab, press *Connect a coding agent* and then *Install the skills* and *Add
copperlint to Claude Code*. From a terminal, install it into your skills folder:

```bash
copperlint install-skills            # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir
copperlint install-skills --dest DIR --force   # --force overwrites the files of a skill that exists
```

An existing skill is skipped unless you pass `--force`. The skill is
`copperlint-planner`; it triggers on requests such as "plan this board", "propose design intent" or "read the
datasheet for layout limits".

## Connect Claude Code

The Agents tab of the window does this with one button (see above). From a terminal:

```bash
claude mcp add copperlint -- copperlint mcp-stdio
```

`copperlint mcp-config` prints the configuration for other clients. The server offers the planner tools
(`get_planner_context`, `propose_intent`) and the prompt `plan_board`, which takes the arguments `session_id`,
`board_path` and `focus`. In Claude Code, `plan_board` appears as a slash command of the server. See
[daemon and MCP](daemon-mcp.md).

## A first prompt

With KiCad closed or open, in the folder of your project:

```text
Plan this board with copperlint: board.kicad_pcb. Start with the ADC and its reference.
List the critical parts and which datasheets you need; I will add them.
```

or use the prompt: `/mcp__copperlint__plan_board` with `board_path` and `focus`. Add each datasheet when asked: in
the window's Flow tab press *Add datasheets*, then *Add its PDF* beside the part and pick the file you downloaded.
From a terminal:

```bash
copperlint documents add ads1115.pdf --mpn ADS1115
```

## What a good proposal looks like

- Few entries, each with a reason. A cited limit differs from the rule default for a stated cause.
- Every limit and constraint has `citations` with a page and a quote you can open and read.
- Roles (converter pins, reference, ground domains, clocks) follow the pin table of the datasheet, not only net
  names.
- Guesses are labelled `(heuristic)`; missing numbers are listed as required input instead of invented.
- The closing message names what to approve first, what is uncertain and what is missing.

## Review and approve

The proposal is a file, by default `copperlint/design_intent.yaml` beside the board. Proposed entries change no
lint result. In the window's Flow tab, *Review and approve the plan* shows each proposed entry with its reason, the
pages it cites and what the check found; tick what you agree with and press *Approve selected*. From a terminal:

```bash
copperlint intent check   --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint documents cited --intent copperlint/design_intent.yaml --board board.kicad_pcb
copperlint intent approve --intent copperlint/design_intent.yaml --board board.kicad_pcb \
    --by "Your Name" limits/U1_REF_DECAP groups/BUCK
```

`documents cited` lists which entries cite which pages, so you can open the page and read the quote. Approve
what you agree with; edit or delete the rest in the file. Once entries are approved, run the placer (the
`place_board` prompt, the MCP loop or `copperlint place`), and the report judges the board against them.

A full session with real tool output is in `examples/planner/` in the repository.
