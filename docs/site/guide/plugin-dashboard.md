# KiCad plugin and dashboard

## Report viewer

`copperlint view REPORT.json` opens a saved report in the copperlint window. The same viewer runs in your browser
without any daemon: open it and drop a report on it. The [demo](../demo/index.md) shows it on the committed example boards.
The viewer lists the findings with filters (tier, rule, priority, reference) and pages through them with the keyboard.

## Live dashboard

`copperlint app [file]` opens the window against the copperlint daemon. With a `.kicad_pcb` it opens that board offline
(optionally with `--intent` and `--fab`); with a running KiCad it shows a live session (score, findings, step history, overlays, locks and transactions).
The page logs in through a one-time launch URL, so no long-lived secret sits in a URL;
`--print-url` prints a fresh URL instead of opening a browser.

## KiCad plugin

```bash
copperlint install-plugin [--dest DEST] [--kicad-version VERSION] [--print-dir]
```

copies the plugin into KiCad's per-user plugin folder and records how to start copperlint. The plugin adds toolbar
actions in the PCB editor:

| Action | What it does |
| --- | --- |
| copperlint: start session | Attaches copperlint to this KiCad and opens its window. |
| copperlint: lint now | Re-reads the board and runs every placement rule. |
| show window | Opens the copperlint window for the running session. |
| clear overlays | Removes copperlint's marker shapes from the board. |

Overlays are drawn through the IPC API on a layer you pick; they can be removed at any time and copperlint never
enables, disables or renames layers. Changes to the board are KiCad commits, so Undo works as usual, and a step that
would raise the number of HARD violations is rolled back.
