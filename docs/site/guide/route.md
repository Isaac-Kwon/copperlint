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

## Partition zones

With approved `partitions` in the design intent, the router can keep each net out of the partitions it is foreign
to, read the way the lint reads them: the region `PART-AD` measures, and the bodies of the converters, references
and analog boundary parts that `AN-DIG-UNDER` protects.

- `--zones wall` closes those cells to the foreign nets. When a connection has no other path, or the search for one
  runs out of its per-search limit, it is routed through the wall once more, so a walled connection with no way round is routed without its walls. A
  spent unit budget can still leave one open, as without zones, and rarely a via of an earlier path of the same net
  can block a later connection's via site, as any cost term can. The result counts it in `stats.zone_relaxed` and lists it with
  its net under `partition_zones.relaxed`.
- `--zones cost` adds a price for each step into such a cell instead (`zone_mult` in the routing `params`, in
  thousandths of a base step).
- `--zones off` routes without zones. Without the option, the `zone_mode` routing parameter decides; its default is
  `off`.

When a connection's path has paid a zone price (including the pairs that are priced only in `wall` mode) or a reference-plane gap price, and the priced region reaches past the search window, the connection is searched once more in a wider window that holds those zones and the gap cells, so it can go round a priced region when that costs less. The new path is kept only if it is strictly cheaper.

Some pairs get a price even in `wall` mode, for example a net with a pad inside the partition. The result lists them
with the reason under `partition_zones.cost_only`, and the summary prints them. Poured nets get no wall and no price,
and the zones lie on the track layers only. A net whose own `max_under_mm` for a protected body differs from the
body's (an approved `limits` entry) gets no wall and no price on that body, because the zone holds one allowance; a
note in the result names it. A routing entry can switch a rule's walls and prices off for the nets of its scope with
`terms` (for example `terms: {PART-CROSS: off}`): this works for `PART-AD`, `AN-DIG-UNDER`, `PART-CROSS` and the
reference-plane rules `RET-PATH`, `RET-VIA` and `STACK-REF`, and the intent check warns about a switch for any other
rule. A board without partitions builds no zone, so its result is the same
as with `--zones off`. When a board has partitions but no zone is built (for example `PART-AD` is off), a note in the result says why.

While `PART-CROSS` runs, the nets it judges are also kept off the boundary band outside the crossing windows: nets
that must cross a partition boundary (signal, supply and ground tracks; poured nets are left out), the nets that stay
on a partition with a drawn `region_mm` outline or a split ground, and, on an analog partition, the signal nets of
parts outside every partition, which get no window there. On a split-ground partition without `region_mm` the band
follows the pour's outline, where the rule measures. The band is cut with the rule's own geometry and opens only
where a track leaves the region inside a window of that partition. So a walled net with no connection under
`partition_zones.relaxed` makes no crossing that the rule reports outside the windows (the search sees the track
centre lines between grid points, not the short connection from the grid to a pad). Where two partitions share an
outline, a crossing there counts once. A net that both partitions judge may cross the shared stretch at a window of
either partition, as the rule accepts either one there: its band is listed as `<partition id>:shared` and opens at
both partitions' windows where the two outlines run along one straight line with the regions on opposite sides. A
partition with several such neighbours gets one band per set of neighbours that judge the same nets, listed as
`<partition id>:shared:<neighbour ids joined by +>`; each opens at the partition's own windows and at the windows of
those neighbours only. A net
that only one of the two partitions judges keeps to that partition's own windows. The search counts crossings as the rule does (a short excursion within `min_excursion_mm`
does not count), on all the copper of a net together, and leaves out a place it cannot tell for sure (next to a
window, at a corner of the outline that a track clips, next to a short end of a path), so it never counts more than
the rule would report for the same copper.
The band itself stays closed where a short excursion would not count. Crossings inside the windows beyond
`max_crossings` are not priced. `zone_wall_min_speed` does not touch these nets: crossing nets and a partition's own
nets are walled whatever their speed, and only foreign nets and the nets of parts outside every partition are priced
below it instead. A crossing net whose nearest window lies far off its way (the way through it more than three times
the straight way between its pads inside and outside, and more than 10 mm longer) is priced on the band instead, and
the result lists it with the reason `far_window`. A zone whose band no window opens prices its crossing nets with
the reason `no_window`. A walled net that the first pass leaves open is searched once more alone with its zones
before anything else. A connection that can cross only at a window is searched toward the windows, and with zones a
negotiation iteration searches again only the nets that hold a conflict or whose search area another net has left.

### Who gives way

Where the zones still leave two nets wanting the same cells, `--yield` (or the `yield_by_speed` routing parameter)
says which one gives way, by the speed rank of each net (quiet, slow, medium, fast):

