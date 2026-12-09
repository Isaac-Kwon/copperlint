# Planning a large board with an LLM

A board with 80 or more movable parts is placed in steps: [staged assembly](assembly.md) places small groups of
parts first, then the blocks made of them, then the rest. Which parts form a group, in which order the groups go on and
where on the board they belong is the *assembly plan*. An LLM planner writes it: Claude Code (or another coding
agent) over MCP, or the AI chat in the copperlint window in the *Planner* role. This page walks through how the
planner does it, so you know what to ask for and what to check.

The plan is a file, `copperlint/assembly.yaml`. It is not [design intent](intent.md): it needs no approval, it
changes no lint result and it never writes the board file. It only tells the assembly run where to search. The
lint still judges whether a part is too far from its IC.

## Before you start

- **Claude Code.** Connect it and install the skills (see [daemon and MCP](daemon-mcp.md)). The
  `copperlint-planner` skill follows the procedure below. If [stage tool sets](daemon-mcp.md#stage-tool-sets)
  are on, connect Claude Code with the `planner` profile.
- **The chat in the window.** Choose the *Planner* role (see [AI chat](ai-chat.md)). A large board's plan needs a
  long context (32 k tokens or more); a hosted model such as the Claude API does this better than a small local
  model.
- **Your documents.** Put the design notes, the README and the datasheets of the main parts in the project
  folder (or add the datasheets with *Add datasheets*). The planner reads them; the more it knows about what
  each part is for, the better the grouping.

A first request can be as short as this:

```text
Make the assembly plan for board.kicad_pcb with copperlint. Read the project notes first.
The input BNCs are on the right edge and the USB connector is on the left edge.
```

## The procedure

The planner groups the parts from the documents and the netlist, never from where they sit now. If the parts lie
at random (as after *Update PCB from Schematic*), tell it so: see [when the parts sit
anywhere](#when-the-parts-sit-anywhere).

### 1. Read the project documents

`get_project_docs` reads the documents in the board's project folder: Markdown, text, reStructuredText,
AsciiDoc, HTML and PDF files (PDF text needs the `pypdf` package). Called with no arguments it lists them.
`query` searches them and returns the matching sections, `section` reads one section, and `path` reads one
file or filters the list by a pattern such as `docs/*.md`. Hidden folders, backup folders and anything under
a `private` folder are never listed or read. The files are read on your machine; only what the tool returns goes
to the planner's model.

Search is plain text matching, so the planner searches in the documents' own language (for example both
"decoupling" and "디커플링") and reads the sections it finds rather than whole files. If an agent helped design
the circuit, it already knows what each part is for and should use that.

### 2. Read the netlist graph

`get_netgraph` shows the netlist as groups of parts, without reading part positions:

| View | Shows |
| --- | --- |
| `summary` | the sheet tree, the power rails and their fan-out, the limits in force, the board size and its outline box `box_mm` |
| `text` | per sheet, each master part (an IC or a connector) with the parts that serve it: decoupling capacitors by rail and pin, regulator parts, the crystal, pull-ups, series parts, clamps; and its links to other masters. `~medium` and `~low` mark a guess |
| `clusters` | suggested groups of strongly linked masters, a starting point to name and edit |
| `blocks` | the same graph between the planner's groups |
| `check` | the plan check (step 6) |

### 3. Group by function

The planner writes one *block* per function: a channel, a converter with its reference and driver, a power
section, a connector with its protection. Blocks may hold smaller groups. A group with no groups under it is a
*leaf*, usually an IC with the parts that serve it. Keep the tree shallow: two or three levels are enough unless
the function needs more.

The run builds each leaf as one piece, then each block from its leaves, and puts each top-level block on the
board as one rigid piece. So a top-level block must fit on the board; when it is too wide, make its sub-blocks
top-level and keep them next to each other in `order` (the order in which the run places them).

The planner does not need to name every small part. It puts the support parts of a function (capacitors,
resistors) on the block's own `members`, and the *fill* moves them into the right leaf (step 7). Every part
should be in a group or listed in `unassigned_ok` with a reason (a mounting hole, a logo). Parts in neither are
reported as *unassigned* and placed last.

### 4. Give groups a region

A region is an area of the board for a group: a corner, a stretch along one edge, a band along a whole edge, or
any polygon. A region binds the group that names it and every group under it: the run keeps each part's
courtyard inside it in every step. Regions are measured from the box around the board outline, in KiCad's
coordinates in mm (y grows downwards, so `top` is the edge you see at the top in KiCad).

| Form | Area |
| --- | --- |
| `corner: top_left`, `width_mm`, `depth_mm` | a box in that corner (`top_right`, `bottom_left`, `bottom_right` too) |
| `edge: bottom`, `at: left`, `length_mm`, `depth_mm` | a box along an edge, starting at one end of it |
| `edge_band: {edge: right, depth_mm: 40}` | a 40 mm deep band along the whole edge; `from_pct` and `to_pct` limit it to a span of the edge |
| `polygon_mm: [[x, y], ...]` | any polygon |

The planner sets regions only from what you say about the floorplan (which connector goes on which edge,
where the analog section sits); it does not invent board areas. Within that, it keeps analog and digital apart
and puts a converter on the border between them.
A region must be large enough for what it holds; the plan check says when it is not.

### 5. Write a repeated channel once

A board with two or more identical channels has every part several times. The planner writes the first channel
in full and declares the others as *mirrors*: `{id: ch2, mirror: {of: ch1}}`. copperlint finds the matching
part of each member: by default the same symbol in another instance of the same hierarchical sheet; otherwise
by a reference offset (`offset: 100` turns `R301` into `R401`) or by an explicit `map`. A part without a match
is reported as an error by name, and the `propose_assembly` report lists every pair, so you can check them.

### 6. Check the plan

Called with `view: check` and the plan, `get_netgraph` reports each group's size, its area (as a share of the
board or of its region) and how strongly it is wired to the other groups (the cut net weight), and flags what may
be wrong:

