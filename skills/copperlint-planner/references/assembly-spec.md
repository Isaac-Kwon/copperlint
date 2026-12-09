# Assembly plan spec and the fill report

The `plan` of `propose_assembly {start: "planner", plan, dry_run: true}` is YAML text or the same object. The
answer lists every problem at once (`details.errors`, each with a `path` into the spec and a `code`).

## Groups

```yaml
order: [blk-power, ch1, ch2]          # root ids in assembly order
groups:
  - id: blk-power                     # letters, digits, _ . : - (up to 48)
    label: Power                      # up to 60 characters
    kind: power                       # default block
    domain: power                     # analog, digital, power, mixed or null
    note: "datasheet 8.2: ..."        # cite the documentation, up to 1000 characters
    members: [C1613, {ref: C1615, reason: input cap at the entry}]   # own members: support parts for the fill
    order: [ldo1, entry]              # child ids in order (an integer: this group's own order)
    children:
      - id: ldo1
        seed: U1604                   # a leaf; default: a locked or held member, else an IC, else the first
        members: [U1604, C1604]
        member_slack: {C1604: 2.0}    # mm a decap may drift for plane or via reasons
      - {id: entry, single: true, single_reason: card-edge anchor, members: [J1601]}
unassigned_ok: [{ref: MH1, reason: mounting hole}]   # parts meant to stay loose
```

A group with children is a block; one without is a leaf. Name every part, or list it in `unassigned_ok`.

A `note` may carry several marked lines: `assume:`, `ask:`, `change:` and `ack: <ref> <reason>` count anywhere
in it, each running to the next marker, `;` or line end. The check lists them; one text in several groups is
listed once with `(+N copies)`.

## Regions

```yaml
regions:                              # at most 64; a group names one with region: <id>
  - {id: tb_tl, domain: power, corner: top_left, width_mm: 45, depth_mm: 25}
  - {id: pcie_bl, edge: bottom, at: left, length_mm: 60, depth_mm: 20}
  - {id: bnc_e, domain: analog, edge_band: {edge: right, depth_mm: 45}}
  - {id: mid_top, edge_band: {edge: top, depth_mm: 15, from_pct: 25, to_pct: 75}}
  - {id: odd, polygon_mm: [[20, 30], [60, 30], [40, 60]]}
```

The frame is KiCad's board coordinates in mm: x grows right, **y grows down**, so `top` (N) is the edge with
the smallest y. `box_mm: [x0, y0, x1, y1]` in the heads of `get_netgraph view=summary` and `view=check` is the
board outline's box in that frame; every form except `polygon_mm` is measured from it.

| Form | Area |
| --- | --- |
| `corner: top_left` (`top_right`, `bottom_left`, `bottom_right`, or `NW` `NE` `SW` `SE`), `width_mm` (along x), `depth_mm` (along y) | a box in that corner |
| `edge: bottom`, `at: left`, `length_mm`, `depth_mm` | a box along the edge from one end (`at`: `left`/`right` on top and bottom, `top`/`bottom` on left and right) |
| `edge_band: {edge, depth_mm}` | the whole edge, `depth_mm` in from it (kept as a band: it follows the outline) |
| `edge_band: {edge, depth_mm, from_pct, to_pct}` (or `from_mm`, `to_mm`) | part of the band; the span counts from the left end of top and bottom, from the top end of left and right; an omitted end is that end of the edge |
| `polygon_mm: [[x, y], ...]` | any polygon, in the frame above |

Edges: `top`/`N`, `right`/`E`, `bottom`/`S`, `left`/`W`. Widths, lengths and depths are positive and fit in
the outline box (a whole edge band's depth: up to 100 mm); percentages are in [0, 100]. The spec's forms are written into the plan
as ordinary `polygon_mm` (or a whole `edge_band`); the `set_region` op takes only those two.

A region binds. It holds the group that names it and every group under it: a child without a `region` of its
own takes the nearest ancestor's (resolved when the plan is read; nothing is written into the children, so the
plan hash keeps what you wrote), and a child's own `region` wins. When a group is removed or merged away, or the
runner splits a block, the children that would lose the region get it written into them, and a block's own
members stay in it as a leaf of their own (`<id>-own1`). A merge moves the group's own members into the
target, so they take the target's region: the edit result (and a `merge_into` answer) lists them under
`region_lost`.

