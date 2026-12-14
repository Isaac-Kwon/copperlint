# Lint and reports

```bash
copperlint lint BOARD [--fab FAB] [--intent INTENT] [--drc] [--no-project-exclusions]
                      [--param RULE.name=value] [-o OUTPUT] [--summary]
```

| Option | Meaning |
| --- | --- |
| `--fab FAB` | Fab profile, by name (from the `fab_profiles/` folder) or as a path to a profile file. |
| `--intent INTENT` | Design intent YAML, see [Design intent](intent.md). |
| `--drc` | Also run `kicad-cli` DRC on a temporary copy and merge its findings. Needs `kicad-cli`. |
| `--no-project-exclusions` | Ignore the DRC exclusions stored in the `.kicad_pro` beside the board. |
| `--param RULE.name=value` | Override a rule parameter for this run, for example `HARD-OVERLAP.min_gap_mm=0.1`. Repeatable. |
| `-o OUTPUT` | Write the full JSON report to this file. |
| `--summary` | Print the text summary instead of JSON. |

Exit codes: `0` no HARD violation, `1` at least one HARD violation, `2` usage or input error.

The board file is only read. Fab profiles shipped with the repository: `jlcpcb_2l_standard`, `jlcpcb_4l_standard`,
`jlcpcb_pcba_standard`, `pcbway_2l_standard`.

## What a report contains

A report is a JSON document with `schema: copperlint/report@0`, an `envelope` (time, tool version, body hash) and a
`body`. The body holds:

- the **score**: the number of HARD violations with their total magnitude, and the summed SOFT cost;
- every **violation**: rule, tier, the references involved, the measured value and unit, the limit and where the
  limit came from (rule default, ruleset, board, fab profile or a per-instance entry), a hint and suggested fixes;
- the **ruleset** that ran, with every parameter value used and its source;
- the **MANUAL** items and whether a person attested them;
- hashes of the inputs (board, intent, fab profile), so a report can be tied to the state it judged.

Same inputs give a byte-identical body on every machine. Only the envelope depends on time. The format is described
by the [report schema](../schemas/index.md).

## Reading the summary

`--summary` prints the HARD count and magnitude, the SOFT cost, the state hash, one line per rule that ran, and the
top findings. The last line reports coverage: how many catalogue rows were checked by an implemented rule and how many
items are left to a person.

A rule that cannot judge a board (for example a routing rule on a board without tracks) is reported as not applicable
with the reason; it is never silently skipped. Every rule and its parameters are listed in the
[rule reference](../rules/index.md).

## Rendering

```bash
copperlint render BOARD [--report REPORT] [--focus VIOLATION_ID] [--side top|bottom|both]
                        [-o OUTPUT.svg|.png] [--highlight REF] [--crop X0,Y0,X1,Y1]
```

Draws the board, and the findings of a report, as SVG (or PNG). `--focus` crops to one violation. `--kicad` adds a
`kicad-cli` export as background layer.

## Other commands

- `copperlint pour` and `copperlint refill` write ground pours into a separate copy of the board, and the ground-plane rules judge them; see [Ground planes](ground.md).
- `copperlint facts BOARD` prints the facts derived from the board (net kinds, part roles, decoupling candidates) as JSON.
- `copperlint view REPORT` and `copperlint app` open the [report viewer and dashboard](plugin-dashboard.md).