| Flag | Means |
| --- | --- |
| `parts>N` | a leaf with more parts than the run builds well in one piece |
| `own>N` | a block with too many parts of its own, outside any leaf |
| `wide` | a top-level block wider than the board allows |
| `over_region` | the groups in a region need more area than it has |
| `misplaced` | a part tied more strongly to another group than to its own |
| `apart` | a part placed in a different group from the IC it serves |
| `lone`, `deep` | a leaf with a single part; a tree deeper than it needs to be |

The check is advice, not a gate. When the documents support a choice the check flags, the planner keeps it and
gives the reason: a `reason` on the member, or a line `ack: C12 reason` in the group's note. The check then
counts it as acknowledged.

### 7. Propose the plan

`propose_assembly` with `start: planner` and the plan writes `copperlint/assembly.yaml` in one call. The planner
first sends the call with `dry_run: true`: the answer lists every problem in the plan at once, the unassigned
parts and a report of what the fill did. After fixing the problems, it sends the same call without `dry_run`.

The *fill* (on by default) forms the small leaves inside the planner's groups: it puts decoupling capacitors,
regulator input and output parts and parts on dedicated pins with their IC. It works only inside a group and
never moves a part out of the group the planner put it in. With `fill: graph` it also adds the parts the netlist
graph names as serving an IC, when it is sure enough (not a `~low` guess) and the leaf has room.

### 8. Leave notes instead of waiting

Where the documents say nothing (which edge, the order of the connectors, a part that seems to be missing), the
planner does not stop to ask. It takes the most likely choice and writes it in the group's `note`, marked so
that you can find it:

| Marker | For |
| --- | --- |
| `assume: ...` | a choice it made, with the reason |
| `ask: ...` | a question for you |
| `change: ...` | a change it cannot make itself, such as a part to add to the schematic |
| `ack: REF reason` | a check warning it keeps on purpose |

The plan check lists every `assume:`, `ask:` and `change:` line. Read them before the run, or answer them and
let the planner edit the plan.

### 9. Hand over and run

The planner closes with a short summary: the file, the groups, its assumptions and questions. Reviewing the plan
in the window is optional and the run never waits for it. Start the run with the `assemble_board` prompt, the
*Assembler* role of the chat or the Assembly tab of the window (see [staged assembly](assembly.md)). Later changes
go through edit operations of `propose_assembly`, up to 200 in one call, checked together: all of them apply or
none.

## An example

A sketch for a made-up two-channel data logger: a USB connector on the left edge, two identical analog input
channels with BNC connectors on the right edge, a power section in the bottom left corner, and a microcontroller
with its crystal. The floorplan (edges and corner) comes from the person; the references are invented for the
example.

```yaml
order: [usb, power, ch1, ch2, mcu]
regions:
  - {id: usb_edge, domain: digital, edge: left, at: top, length_mm: 30, depth_mm: 15}
  - {id: power_corner, domain: power, corner: bottom_left, width_mm: 40, depth_mm: 25}
  - {id: analog_in, domain: analog, edge_band: {edge: right, depth_mm: 40}}
groups:
  - id: usb
    label: USB input and protection
    region: usb_edge
    members: [J1, U5, R1, R2]
  - id: power
    label: Power
    kind: power
    domain: power
    region: power_corner
    note: "assume: the LDO is fed from the buck, so the buck goes first (no supply tree in the notes)"
    members: [L1, C20, C21, C22, C23]
    children:
      - {id: buck, seed: U2, members: [U2]}
      - {id: ldo, seed: U3, members: [U3]}
  - id: ch1
    label: Channel 1
    domain: analog
    region: analog_in
    note: "ask: which BNC is channel 1 on the front panel?"
    members: [R30, R31, R32, C30, C31, C32]
    children:
      - {id: ch1_amp, seed: U10, members: [U10, J10]}
      - {id: ch1_adc, seed: U11, members: [U11]}
  - id: ch2
    mirror: {of: ch1, rename: {"Channel 1": "Channel 2"}}
    region: analog_in
  - id: mcu
    label: Microcontroller
    domain: digital
    members: [U1, Y1, C40, C41, C42]
unassigned_ok: [{ref: MH1, reason: mounting hole}]
```

`ch2` copies `ch1` and its leaves (`ch2_amp`, `ch2_adc`) with the parts of the second instance of the channel
sheet. The capacitors and resistors on each block's `members` go into the leaf of the IC they serve when the
fill runs.

## When the parts sit anywhere

If the parts on the board were put there at random (fresh from *Update PCB from Schematic*, or a placement you
do not want to keep), tell the planner. It then sets `params: {placement: untrusted}` in the plan. The run then
places every movable part afresh beside the board, wherever it sits now, instead of building a leaf around a part
that is already on the board. Locked parts, parts you hold (moved by hand in this session) and parts their tracks
hold still never move.

The default, `trusted`, keeps parts that are already on the board where they are and builds their leaves around
them: right for a board you placed in part by hand.
