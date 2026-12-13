# KiCad custom rules (`.kicad_dru`)

```bash
copperlint dru BOARD [--intent INTENT] [--fab FAB] [--copper-oz OZ] [--delta-t C]
                [--write | --in-place | --out OUT] [--force-block] [--check] [--quiet]
```

Compiles the approved intent and the fab profile into KiCad custom design rules, so KiCad's own DRC enforces what
the engineer approved. By default the managed block is printed.

- `--write` writes `<board stem>.copperlint.kicad_dru` next to the board.
- `--in-place` edits `<board stem>.kicad_dru` between the copperlint markers, after a backup. Text outside the markers
  is never touched; a block edited by hand is kept unless you pass `--force-block`.
- `--out OUT` writes a rules file elsewhere (merged by markers if it exists).
- `--check` runs `kicad-cli pcb drc` on a temporary copy with the rules and a canary rule, and tells you whether KiCad
  loaded the whole file (`kicad-cli` silently drops a rules file with a syntax error).

When an approved net class gives a `voltage_v`, the block also holds voltage-based clearances between nets from
the IPC-2221B spacing table: inner layers, and outer layers uncoated or with the coating set in the approved
`HV-SPACE` rule parameters. The HV-SPACE lint rule uses the same table. This is functional spacing, not safety
creepage or clearance.

`--copper-oz` and `--delta-t` choose the copper weight and the temperature rise used for current-derived widths.
The `.kicad_pcb` and `.kicad_pro` files are never written. Exit codes: `0` fine, `1` the check found the rules not
loaded, `2` usage or input error.
