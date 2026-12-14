# Layout patterns

A *layout pattern* states that a set of parts is laid out in a regular way: eight identical channels, a mirrored pair,
a daisy chain, or a row of connectors along a board edge. You write it once, as an entry in `layout_patterns` in the
[design intent](intent.md). copperlint then does two things with the approved entry:

- a SOFT **rule** reports where the board differs from it;
- a **generator** computes target positions, which you apply with the `apply_pattern` action.

## The intent entry

Every entry has an `id`, a `kind`, the usual `provenance` and `status`, and the fields of its kind. This example has
an array of three channels, with one part per channel in each column (`null`: that channel has no such part), and a
second entry for the daisy chain through its converters:

```yaml
layout_patterns:
  - id: adc
    kind: array
    status: proposed
    provenance: {by: human}
    roles: [adc, r_in, c_filt]
    channels:
      - {id: CH1, parts: [U1, R1, C1]}
      - {id: CH2, parts: [U2, R2, null]}
      - {id: CH3, parts: [U3, R3, C3]}
    lattice: {pitch_mm: [0, 7.5]}      # one channel to the next; x, y on the board, y points down
  - id: adc_chain
    kind: chain
    status: proposed
    provenance: {by: human}
    links:
      - {from: U1.DOUT, to: U2.DIN}
      - {from: U2.DOUT, to: U3.DIN}
    array: adc                         # the chained parts are the channel leads of that array
```

Each channel has a **lead**, the part in column `lead` (default: the first); it gives the channel's position and
rotation. The **reference** channel (`reference`, default: the first) is the one the others copy. A `lattice` may
also have `per_row`, `row_pitch_mm` and `order: serpentine` for more than one row. The
[intent schema](../schemas/index.md) lists every field.

`copperlint intent check` reports errors in an entry, for example channels of unequal length, a chain that is not one
path, or a rail pitch that does not match the array it is tied to.

## Approval

