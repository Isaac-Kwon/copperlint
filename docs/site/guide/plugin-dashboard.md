# KiCad plugin and dashboard

## Report viewer

`copperlint view REPORT.json` opens a saved report in the copperlint window. The same viewer runs in your browser
without any daemon: open it and drop a report on it. The [demo](../demo/index.md) shows it on the committed example boards.
The viewer lists the findings with filters (tier, rule, priority, reference) and pages through them with the keyboard.

## Live dashboard

`copperlint app [file]` opens the window against the copperlint daemon. With a `.kicad_pcb` it opens that board offline
(optionally with `--intent` and `--fab`); with a running KiCad it shows a live session (score, findings, step history, overlays, locks and transactions).
The daemon opens the page in your browser itself, through a one-time link that works once for about 20 seconds,
so neither a long-lived secret nor the link reaches the command's output. To log in another browser use **Logins**,
*Link for another browser* in an open window, or run the daemon with `copperlint serve --launch-url-on-console`
(see [Security](daemon-mcp.md#security)).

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

Overlays are drawn through the IPC API on a layer you pick (without a pick, the window suggests the first enabled `User.N`, or
`Eco1.User`, and says which one it used); they can be removed at any time and copperlint never enables, disables or renames layers.
They are normal board items and are saved with the board: while any exist the window shows a notice, and *start session* and
*show window* show a warning box, so clear them before you save. The window re-lints by itself after edits to parts, tracks,
vias, zones, the outline and nets while it is visible; shown overlays are redrawn after your edits only if you turn on *Redraw
overlays after my edits* in the Controls tab (it adds an undo entry per redraw). The Flow tab shows where the board
stands between schematic and placed board ([from schematic to placed board](flow.md)), and a line under the header
names the next stage. Its buttons do the stages that are yours without a terminal: choose a fab profile, add
datasheets, import a plan, and review and approve it. The Agents tab connects Claude Code to copperlint and installs
the skills. Changes to the board are KiCad commits, so Undo works as usual, and a step that
would raise the number of HARD violations is rolled back.
