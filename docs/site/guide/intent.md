# Design intent

The netlist says what is connected. The *design intent* file says what the engineer wants beyond that: which parts
belong together, which connector sits on which edge, how close a decoupling capacitor must be to its pin. The
default location is `<board folder>/copperlint/design_intent.yaml`; pass another file with `--intent`.
The file format is `schema: copperlint/intent@0`, see the [intent schema](../schemas/index.md) and its example.

## Approval

Every entry carries a `provenance` (who or what produced it and on which evidence) and a `status`:

- `proposed`: written by an agent, a skill or the label miner. **Ignored by the rules.**
- `approved`: a person accepted it. Only approved entries change a lint result.

An agent never edits an approved entry; it proposes a new entry or a diff. Approval is a person's action:

```bash
copperlint intent check   --intent design_intent.yaml --board board.kicad_pcb [--json] [--strict]
copperlint intent diff    old.yaml new.yaml
copperlint intent approve --intent design_intent.yaml --board board.kicad_pcb --by "Your Name" groups/BUCK
copperlint intent approve --all-proposed ...     # every proposed entry without errors
copperlint intent approve --auto ...             # apply the project's approval policy (needs --board)
copperlint intent propose-merge ...              # merge a draft or an agent proposal into the project intent
```

`intent approve --dry-run` shows what would change. An *approval policy* (`schema: copperlint/approval-policy@0`)
lists which kinds of entries an agent may propose and which proposals may be approved automatically, for example
decoupling proximity entries mined from the netlist that carry evidence.

## Limits

`limits` set a rule parameter for one part, pin, net, pair or intent entry instead of the whole board:

```yaml
limits:
  - id: U_BUCK_VIN_CIN
    rule: PROX-DECAP
    param: max_distance_mm
    value: 2.0
    on: {pin: U_BUCK.VIN}
    provenance: {by: human, evidence: "datasheet layout guidance"}
    status: approved
```

Precedence, highest first: an approved per-instance `limits` entry, the board-level `rules.<RULE-ID>.params`, the
command line `--param`, the fab profile, the rule's default. Each finding says where its limit came from
(`limit_source`), and the report lists every override that was used. Entries that name a part carry a `bound` hash, and
become stale (and are not applied) when the part changes.

Which parameters accept a per-instance value, and in which direction "stricter" points, is listed on every
[rule page](../rules/index.md).

## Constraints

When no named rule fits, `constraints` state a generic requirement. Each `kind` is a SOFT rule that judges only approved
entries:

| Kind | States |
| --- | --- |
| `CON-DIST` | a minimum or maximum distance between two parts or pins |
| `CON-REGION` | a keep-in or keep-out region (it can move with a part) |
| `CON-SIDE` | the board side a part sits on, or the same side as another part |
| `CON-ORIENT` | allowed rotations, or a rotation relative to another part |
| `CON-SPREAD` | the largest extent of a set of parts |
| `CON-NET-LEN` | the maximum length of a net or a path |
| `CON-NET-VIAS` | the maximum number of vias on a net |

Constraints and limits may carry `citations` (document hash, page, quote) so a number can be traced to its source.

## Net signals

`net_signals` holds per-net speed and noise facts, so that later checks and the router can tell how fast a net is
and how much noise a net tolerates. Each record names `nets` (names or globs) and gives some of these fields, all
integers:

| Field | Unit | Meaning |
| --- | --- | --- |
| `role` | | `aggressor` (drives fast edges), `victim` (needs a quiet path) or `both` |
| `edge_rise_ps` | ps | fastest 10-90 % edge on the net, at its load and supply |
| `toggle_khz` | kHz | highest clock, bit or toggle rate; 0 is static |
| `bandwidth_khz` | kHz | victim: the signal band that must stay clean |
| `swing_mv` | mV | aggressor: the voltage step of an edge |
| `noise_tolerance_uv` | uV | victim: the largest coupled noise the net tolerates, for a converter input half an LSB |

A field that is left out is unknown, never zero. Every number needs a `basis` (`datasheet`, `intent` or
`heuristic`), and `datasheet` and `intent` also need a `cite`: the datasheet with page or table, or the id of the
intent entry the number comes from. A victim's `bandwidth_khz` and `noise_tolerance_uv` come from a datasheet only
and are never guessed; a victim without them counts as intolerant. The planner proposes records with rough
per-category defaults marked `heuristic`; a person approves them like any other entry, and only approved records
are read. A record that contradicts a net class (a victim on a `clock` net, a fast aggressor on an `analog` net)
is a warning in the intent check. No rule reads the records yet, so they change the intent hash and nothing else
in the lint report.

## Other sections

`groups`, `anchors`, `partitions`, `proximity_rules`, `hot_loops`, `net_classes`, `matched_groups`, `diff_pairs`,
`current_paths`, `kelvin`, `decap`, `thermal_pairs` and `locks` feed the rules and the placer. Components are named
by aliases that resolve through the `components` table: symbol path first, footprint UUID for board-only items,
reference designator last (with a warning). The schema documents every field.

`layout_patterns` states repeated and ordered layouts, such as channel arrays, daisy chains and connector rails; see
[layout patterns](patterns.md).