- `analog_first` (default): quiet nets never give way. They are the analog, reference, hi-Z, guard, ground and power
  nets, the nets between a crystal and its IC, and every net the plan marks analog (a sensor chain, a symmetric pair,
  a converter's analog or reference pin, an analog or sensitive net class), whatever their speed. Digital nets do,
  the slower one first, so a fast net bends least.
- `faster`: the fast net gives way first; quiet nets never.
- `slower`: the quiet net gives way first; fast nets never.
- `off`: nobody is preferred.

A net that never gives way is never chosen to give its walls away for another net. When it has no way round at
all, the relaxed retry or the reroute without zones still routes it through its walls, and the route notes say
so. Elsewhere it is preferred, not promised the shorter path: a shared cell costs it less than the others, a rip-up round routes it before the failed
nets that may give way, and when it is left open the search serves it first. When the other net has no way round,
it can still move. Nets are committed in the plan order; the routing parameter `yield_commit_order: quiet_first`
commits the nets that never give way first within their group.

With `--zones wall`, when the overused cells stop going down, a walled net that may give way and whose route has
held overused cells on or next to its wall for more than three iterations in a row is routed through its walls (the
one first in the order; on a tie the later one in the plan).
Once the price of a shared cell has reached its cap, negotiation stops after six iterations at that price in which
the overused cells did not go down and no net gave way, unless a walled net that may give way has held overused cells
on or next to its wall for one to three iterations in a row, as it may still give way. The pass after negotiation,
which routes each net clear of the ones before it, settles the cells still shared.
A walled net left with an open connection is routed once more without its zones, unless the yield order is off (`--yield off` or `yield_by_speed: off`; that
step belongs to the yield step; the search with its zones, described above, runs whatever `--yield` says). The result lists such
connections under `partition_zones.relaxed` with the cause `yield` or `unzoned`, and `partition_zones.per_net`
counts them per net with the net's rank, its factor and why it has that rank; `params.costs` holds the factor of
each rank. The order acts only when a zone is built.

### Detours that keep their reference plane

A net sent round a zone can lose what made its old path good: the plane under it, a return via near its layer
change. With a zone built, `--detour-reference on` (the default; also the `detour_reference` routing parameter)
makes the fast and medium nets pay for that in the search, by what the lint would report for it:

- a track over a gap or a split in the plane of an adjacent layer, for the nets `RET-PATH` judges. The plane is
  the outline of the plane-net zones on the layer next to the track (the board's and the router's own), counted
  when it covers at least `min_ref_coverage` of the board; the border between two plane nets counts as a gap.
  As in the rule, a gap between two separate pieces of the plane is a split and always costs; a void inside one
  piece costs only from `min_void_run_mm` on, and the length within `escape_mm` of the track's ends and vias is
  not counted.
- a via between two layers that both have a reference and share none, far from a ground or plane-net return via
  (`max_return_via_mm`, `min_return_vias`), for the nets `RET-VIA` judges. Through vias and through-hole pads of
  those nets count as returns, and so do the router's own plane vias.
- a via onto a track layer with no reference plane, for the nets `STACK-REF` judges. This one is a price only: the
  rule reports one cost per layer, not per net. When no track layer has a plane, it is not built.

Each rule's weight and parameters apply as in the lint run, and a rule that is off adds nothing. Nothing is
walled: a net still takes the gap when every other way costs more. Slow and quiet nets, poured nets and a net
with a limit of its own for one of these rules are not priced for it. The result lists the priced nets per term
under `partition_zones.detour_reference`. The prices are an estimate of what the lint would report: the outline
is not the fill, so antipads, the space around pads and the tracks on the plane layer that cut its fill are not
seen. Check the lint of the refilled copy. `--detour-reference off` routes as before.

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
| `--zones off\|cost\|wall` | partition zones (default: the intent's `zone_mode`, else `off`) |
| `--yield analog_first\|faster\|slower\|off` | who gives way where the zones leave a conflict (default: the intent's `yield_by_speed`, else `analog_first`) |
| `--detour-reference on\|off` | with zones, fast and medium nets pay the reference-plane costs of their route (default: the intent's `detour_reference`, else `on`) |
| `--refill`, `--no-refill` | refill the copy's zones with `kicad-cli` (default: on when it is found) |
| `--verify-drc` | compare the DRC of input and copy |
| `--lint` | lint before and after |
| `--pitch MM` | grid pitch, at least 0.05 (default: from the rules) |
| `--lns` | search the open nets with a large-neighbourhood search and run the kernel again on copper the exact check refuses (default: off) |
| `--units N`, `--budget N` | cap on work units (search expansions), shared out over the router stages; the two names are one option (default: none) |
| `--seed N` | seeds the large-neighbourhood search, so it matters only with `--lns`; it is also recorded in the result |
| `--fab NAME`, `--intent PATH` | fab profile and design intent |
| `--result PATH` | result file |
| `--overwrite-copy` | replace an existing output copy |
