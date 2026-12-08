# Placer

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--split-edge-tabs] [--result RESULT] [--moves MOVES] [--overwrite-copy]
```

The placer is deterministic for a given seed. It optimises exactly the quantities the lint reports (the HARD
magnitude and the weighted SOFT cost), using the same evaluator as the rules. It never writes `BOARD`: the result goes
to the separate file `COPY`, which is refused if it is the input or already exists (unless `--overwrite-copy`).

| Option | Meaning |
| --- | --- |
| `--mode` | `improve` (default), `readjust` or `scratch`; see `copperlint place --help`. |
| `--seed` | Random seed. Same inputs and seed give the same result. |
| `--budget` | Cap on candidate evaluations (default 2000000). |
| `--anneal` | Adds an annealing stage (off by default). |
| `--move-routed` | Also moves parts that have copper attached. Off by default (scratch mode implies it). |
| `--keep-routing` | Scratch mode on a routed board: keep the old tracks, vias and zone fills in the copy. Needs `--move-routed`. |
| `--split-edge-tabs` | In the copy only: cuts the board edge between the two ends of each edge tab that sits on it, so the tab closes the outline in KiCad. `body.edge_splits` lists what was cut. |
| `--result` | Result file (default `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | Writes the accepted-move log as JSON lines. |

Footprints locked in KiCad or by intent are never moved. The command prints a summary and exits with `1` when HARD
violations remain, `0` otherwise, and `2` on an input error.

Scratch mode on a routed board invalidates the routing, so in the copy only it removes the tracks, vias and zone
fills (zone outlines stay) of every net that has a moved part, and the result file lists what was removed per net
(`body.routing`). The lint of the copy then matches what the search saw. `BOARD` is never written.

Edge connectors: a footprint with its own open Edge.Cuts chain (a card-edge connector's finger tab, or a jack the
board edge notches around) is read as that part's edge tab, not as an open outline, so a board whose parts are not
placed yet still reads. HARD-EDGE-TAB asks for both ends of the chain on the board edge and the tab pointing out of the
board (a notch, a chain with no pad inside it, points into it). Before the other stages the placer puts each such part
that is off the edge onto the nearest straight edge that fits, turned the right way, and leaves it there. KiCad also
needs the board edge cut between the tab ends: `--split-edge-tabs` does that in the copy. In a live session copperlint
does not change the outline; cut the edge in KiCad.