The run keeps every part's courtyard inside its region: the floor tries only sites where every member fits,
an edge connector is put on the board edge inside its region, and the fill and the refine never move a part
out of it. An edge part (an edge tab, or a part an approved anchor puts on an edge) counts only with what of
it lies on the board's bounding box (on a board with a notch, the notch counts as on the board). A region too small for what it holds is said so: the plan check flags `over_region`,
the floor card notes that no site inside the region holds the body, and the fill leaves the parts that found
no room where they were and stops for a person. `get_assembly view=summary` lists, under `regions`, the parts
whose courtyard reaches out of their region (`outside`, worst first).

## Work budgets

`params` (in the spec, or a `params` edit op) may set how much search each step gets. Every step stops on its
work budget, counted in candidate placements, so the same board, plan and seed give the same board on any machine;
leave them alone unless a step needs more search.

```yaml
params:
  split: {stage_budget: 200000, stage_time_cap_s: 3600}   # per placer run of a stage; safety stop, s
  place: {settle_budget: 50000}                           # per settle of a floor candidate
  work: {fill_budget: 400000, refine_budget: 1000000, part_budget: 4000}
```

`work.fill_budget` and `work.refine_budget` are the least the fill and each refine run get; both grow to
`part_budget` candidates per part they handle. `work` is written into the plan (and hashed) only when it differs
from these defaults. `split.stage_time_cap_s` is a wall-clock safety stop per stage or floor step, not the
normal stop. An older plan file carries 30, the old default: 30 with no `work` group is read as 3600 (the summary
notes it, the file and its hash stay as they are); to mean 30 s, write the `work` group too (it is then kept
even at its defaults) or another value. A step a
safety stop cut is committed but flagged: its card note starts *stopped by time (not reproducible)* with
`time_capped: true`, and `view=summary` and the `auto` result list it under `time_capped`.

## Mirrors

A board with two identical channels has every part twice. Write one channel and declare the other a mirror:

```yaml
  - id: ch2                           # the copy of ch1 and everything below it
    mirror:
      of: ch1                         # a group written out in the spec (not another mirror)
      rename: {CH1: CH2}              # optional: text replaced in the copied labels
      rename_notes: true              # optional: in the copied notes too (default false)
      geometry: mirrored about the board's vertical centre line   # optional: kept in the note only
    label: CH2 channel                # optional overrides: label, note, order, region, kind, domain, slack_mm
```

How a part of the source finds its counterpart:

| `mirror` field | Mapping |
| --- | --- |
| (none; `by: sheet`) | The default when the parts have sheet paths. The same symbol in another instance of the same hierarchical sheet (KiCad gives every instance the same symbols). With several other instances, name one with `sheet: CH2` (its sheet name, or a path of sheet UUIDs). |
| `offset: 600` (`by: offset`) | The reference number plus the offset: `R301` -> `R901`. |
| `by: map` | Only the explicit `map`. |
| `map: {R1401: R1404}` | Explicit pairs, applied first with any method: the exceptions. |
| `skip: [U102]` | Source parts not copied, such as a part both channels share. |

The mirror expands into plain groups before anything is checked; the written plan has no mirror in it.
- Child ids: the source id at the start is replaced by the mirror's (`ch1_core_eai` -> `ch2_core_eai`);
  any other child id gets the prefix `<mirror id>.`.
- `rename` replaces in one pass, the longest text first, so `{CH1: CH2, CH2: CH3}` never turns CH1 into
  CH3. At most 20 pairs of 40 characters each; a copied label or note that grows past its cap is an error.
  Notes keep their text (a citation such as `datasheet CH1 table` stays true) unless `rename_notes: true`.
