### Ground pours

- New command `copperlint pour BOARD -o COPY --net GND`: writes a ground pour into a separate copy of the
  board. It adds one copper zone per layer over the whole board, refills it with kicad-cli, and places
  stitching vias on a grid (`--stitch-pitch-mm`, default 10) wherever both layers have ground fill with room
  to spare. Your board file is never written, and your own zones are never changed.
- `--edge-fence --max-freq-mhz F` also places a row of vias along the board edge, spaced a twentieth of the
  wavelength at that frequency.
- When an approved partition asks for `split_at_boundary`, the pour is split along the partition's edge with
  copper-pour keepouts. The split stays open under the boundary parts (an ADC, an isolator). With two ground
  nets in an approved `ground_domains` entry, name both with `--net`. The partition's own ground net then
  gets its own zone over the partition. `--policy solid` or `--policy split` overrides the choice.
- A layer that already has one of your zones at priority 0 is not poured, because KiCad needs different
  priorities for zones that overlap. The result says which layer was skipped and why.
- Every zone, keepout and via the command adds is listed in the result file (`<copy>.pour.json`), along with
  the ground-plane lint before and after and the KiCad DRC change. `--replace` removes what an earlier run
  added before pouring again, and leaves everything else alone. Run again with the same options and the copy
  comes out byte for byte the same.
- Without kicad-cli, or with `--no-refill`, the zones are written unfilled, no vias are placed, and the result
  says so.
- New command `copperlint refill BOARD -o COPY`: a copy of the board with every zone refilled by kicad-cli.
- `copperlint wire ... --refill` refills the zones of the wired copy. The result's note then names the
  kicad-cli version that did it.
