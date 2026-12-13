# copperlint

copperlint turns the placement rules that PCB engineers carry in their heads into checks a machine can run.
It lints a KiCad board, reports every finding with a measured value and the limit it was judged against, and
provides the tools around that: a deterministic placer, a KiCad bridge with live overlays, and an MCP server
so coding agents can read the report and propose changes under the same rules.

## How it fits into KiCad

```text
 KiCad board (.kicad_pcb)  --read-only-->  copperlint lint  -->  report (JSON)  -->  viewer / dashboard
        ^                                        |
        | undoable IPC commits                   +--> placer: writes a separate copy of the board
        |                                        +--> .kicad_dru export: managed block of custom rules
 copperlint daemon  <---- MCP (stdio) ---- coding agents
```

- **Lint** reads a `.kicad_pcb` file and never writes it. The report is deterministic: the same inputs give
  a byte-identical report body.
- **Rules** are HARD (a defect that must be fixed) or SOFT (a cost to reduce), plus MANUAL items that need
  a person's judgment and show up in every report as attested or unattested. See the [rule reference](rules/index.md).
- **Design intent** is a YAML file where the engineer (or an agent, as a proposal) records what the board is
  meant to do: groups, anchors, limits, constraints. Only entries a person approved are used. See
  [Design intent](guide/intent.md).
- **Live changes** to an open board go through KiCad's IPC API as commits, so each step is one undo entry.
  Offline output always goes to a separate copy. Footprints locked in KiCad or by intent are never moved.
- **Everything stays on your machine.** The daemon and the dashboard bind to the loopback interface and need a
  per-session token.

## Install

copperlint needs Python 3.11 or newer and is managed with [uv](https://docs.astral.sh/uv/). From a checkout of
the repository:

```bash
uv sync
uv run copperlint --help
```

The `lint` command only needs the board file. `lint --drc` additionally needs `kicad-cli` on the `PATH`.
The live bridge needs a running KiCad with the IPC API enabled (the `live` dependency group, installed by default).

On Windows there will also be a [desktop app](guide/desktop-app.md) with an installer; its first release is not
published yet.

## Quick start

```bash
uv run copperlint lint path/to/board.kicad_pcb --summary
```

This prints the score, the findings per rule and the top findings, and exits with `0` when there is no HARD
violation, `1` when there is one, and `2` on a usage or input error. Without `--summary` the full JSON report is
printed; `-o report.json` writes it to a file you can open in the [report viewer](demo/index.md).

Using it inside KiCad (live findings, overlays, a coding agent on the open board): [Quickstart: using copperlint inside KiCad](guide/quickstart-kicad.md).

Next steps: [Lint and reports](guide/lint.md), then [Design intent](guide/intent.md).