- Copied: members with their reasons, seeds, `member_slack`, child order, kind, domain, slack, `single`.
- Not copied: regions below the root (a mirror sits elsewhere); a warning names them.
- The root's note starts with `Mirror of <source> (<method>[; geometry: ...]).`.
- Every part that cannot be mapped (no counterpart, on the root sheet, on a sheet with one instance) is a
  `mirror_unmapped` error and several candidates a `mirror_ambiguous` error: add it to `map` or `skip`.
- A counterpart with another value (`mirror_value`), or by offset on another sheet file (`mirror_sheet`), is a
  warning: check it.
- The report's `mirrors` rows list every pair (`U301=U901`).

## The answer: report

A planner call returns `warnings` (one per code, with `count` and the first `detail`) and the first page of
`report`; `page.next_cursor` reads on with `propose_assembly {session, cursor}` (send the cursor alone). The
`report` argument picks the view: `compact` (default), `full` (every field) or `summary` (counts only);
`preview_groups: [block ids]` narrows it. A cursor page writes nothing (`written: false`); the hashes of the
call it continues are under `of_call`. A long row or warning comes in pieces (`cont: true` on the rest).
Sections, in order:

| Section | Row (compact) | Says |
| --- | --- | --- |
| `summary` | counts | parts added, leaves, lost ties by why, shared-rail decaps, loose parts by why, mirrors, warnings |
| `warnings` | `{code, detail}` | every warning, uncut |
| `lost` | `{ref, master, why, tie, in, master_in}` | a part that did not join the master a tie names |
| `loose` | `{block, <why>: [refs]}` | own members the fill left on each block |
| `leaves` | `{leaf, seed, add: ["C12 via net"], new?}` | what the fill added to each leaf, with the tie and the pin net or rail |
| `graph` | `{leaf, master, add: ["R12 series at driver ~medium"]}` | with `fill: "graph"`: each part added to its master's leaf, with the graph's reason and confidence |
| `mirrors` | `{mirror, of, by, pairs, skipped?}` | how each mirror was mapped |

`lost.why`: `boundary` (the master is outside the part's block: move the part, or the master, into one
block), `ambiguous` (a rail several regulators share; the capacitors are dealt by sheet and annotation order,
one per pin), `precedence` (a stronger tie to another master won), `seed` (the part is a seed of its own).
Decaps of a rail several ICs share go first to the IC their designator tag names (`[C_D7A]` -> the IC tagged
`[U7]`, `[C_DFS]` -> `[U_FS]`; on two channel sheets with the same tags, the nearer sheet), with `via: tag`;
the rest are dealt by sheet and annotation order, one per pin, and only counted (`shared_rail`); the
`fill_note` warnings name them.

`loose.why`: `boundary` (with the master and where it is), `bulk` (a bulk capacitor joins a leaf only
through a regulator; it stays on the power block), `ambiguous` (no IC could be chosen for the decap),
`rejected` (the fill's leaf broke a rule and was dropped; see `fill_rejected`), `no_tie` (no placement rule
or netlist tie names the part: it is placed with the block), `room` (with `fill: "graph"`: the master's leaf
in the same block, named as `master in leaf`, was full at the leaf part limit; a `graph_room` warning counts
them).

`fill: "graph"` runs after the tie fill, on the block members still loose: a part the graph names a dependent
(`high` or `medium`; `~low` guesses stay) joins the leaf of its master when that leaf is in the same block, is
not `single`, and has room. Members added this way carry `tie: graph` and `via: <the graph's reason>`. Never
across a block boundary, never a bulk capacitor or a part held out.

Tie kinds (`via`): `sheet`, `sole_ic`, `declared`, `tag` and `shared_rail` (decaps), `regulator_pin:<pin>`,
`dedicated_pin:<pin>`, `crystal`, `esd_line`, `section:<intent section>`.
