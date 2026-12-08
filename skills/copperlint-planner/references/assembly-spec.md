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

## Mirrors

A board with two identical channels has every part twice. Write one channel and declare the other a mirror:

```yaml
  - id: ch2                           # the copy of ch1 and everything below it
    mirror:
      of: ch1                         # a group written out in the spec (not another mirror)
      rename: {CH1: CH2}              # optional: text replaced in the copied labels and notes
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
| `mirrors` | `{mirror, of, by, pairs, skipped?}` | how each mirror was mapped |

`lost.why`: `boundary` (the master is outside the part's block: move the part, or the master, into one
block), `ambiguous` (a rail several regulators share; the capacitors are dealt by sheet and annotation order,
one per pin), `precedence` (a stronger tie to another master won), `seed` (the part is a seed of its own).
Decaps of a rail several ICs share are dealt the same way and only counted (`shared_rail`); the `fill_note`
warnings name them.

`loose.why`: `boundary` (with the master and where it is), `bulk` (a bulk capacitor joins a leaf only
through a regulator; it stays on the power block), `ambiguous` (no IC could be chosen for the decap),
`rejected` (the fill's leaf broke a rule and was dropped; see `fill_rejected`), `no_tie` (no placement rule
or netlist tie names the part: it is placed with the block).

Tie kinds (`via`): `sheet`, `sole_ic`, `declared`, `shared_rail` (decaps), `regulator_pin:<pin>`,
`dedicated_pin:<pin>`, `crystal`, `esd_line`, `section:<intent section>`.
