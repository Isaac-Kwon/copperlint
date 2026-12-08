# Placer

```bash
copperlint place BOARD -o COPY [--mode improve|readjust|scratch] [--seed SEED] [--budget N]
                 [--fab FAB] [--intent INTENT] [--anneal] [--move-routed] [--keep-routing]
                 [--result RESULT] [--moves MOVES] [--overwrite-copy]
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
| `--result` | Result file (default `<COPY>.place.json`, `schema: copperlint/place@0`). |
| `--moves` | Writes the accepted-move log as JSON lines. |

Footprints locked in KiCad or by intent are never moved. The command prints a summary and exits with `1` when HARD
violations remain, `0` otherwise, and `2` on an input error.

Scratch mode on a routed board invalidates the routing, so in the copy only it removes the tracks, vias and zone
fills (zone outlines stay) of every net that has a moved part, and the result file lists what was removed per net
(`body.routing`). The lint of the copy then matches what the search saw. `BOARD` is never written.
