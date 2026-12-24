# Routing a copy

`copperlint route` routes a board with tracks, vias and ground pours. It works offline: it reads the board and
writes a separate copy. There is no command that applies the routing to a board open in KiCad.

```bash
copperlint route BOARD.kicad_pcb -o build/routed.kicad_pcb --lint --verify-drc
```

Existing tracks, vias and zones are kept; the router only adds items. The fill of a zone that serves as an inner plane is recalculated when the copy is refilled. Pour zones from an earlier copperlint run are reused, not added twice. The same board, options and
intent give the same items with the same ids.

## What it writes

| File | Content |
| --- | --- |
| the copy (`-o`) | the board with the new zones, tracks and vias |
| `<copy>.route.json` | the result, in the [`copperlint/route@0`](../schemas/route.schema.json) shape; `--result` names another file |
| `<copy stem>.kicad_dru` | design rules for pads that join their pour differently from the zone's own setting; written only when needed |

The command refuses to write the input board, to replace an existing copy without `--overwrite-copy`, or to give the
copy a name that would share the input's `.kicad_dru`. The result file cannot be a file of the input board's
project. The input's own `.kicad_dru` and project file are not copied next to the copy.

## Which nets, and how

Only nets with at least two pads are routed. The scope is, in this order:

1. `--nets`, a list of net names or `all`;
2. else the nets named by the approved `routing` entries of the [design intent](intent.md);
3. else, when there is no such entry, every net.

A net is either joined by **tracks** or **poured**. Ground nets are poured, and `--pour` names further nets. On a
board with four or more copper layers the router first looks for inner planes: an approved `routing.planes` entry, the
board's own large inner-layer zones, or the default signal/ground/power/signal stack. Ground and power nets with a plane
ride that plane, each pad gets a fanout via, and the result file lists them under `planes`. Where there is no plane for a
ground net, it is routed with tracks unless `--pour` or `--pour-layers` names it. A
routing entry can set the method of a net (`trace`, `pour` or `auto`). With `auto`, a power net is also poured on a
board with four or more copper layers when the entry assigns it layers. One copper layer holds the pour of one net;
a net that finds no free pour layer is routed with tracks, and a note says so. The default pour layer is the last
copper layer; `--pour-layers` or the entry's `layers` choose others.

Tracks run at 0 and 90 degrees and diagonally, on a grid derived from the rules. Their width is the net class width,
or the `width_mm` of the routing entry, and is widened when the intent gives the net class a maximum current
(IPC-2221). Vias take the size of the net class, within the fab profile's minimum drill and annular ring.
Differential pairs are not routed as pairs, and lengths are not matched.

## Pad joins

Every pad of a poured net on a pour layer gets a thermal relief. An exposed pad is joined solid. A routing entry can
ask for another join for a net (`thermal` or `solid`) or for one pad (`thermal`, `solid` or `none`), with a spoke
width if wanted. A pad with no copper on a pour layer is joined by a track, and drops to the plane through a via.
A solid join from an entry is used only when the entry is approved.

For small two-pad parts the router predicts the copper at both pads. Where the two sides differ too much, it
widens the thin track at the pad or narrows the spokes of that part, to lower the risk of tombstoning. The result
file and the printed summary list what it did.

## Routing entries in the design intent

```yaml
routing:
  - id: main
    status: approved
    rationale: Ground on the bottom layer, supply tracks wider.
    scope: {nets: all, exclude_nets: [NC_TEST]}
    layers: [F.Cu, B.Cu]          # track layers
    nets:
      - {net: GND, method: pour}
      - {net: VIN, width_mm: 0.6, critical: true}
    joins:
      - {pad: J1.4, join: solid, reason: carries the return current}
    params: {grid_pitch_mm: 0.1}
```

Critical nets, and clock and critical net classes, are routed before the others. `params` also takes `via_cost`,
`iterations` and `budget`. Two approved entries that give one net a different method or different layers are an
error. `--include-proposed` uses proposed entries too, but never makes a solid join from them. The
[intent schema](../schemas/intent.schema.json) has every field.

## Zones and `kicad-cli`

The router plans pour zones but does not fill them. When `kicad-cli` is found, the zones of the copy are refilled (on
a temporary copy of copperlint's own), a net poured on two or more layers gets stitching vias, new dangling tracks
and vias are removed, and the connections of every net are counted on the refilled board.

Without `kicad-cli`, or with `--no-refill`, the zones are written unfilled and poured nets are reported as
`poured_unverified`: refill the copy in KiCad (press B) and check it.

## Reading the result

The command prints how many connections it routed, the pad joins, every net that is not complete and, for each open
connection, the two pins and a reason (for example `blocked: no path on the grid`, `no drop via within 2 mm` or
`budget`). Read the notes at the end too.

- `--lint` lints the input and the copy and prints HARD findings and SOFT cost for both, with the counts of
  `ROUTE-OPEN`, `ROUTE-VIA` and `TOMBSTONE`.
- `--verify-drc` runs the KiCad DRC on both and reports new findings. It needs `kicad-cli`.

The router can close a connection although that breaks a HARD rule, for example a longer path than a length limit allows. Each HARD finding closed that way is listed under `force_closed` in the result file, one entry per finding and routed net with the number of its connections, and printed as `FORCE-CLOSED` in the summary; `counts.force_closed` and the **Variants** tab count these entries. The lint report of the copy holds the finding.

The result file also lists, under `needs_sim`, the coupled runs that `MS-DIG-AWAY`, `MS-CLK-ADC` and `NOISE-3W` pass because they lie within their allowance but close to it (within `sim_margin_ratio` below it, default 20 %), or, on a net whose approved `net_signals` record marks the victim as intolerant, because they reach `sim_margin_ratio` (default 20 %) of the allowance. A coupled run below that share is not listed, also on a sensitive net. The lint does not judge them: check them in a circuit simulation. The summary prints them as `NEEDS SIMULATION`. The list uses the default rule parameters (the route command takes no `--param`), so a lint run with overridden parameters can list other runs. It is information only and never changes a finding or a cost.

The exit code is 2 for a usage or input error, 1 when `--verify-drc` finds new DRC findings, and 0 otherwise. **An
exit code of 0 does not mean that every net is routed**: check the summary or the result file.

## Options

| Option | Meaning |
| --- | --- |
| `-o`, `--out PATH` | the new board copy (required) |
| `--nets all\|NET[,NET...]` | nets to route; may be repeated |
| `--pour NET[,NET...]` | also pour these nets |
| `--pour-layers LAYER[,...]` | pour layers (default: the last copper layer) |
| `--layers LAYER[,...]` | track layers (default: the routing entries' layers, else all copper layers except inner plane layers, unless the stack-up marks a layer `mixed`) |
| `--include-proposed` | use proposed routing entries too |
| `--refill`, `--no-refill` | refill the copy's zones with `kicad-cli` (default: on when it is found) |
| `--verify-drc` | compare the DRC of input and copy |
| `--lint` | lint before and after |
| `--pitch MM` | grid pitch, at least 0.05 (default: from the rules) |
| `--budget N` | cap on search expansions (default: none) |
| `--seed N` | recorded in the result only; it does not change the routing |
| `--fab NAME`, `--intent PATH` | fab profile and design intent |
| `--result PATH` | result file |
| `--overwrite-copy` | replace an existing output copy |