Patterns follow the [usual approval](intent.md#approval). Rules, generators and the placer use **approved** entries
only. There is one exception: `apply_pattern` in a dry run also accepts a proposed entry, so you can look at what it
would do before you decide. An entry whose parts have changed since approval is stale and is not used.

```bash
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" layout_patterns/adc
```

An agent can draft entries from the netlist and the sheets: `get_planner_context` with `kind: "suggestions"` and
`sections: ["layout_patterns"]`, then `propose_intent`. The proposals are arrays and mirrors (from repeated sheets or
identical blocks), chains, resistor or capacitor banks, and connector rails. Drafting ignores where parts are now. It
cannot know a lattice pitch unless approved intent gives a connector pitch, so a person or the planner fills `lattice`
in.

## The patterns and their rules

| `kind` | Describes | Rule | `apply_pattern` |
| --- | --- | --- | --- |
| `array` | repeated channels | [SYM-CHANNEL](../rules/sym-channel.md): each channel is a copy of the reference. [PAT-GRID](../rules/pat-grid.md): leads on the lattice. [PAT-BLOCK](../rules/pat-block.md): channels do not interleave. [PAT-ORDER](../rules/pat-order.md): channels in order | puts each of the other channels on its lattice site, arranged like the reference; needs a `lattice` |
| `mirror` | two channels, one mirrored (`relation: mirror_x` or `mirror_y`, optional `axis_mm`) | SYM-CHANNEL, PAT-BLOCK; PAT-GRID with `axis_mm` | mirrors the reference channel across the axis, or, without an axis, about the current position of the other channel's lead |
| `chain` | a daisy chain of pins | [CHAIN-HOP](../rules/chain-hop.md): evenly spaced hops that go forward | a chain with its own `lattice` or `axis` is placed in link order; a chain tied to an `array` moves nothing (apply the array) |
| `flow` | stages of a signal path and a `direction` | [FLOW](../rules/flow.md): no stage behind the one before it | moves each stage past the one before it (`gap_mm`, default 1.0 mm) |
| `bank` | parts on consecutive pins of one IC | [BANK-CROSS](../rules/bank-cross.md): no crossed connections, parts in pin order | places them in a row parallel to the pins, at `pitch_mm` or the pin pitch |
| `edge_rail` | connectors along a board edge | [EDGE-PITCH](../rules/edge-pitch.md): pitch, alignment and rotation | lines them up with the first one, turned alike, at `pitch_mm` |
| `row` | parts in a line (`axis: x` or `y`) | [ROW-ALIGN](../rules/row-align.md) | lines them up from the first one, turned alike, at `pitch_mm` or evenly up to the last one |
| `tidy` | parts on the placement grid | [GRID-SNAP](../rules/grid-snap.md) | snaps them to the grid; `rotation: same` also turns them alike |
| `rooms` | a floorplan of blocks | none of its own; [CON-REGION](../rules/con-region.md) after you approve the rooms | moves nothing; its notes hold one keep-in entry per block, to complete with a citation and send to `propose_intent` |
| `testpoints` | test points | [TESTPOINT](../rules/testpoint.md): one side, a minimum spacing (default 2.54 mm) | leaves the points that pass and moves the others to free places |

The pattern rules have default priority P3; `priorities` in the intent raises one for your board. Their default
tolerances are heuristics. A [limit](intent.md#limits) on the entry changes a tolerance for that pattern alone,
where the rule page allows it:

```yaml
limits:
  - id: adc_pose
    rule: SYM-CHANNEL
    param: max_pose_mm
    value: 0.2
    on: {group: layout_patterns/adc}
    provenance: {by: human}
    status: approved
```

## Apply a pattern

`apply_pattern` is an action of the MCP tool `apply_actions`. Place the reference first (the reference channel, or
the first part of a chain, bank, rail or row), preview with a dry run, then apply:

```json
{"actions": [{"tool": "apply_pattern", "args": {"entry": "adc"}}], "dry_run": true}
```

The result has a `pattern` block: how many parts move, which parts are `skipped` and why, and notes. Without `dry_run`
all the moves are one step, so one undo in KiCad, however many parts it moves. A set of actions that would raise the
number of HARD findings is refused unless you allow it, as for every action.

- `channels` limits an array or mirror to the channels you name.
- `conflict`: `skip` (default) leaves a part where it is when its target position would break a HARD rule; `move`
  keeps the target position and lets the HARD check of the step decide.
- Locked, held and anchored parts stay. When the lead of an array or mirror channel is locked, the channel is built
  around it.
- One call moves at most 2000 parts.

Because of skipped parts a channel can come out partly arranged. Read the `skipped` list; the rules report what still
differs.

## The placer and patterns

`run_placer` takes `patterns: rigid` (default) or `off`; `copperlint place` has the same choice as `--patterns`. With
`rigid`, an approved array or mirror whose channels already agree (no SYM-CHANNEL finding) moves as one rigid body:
the placer may move the whole, not the parts in it. Notes name the entries that were left loose.

In [staged assembly](assembly.md), a cluster copied by a mirror step that names `pattern` (an array entry) and
`channel` is put on that channel's lattice site, arranged like the reference channel.

"Agree" means that each channel is a copy of the reference. The lattice is not checked, so channels that are alike
but unevenly spaced are held as they are. Apply the pattern before you run the placer.

## What is not done automatically

- Nothing is applied by itself. A finding suggests `apply_pattern`; you or your agent run it.
- No side change. A part on the opposite side from its reference is skipped; flip it in KiCad. A mirror pattern
  mirrors positions on one board side; it is not a front-to-back (clamshell) arrangement.
- No positions are generated for an array without a lattice: nothing says where the channels go. It is still checked
  by SYM-CHANNEL and PAT-BLOCK, and by PAT-ORDER when `order_from` gives a direction.
- KiCad's *Repeat Layout* is not driven, and no placement rule areas are created.
- No tracks, vias, zones or silkscreen text are copied.
- The placer does not search for a better pitch, and there are no polar or alternating-mirror arrays.
- The `inset_mm` field of a rail is accepted but not used: the first connector stays where you put it.
