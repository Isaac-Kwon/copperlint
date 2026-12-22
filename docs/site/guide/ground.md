# Ground planes: lint, pour and refill

Five routing-stage lint rules judge the ground copper of a routed board, a sixth judges the tracks that cross a
partition's outline, and two commands, `copperlint pour` and `copperlint refill`, write ground pours into a separate
copy of the board. The rules are listed with every parameter in
the [rule reference](../rules/index.md).

## What the rules check

They run in the normal [lint](lint.md) run, once the board has copper: zones for the ground-plane rules, tracks for
`PART-CROSS`. Without it the rule reports "not applicable". Placement moves do not move copper, so they only judge
routed boards. A zone that is hatched or has no fill is reported as unknown ("refill the zones in
KiCad"), never as clean: the rules do not refill anything themselves.

| Rule | Finds |
| --- | --- |
| `ISLAND` | Pour copper with no pad of its net in its piece (dead copper), and large pieces tied to their net by fewer than two pads, vias or tracks (weak). Zones without a net are skipped. |
| `PLANE-FRAG` | A ground plane that is split into several pieces on one layer, and long runs of other nets' tracks inside a ground plane on its own layer. Join the pieces, or move the track to a signal layer. |
| `STITCH` | Ground pours on two copper layers that overlap but are not joined by enough vias. It reports the farthest point from a joining via or through-hole pin, and the area beyond the limit. |
| `EMC-EDGE-STITCH` | A missing via fence along the board edge where ground pours on two layers reach it. |
| `GND-POLICY` | A ground plane that does not follow the `ground_policy` of an approved partition (see below). |
| `PART-CROSS` | A track that crosses the outline of an approved analog or digital partition outside its crossing windows (see below). Signal, supply and ground nets are judged, except nets the facts mark as plane nets (a ground plane net is left to `GND-POLICY`) and nets with no copper. |

`EMC-EDGE-STITCH` only runs when the board gives `max_freq_mhz` (the pitch is then one twentieth of the wavelength on
FR-4, with `er` 4.2) or `pitch_mm`; without either it reports "not applicable". `GND-POLICY` needs an approved
partition that has a `ground_policy` and a region.

The thresholds are heuristic defaults, no standard fixes them. Examples: `ISLAND` calls a piece of at least
`weak_min_area_mm2` (20) weak when it has fewer than `min_links` (2) ties; `STITCH` judges against a square grid of `pitch_mm`
(10); `PLANE-FRAG` tolerates `max_cut_mm` (5) of foreign track and judges outer-layer pours only with
`judge_outer_cuts`. Override them like any other parameter, for the whole board with `--param RULE.name=value` or
`rules.<RULE-ID>.params`, and for one net with an approved `limits` entry, see [Design intent](intent.md#limits).
Every finding says where its limit came from.

## Pouring on a copy

```bash
copperlint pour BOARD -o COPY --net GND [--layers F.Cu,B.Cu|all] [--policy auto|solid|split]
                [--intent INTENT] [--fab FAB] [--stitch-pitch-mm MM] [--no-stitch]
                [--edge-fence --max-freq-mhz F] [--fence-band-mm MM]
                [--split-gap-mm MM] [--bridge-margin-mm MM]
                [--replace] [--no-refill] [--result FILE] [--overwrite-copy]
```

The command never writes `BOARD`. `COPY` is refused when it is the input, when it exists (unless
`--overwrite-copy`), or when it lies in a private folder of the repository. In the copy it:

1. adds one zone per pour layer over the board outline, named `copperlint:pour:<net>:<layer>` (default layers `F.Cu`
   and `B.Cu`);
2. refills the zones with `kicad-cli`, on its own temporary copy;
3. places stitching vias of the net on a grid (`--stitch-pitch-mm`, default 10) wherever both layers have ground
   fill with room to spare, then refills again;
4. with `--edge-fence --max-freq-mhz F`, also places a row of vias along the board edge, spaced a twentieth of the
   wavelength at that frequency (default band `--fence-band-mm` 2).

A layer that already holds a zone of your own at priority 0 is skipped, because KiCad needs different priorities for
overlapping zones; the result says which layer and why. Your own zones are never changed, and locked footprints are
never moved. `--replace` first removes the zones, split areas and stitching vias an earlier run added (and nothing
else); without it an existing `copperlint:pour:*` zone is refused. The same options give a byte-identical copy.

Without `kicad-cli`, or with `--no-refill`, the zones are written unfilled, no vias are placed, and the result says so.

```bash
copperlint pour board.kicad_pcb -o board.pour.kicad_pcb --net GND --intent board.intent.yaml \
    --edge-fence --max-freq-mhz 2450
copperlint lint board.pour.kicad_pcb --intent board.intent.yaml --summary
```

Open the copy in KiCad, check it, and take over what you want. To only refill the zones of a copy:

```bash
copperlint refill BOARD -o COPY [--overwrite-copy]
copperlint wire ... --refill
```

`refill` writes a copy with every zone refilled by `kicad-cli pcb drc --refill-zones --save-board`;
`wire --refill` does the same for the wired copy, and the result's note names the `kicad-cli` version.

Exit codes of `pour`: `0` fine, `1` the copy has new DRC findings compared with the input, `2` usage or input error.
`refill` returns `0` or `2`.

## Split or solid: `ground_policy`

An approved `partitions` entry in the [design intent](intent.md) may declare how ground treats its boundary:

```yaml
partitions:
  - id: ADC_ZONE
    kind: analog
    components: [U_ADC, C_ADC1, C_ADC2]
    boundary_components: [U_ADC]
    ground_policy: split_at_boundary   # or solid_partitioned
    status: approved
```

The region is the entry's `region_mm` polygon or, without one, the hull of the courtyards of its `components`.

- `split_at_boundary`: the ground copper may cross the boundary only under the `boundary_components` (an ADC, an
  isolator), the bridge window. `GND-POLICY` flags more than `max_bridge_mm` (0.5) of crossing elsewhere.
- `solid_partitioned`: the plane under the partition must be one piece with the plane around it, without a slot
  along the boundary longer than `max_gap_mm` (5).

`pour --policy auto` (the default) splits when an approved partition asks for `split_at_boundary`, and pours solid
otherwise; `--policy solid` or `--policy split` overrides it. A split is made with copper-pour keepout rule areas
named `copperlint:split:*`, `--split-gap-mm` wide (default 1), left open `--bridge-margin-mm` (default 1) around the
courtyard of each boundary part. With two ground nets in an approved `ground_domains` entry, name both with `--net`;
the partition's own ground net then gets its own zone over the partition.

## Crossing a partition outline: `PART-CROSS`

Tracks get the same windows as the ground. A net with a pin inside an analog or digital partition and a pin outside it
may cross the partition's outline only within `bridge_margin_mm` (1 mm) of the courtyard of a `boundary_components`
part, or, on a `solid_partitioned` partition, of a bridge part of an approved `ground_domains` entry. On a
`split_at_boundary` partition the pour opens only at the boundary parts, so only they open a window, and the outline is
the one the pour splits along. `PART-CROSS` reports:

- every crossing outside the windows (cost: the count);
- more than `max_crossings` (2) crossings of one net inside the windows, a limit you can set per net or per partition;
- on an analog partition, a signal net that the intent does not mark analog and whose pins are all on parts outside
  every partition, when its copper enters the partition: every crossing counts, windows do not excuse it (supply nets of
  such parts are not judged);
- on a drawn `region_mm` outline or a `split_at_boundary` partition, a net whose pins are all on the partition's parts
  (members or boundary parts) but whose copper leaves the outline and comes back: these crossings must also go through
  a window;
- on a `split_at_boundary` partition without `region_mm`, a net that PART-AD treats as foreign to the partition (a pin
  on the other kind's parts and none on this one's, e.g. a digital net passing between the analog parts), when its
  copper crosses the outline the pour splits along: every crossing counts, windows do not excuse it.

A track that crosses and returns within `min_excursion_mm` (0.5) of copper, such as a clipped corner, does not count.
Where two partitions share an outline, a crossing there is judged once, against the windows of both, and reported once
under both ids. When the net is foreign to one of the two (the last case above), the crossing is reported once as that
foreign crossing, under the split partition's id alone: no window of the other partition excuses it.

Everywhere else a net foreign to the partition is left to PART-AD, which reports it when it runs more than
`min_net_inside_mm` inside PART-AD's region: the `region_mm` polygon or, without one, the hull of each cluster of the
partition's parts. On a split partition without `region_mm` the pour splits along one hull around all the parts, which
is wider than the cluster hulls, so a foreign track between two clusters lies inside the split outline and outside
PART-AD's region; that is why `PART-CROSS` counts the crossings of the split outline there. A foreign net that also
runs through a cluster's hull gets a finding from each rule: PART-AD for the length inside the hull, `PART-CROSS` for
the crossings of the split outline.

A foreign net that ends on a part placed inside the split outline (a digital part between the analog parts) cannot be
routed around it. The finding then names the part, and its fix is to move the part out of the outline or to make it a
part of the partition; a reroute alone does not clear it. A locked part is named as locked and is left for you to move.

List the converter, the isolators and the supply filter parts as `boundary_components` of both partitions they join:
every line that has to cross then has a window on each side, and a split pour opens there too. A partition that has no
window at all but is crossed is listed once as an unknown.

## The results file

Next to the copy, `COPY.pour.json` (or `--result FILE`) has `schema: copperlint/pour@0` and lists every zone,
keepout and via the command added, the pour policy asked for and used, the state of the refill and of the stitching
(with the reason, and the candidate vias rejected), and the ground-plane lint before and after (findings and unknowns
per rule). It also holds the KiCad DRC change against the input, refilled the same way, and notes. The command prints
the same as a short summary. Places the tool cannot reach, for example a part pad in the way of a stitching via,
stay as lint findings for you to fix. See the [schemas](../schemas/index.md).

## Limits

- Pours are written only to a separate copy. There is no live KiCad commit of pours; the person's open board is not
  touched.
- Existing zones are left as they are. A layer with your zone at priority 0 is not poured.
- `PART-CROSS` measures a partition without `region_mm` (and without a split ground) against PART-AD's region: the
  hulls of its parts' clusters. A track that passes between two clusters crosses that outline too, and a foreign net
  that passes between two clusters without entering a hull is outside that region, so neither rule reports it. Draw
  `region_mm` for a partition whose crossings matter.
- On a `split_at_boundary` partition without `region_mm`, `PART-CROSS` reports a foreign net only where its copper
  crosses the split outline. Copper of the other kind that lies wholly inside that outline and outside every cluster
  hull (both ends on parts placed between the clusters) crosses nothing, and PART-AD does not report a part of the
  other kind placed there, so neither rule reports them. Draw `region_mm` for such a partition: PART-AD then measures
  foreign copper and parts against the drawn outline.
- The thresholds and the grid and fence pitches are heuristic defaults. They are a starting point to override per
  board or per net, not a sign-off.
- The refill and the stitching need `kicad-cli`: set `COPPERLINT_KICAD_CLI`, put it on `PATH`, or keep KiCad in its
  default install folder.
