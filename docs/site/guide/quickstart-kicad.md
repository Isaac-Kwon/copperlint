# Quickstart: using copperlint inside KiCad

This page walks one path from a fresh install to this: you drag a part in KiCad and watch the copperlint score
change, then let a coding agent move parts on the same open board while you can undo every step.
The other pages describe the commands one by one; this one puts them in order. For a new board whose schematic
is done, [from schematic to placed board](flow.md) lists the stages, and the window's Flow tab shows the next one.

## What is live and what needs a button

| What | How it behaves |
| --- | --- |
| Moving, rotating or flipping a part in KiCad | **Automatic.** copperlint polls KiCad (it has no change events) and re-lints once the change has settled: about a second or two on a small board, slower on a large one. While you are dragging, KiCad refuses requests, so nothing updates until you drop the part. |
| Adding or deleting a part, locking a part | **Automatic**, but only seen by a slower full re-read (every 10 seconds at most). |
| Tracks, vias, zones, board outline, nets | **Automatic**, a little slower than part moves: about 3 to 5 seconds after you stop editing on a small board (the check runs every 2 seconds and waits for the edit to settle), longer on a big one. copperlint reads the board model again and re-lints; the score is shown as *provisional* until that finishes. It checks only while the copperlint window is visible or an agent is active, never while KiCad is busy (a drag, a dialog), and it spaces its checks out in proportion to what they cost (up to 30 seconds on a very large board). |
| Pad changes, a net renamed in a footprint | Not watched on their own. Press *Lint now* (key `l`); the board model is also re-read in the background every 30 seconds or so while the window is visible or an agent is active. |
| Overlay markers in KiCad | **Drawn on request.** After an agent step they refresh by themselves if they were on. After *your* edits they are not redrawn: the window marks them *stale* until you press *Refresh overlays*. An option in the Controls tab, *Redraw overlays after my edits*, redraws them for you (off by default, see step 7). |
| Selection | **Both ways.** Window to KiCad is immediate; KiCad to window is polled about four times a second while the copperlint window is visible. |
| Design intent file | Picked up within about two seconds of being saved. |
| Agent changes | **Immediate** and undoable: each step is one KiCad commit. |

copperlint reads the board that is open in KiCad, not the file on disk, so you do not need to save to see findings.

## Install from KiCad's Plugin and Content Manager

This is the shortest path: no terminal, no `uv`, no checkout. You need KiCad **10.0** and an internet connection for the first install.

1. In the KiCad project manager open the **Plugin and Content Manager** (the package icon in the top toolbar), then click
   **Manage...** (top right) to edit the list of repositories.
2. Add a repository: click **+**, paste the address below and press **Save**. Then pick **copperlint** in the repository drop-down at
   the top of the manager.

    ```text
    https://isaac-kwon.github.io/copperlint/pcm/repository.json
    ```

3. On the **Plugins** tab select **copperlint**, press **Install**, then **Apply Pending Changes**.
4. When KiCad asks *"This plugin requires the KiCad API, which is currently disabled ... Would you like to enable it?"*, answer
   **Yes**. (If you answered No, tick *Preferences > Plugins > Enable KiCad API* yourself, as in step 2 below.)
5. KiCad now makes a private Python environment for the plugin. This takes a few seconds and shows nothing; then the
   **copperlint: start session** button appears in the top toolbar of the PCB editor. If it is not there yet, wait a moment and
   reopen the PCB editor.
6. Open your board in the PCB editor and press the button. A copperlint page opens in your browser at once and ticks off each
   step as it runs. The first time, it downloads copperlint and `kicad-python` into the plugin's environment (about 100 MB of
   Python packages, a minute or two) and shows pip's progress. Then it starts copperlint's background program and attaches to
   this KiCad, and the same page becomes the copperlint window. Later presses skip the download.

If you installed from a `.zip` file instead (*Install from File...* in the manager), the steps are the same from step 3 on.
To update, open the manager and press **Update** when it shows a new version. If the button does not appear or does nothing
after an update, right-click the copperlint action in *Preferences > PCB Editor > Plugins* and choose **Recreate Plugin
Environment**. On Linux KiCad uses the first `python3` on your `PATH` for that environment (it needs the `venv` module); on
Windows and macOS KiCad uses its own Python.

Coming from version 0.1.0? Uninstall it in the manager first, then install the new version: the package identifier
changed, so KiCad sees a different package and does not update in place. Version 0.1.0 never loaded in KiCad, so
nothing is lost.

Use either this installation or the developer one below, not both: both register a plugin named `copperlint`.

## Developer path: install from a checkout

Steps 1 to 3 below install from a checkout of the repository with `uv`. If you used the Plugin and Content Manager, skip to step 4.

## 1. Install copperlint

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). From a checkout of the repository:

```bash
uv sync
uv run copperlint --help
```

`uv sync` also installs `kicad-python`, the client for KiCad's IPC API. Keep the checkout where it is: step 3 records
the path of this Python environment so KiCad can start copperlint later.

## 2. Enable the API in KiCad

You need KiCad **10.0**. copperlint is tested against 10.0.4 (Windows) and 10.0.8 (Linux container); KiCad 9 is not supported.

1. In KiCad open *Preferences > Preferences...* and select the **Plugins** page.
2. Tick **Enable KiCad API**.
3. On the same page, make sure a **Python interpreter** is chosen (*Detect Automatically* finds one). Without it KiCad
   says "external Python plugins will not be available" and the copperlint toolbar button never appears.
4. Restart KiCad. We have not checked whether KiCad starts its API server without a restart, so restart to be safe.

The setting is stored as `api.enable_server` in `kicad_common.json` (on Windows under `%APPDATA%\kicad\10.0\`).

## 3. Install the plugin

```bash
uv run copperlint install-plugin
```

It copies the plugin into KiCad's per-user plugin folder (only a folder named `copperlint`, and only if it is ours),
writes a `launcher.json` that records how to start copperlint, and prints the folder. To see the folder without installing:
`uv run copperlint install-plugin --print-dir`.

| System | Plugin folder |
| --- | --- |
| Windows | `Documents\KiCad\10.0\plugins` (follows a moved Documents folder) |
| macOS | `~/Documents/KiCad/10.0/plugins` |
| Linux | `$XDG_DATA_HOME/kicad/10.0/plugins`, else `~/.local/share/kicad/10.0/plugins` |

For another folder (a Flatpak install, a portable KiCad) use `--dest FOLDER`; for another KiCad version use `--kicad-version`.

KiCad scans the folder when it starts. If KiCad was already running, restart it, or use *Tools > External Plugins >
Refresh Plugins*. In the **PCB editor** (not the project manager) a **copperlint: start session** button then appears in the
top toolbar. The plugin also registers *lint now*, *show window* and *clear overlays*, but without toolbar buttons; the same
functions are in the copperlint window.

## 4. Open your board

Open the project and then the PCB editor (`.kicad_pcb`). Nothing else is needed: no save, no export. Leave
the board open for the rest of the walkthrough.

## 5. Start the session

Click **copperlint: start session**. Behind the button:

1. KiCad starts a small script with the address of its own API socket in the environment.
2. The script starts the copperlint daemon in the background if it is not running (loopback only, a random port, a token
   that never leaves your machine), and asks it for a live session on that KiCad.
3. The daemon connects, reads the board, runs the full lint and opens the copperlint window in your browser through a
   one-time link.

The first lint takes a few seconds (longer on boards with hundreds of parts). The header of the window shows the
connection (*Connected*), the score (HARD count, total HARD magnitude, SOFT cost) and a trend.

!!! note "No button, or you prefer a terminal"
    Run `uv run copperlint app`. In the window click **Open...**: it lists the running KiCad windows with the board name;
    click **Attach**. This does not need the plugin.

## 6. Read the findings and the overlays

The window has the finding list on the left (filters for tier, rule, priority and reference), the board picture in the middle
and, on the right, tabs for the detail of a finding, the action log, history, controls and agents.

- Press `Enter` or `s` on a finding, click *Select in KiCad*, or click a part in the board picture: the parts of the finding are
  **selected in KiCad and the view zooms to them**. The checkbox *Follow row in KiCad* selects as you move through the list
  without zooming.
- In the other direction, select parts in KiCad and the list marks the findings that involve them; *Only parts selected in KiCad*
  filters the list to them.

To see markers on the board itself:

1. In KiCad enable a user layer: *File > Board Setup > Board Editor Layers*, tick for example `User.1`. copperlint never
   enables, disables or renames layers, and a disabled layer silently shows nothing.
2. In the window open the **Controls** tab, type the layer into *Overlays > Layer* (the list offers the enabled ones;
   `User.N`, `Dwgs.User`, `Cmts.User`, `Eco1.User` and `Eco2.User` are allowed) and press *Set layer*.
   If you skip this, copperlint suggests the first enabled `User.N` (or `Eco1.User`) in that field, and uses it when you press
   **Overlays**; the message that appears names the layer it used. If none of those is enabled it tells you to enable one in KiCad.
   An agent never gets this default: it is told to ask you.
3. Press **Overlays** in the board bar (or *Refresh overlays*).

KiCad now shows a circle on that layer at every finding: radius 1.0 mm for a HARD finding and 0.6 mm for a SOFT one, 0.1 mm
line, at most the first 50 findings. They are ordinary graphic items on the layer, created in one undoable KiCad commit,
and they are **saved with the board if you save**. While any markers exist, the window shows a red notice above the board picture
saying so, and the plugin's *start session* and *show window* actions show a warning box. Use *Clear overlays* (a button in the
Controls tab, and the **Overlays** button in the board bar when they are on) before you save a board you will share.

## 7. Fix something and watch it update

In KiCad drag a part that has a finding to a better place and drop it. After a moment the header shows a provisional score
(tagged *provisional*, computed from the part that moved), then the exact one, the trend arrow turns and the finding
list and the history tab update. If the overlays were on, they are marked stale: press *Refresh overlays*.

Edits to tracks, vias, zones, the outline and nets are noticed the same way, a few seconds after you stop (the window log says
"you edited copper or the outline"); you do not need *Lint now*.

**Redraw overlays after my edits** (Controls tab, off by default) redraws shown overlays once you have been quiet for about 3
seconds, at most every 10 seconds. It is off because each redraw is one more entry in KiCad's undo list: with it on, `Ctrl+Z` after
an edit first undoes the redraw, not your edit, and the redraw clears KiCad's redo list. Turn it on only if you accept that.

Things to know:

- Parts you move yourself are **held** for the rest of the session: copperlint will not move them later, and an agent cannot.
  *Release holds* gives them back.
- A modal dialog open in KiCad (for example footprint properties) makes KiCad refuse reads and writes; copperlint
  shows *busy*, waits and queues what you asked for.
- Pad or net-name changes inside a footprint are not watched; press *Lint now* after those.

## 8. Attach design intent and a fab profile

Intent and the fab profile are attached **when the session is created**, by file location, not through the toolbar.

- **Intent:** copperlint reads `<board folder>/copperlint/design_intent.yaml`. It is checked for changes every two seconds, so
  saving the file re-lints; a file created after the session started is picked up too. Only entries with `status: approved`
  change the result; an agent only ever writes `proposed` entries, and you approve them (a person's action). In the window
  open the **Flow** tab and press *Review and approve the plan*: tick the entries you agree with and press *Approve
  selected* (see [review and approve in the window](flow.md#review-and-approve-in-the-window)). From a terminal:

  ```bash
  uv run copperlint intent check   --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb
  uv run copperlint intent approve --intent path/to/copperlint/design_intent.yaml --board path/to/board.kicad_pcb --by "Your Name" --all-proposed
  ```

- **Fab profile:** in the **Flow** tab press *Choose a fab profile* and pick your board maker's process; copperlint
  writes it into the intent file as `project.fab_profile`. By hand, name a profile from the `fab_profiles/` folder
  there (for example `jlcpcb_4l_standard`). An agent can also pass `fab` to `open_session` for a live session that is not open yet.

See [Design intent](intent.md) for the file itself.

## 9. Let Claude Code work on the open board

Register the MCP server once. Without a terminal: in the copperlint window open the **Agents** tab and press
*Connect a coding agent*. *Add copperlint to Claude Code* runs Claude Code's own `claude mcp add` for you (for every
project, with the full path of the Python that runs copperlint), and *Install the skills* copies the copperlint skills
into `~/.claude/skills`. Then start a new Claude Code session. Claude Code itself must be installed; for another MCP
client the dialog shows the configuration to copy.

From a terminal instead, run it through `uv` so it finds the environment of step 1 (use your own path):

```bash
claude mcp add copperlint -- uv run --directory /path/to/copperlint copperlint mcp-stdio
```

`copperlint mcp-config` prints this for you: the short `copperlint mcp-stdio` when `copperlint` is on your `PATH`, otherwise the
form with the full path of the Python that runs it (`<python> -m copperlint mcp-stdio`), for Claude Code and as generic JSON. Run it
inside the environment of step 1 (`uv run copperlint mcp-config`) so the path is that environment's Python.
The stdio command talks to the same daemon the toolbar button started, and starts it if needed.
If your terminal does not find `claude`, or you also want the copperlint skills in Claude Code, see
[Daemon and MCP](daemon-mcp.md) (sections *When the `claude` command is not found* and *Prompts and skills*).

Start the session in KiCad first (step 5), then ask Claude Code, for example:

> Use copperlint. Call `list_sessions` and work in the live session that is listed (do not open a new one). Get the lint
> report, fix the HARD findings first with `apply_actions` (a dry run first), and tell me what you changed.

What you see:

- Every `apply_actions` is **one KiCad commit named `copperlint: ...`**: parts move on your screen and Edit > Undo has one
  entry per step. The window's action log and history tabs list each step with the score after it.
- A step that would raise the number of HARD findings is **refused before anything moves**. If an agent groups steps in
  a `transaction` (begin, then commit) and the HARD count is higher at the end, copperlint rolls the whole group back
  with one more compensating commit (so that rollback is itself an undo entry).
- Locked footprints (locked in KiCad or by intent) and parts you moved by hand are never moved.
- Limits: 50 steps per transaction and 1000 per agent session; after 5 non-improving steps or 3 rollbacks the agent's writes
  stop until you press *Resume agents*.
- The **Controls** tab has *Pause agents*, *Commit agent work* and *Roll back agent work*; the Agents tab shows its calls.

## 10. Undo

Press `Ctrl+Z` in KiCad (undoes the last step, which may be the agent's). copperlint notices that the board went back to an
earlier state and tells the agent on its next write ("revert detected"), which then has to re-read the board before it
continues. *Revert to checkpoint* in the Controls tab goes back several steps at once.

## 11. Stop

- *Clear overlays* (window, or the toolbar action if you added it) removes the markers from the board.
- Closing the browser tab does not stop anything. *Close session* in the Controls tab ends the session; the board stays as it is.
- *Stop copperlint* in the Controls tab (press it twice) stops the daemon, as does `uv run copperlint stop`. Otherwise it exits by itself after 60 minutes without an open window, running
  job or open transaction. If KiCad closes first, the session reconnects when KiCad is back (waiting 2 to 10 seconds between tries).
- `uv run copperlint status` shows whether a daemon is running and its sessions.

## Troubleshooting

| Problem | Cause and fix |
| --- | --- |
| No **copperlint** button after installing from the Plugin and Content Manager | KiCad is still making the plugin's Python environment (a few seconds), or the API is off. Wait, then reopen the PCB editor; if it stays missing, use *Recreate Plugin Environment* (see above). On Linux, `python3` with the `venv` module must be on `PATH`. |
| The copperlint page says the install failed | No network, a proxy, or GitHub could not be reached. *Details* on the page shows pip's output. Fix the connection and press the button again: it retries the install. |
| No **copperlint** button in the PCB editor (developer install) | The plugin folder is not the one KiCad reads (check with `install-plugin --print-dir`), KiCad was not restarted or refreshed (*Tools > External Plugins > Refresh Plugins*), no Python interpreter is chosen in *Preferences > Plugins*, or you are in the project manager and not in the PCB editor. |
| Clicking the button does nothing | A copperlint page should open in your browser at once. If none opens, the error box (Windows) or KiCad's stderr names the problem. A common one: the checkout or its `.venv` moved or was rebuilt after `install-plugin`; run `install-plugin` again. |
| "Cannot connect to KiCad" or *No running KiCad ... found* in the Open dialog | The API is off (step 2) or KiCad was not restarted after turning it on. A KiCad with no board open, or a still-loading one, does not answer yet. With a Flatpak KiCad the plugin folder and the socket are under `~/.var/app/org.kicad.KiCad/` (use `--dest` for the folder). |
| Several KiCad windows | The toolbar button always uses the KiCad it was clicked in. The **Open...** dialog lists every instance it can reach. On **Windows only the first KiCad that was started has an API endpoint**; the others cannot be attached. On Linux and macOS each instance has its own socket. |
| Findings do not change after an edit | Part moves, rotations, flips, tracks, vias, zones, the outline and net lists are tracked on their own (copper a few seconds later). Pad changes are not: press *Lint now*. Copper is checked only while the copperlint window is visible. If the badge says *busy*, a KiCad dialog or a drag is open. |
| Overlays are stuck, stale or missing | The overlay layer is not enabled in KiCad's board setup, no layer was set in Controls, or the markers are stale after edits: *Refresh overlays*. *Clear overlays* removes every marker copperlint made; they are normal circles, so `Ctrl+Z` also works. |
| Window says *Login expired* or *Daemon stopped* | The daemon restarted or stopped. Click the toolbar button again or run `uv run copperlint app`. |
| Port in use or "another process holds the daemon lock" | By default the daemon takes any free port, so a clash only happens with a fixed `--port`. Run `uv run copperlint status`; if it shows a daemon, `copperlint stop`. If it shows none but the error persists, end the stale `copperlint` Python process in the task manager. |
| The agent opened a second session on the same KiCad | Should not happen: `open_session` for live without a socket returns the session the plugin opened (or the one live session, when there is exactly one). If you run several KiCads, the agent must pass `kicad_socket`. |

## Differences between systems

| | Windows | macOS | Linux |
| --- | --- | --- | --- |
| Plugin folder | `Documents\KiCad\10.0\plugins` | `~/Documents/KiCad/10.0/plugins` | `~/.local/share/kicad/10.0/plugins` |
| KiCad API endpoint | named pipe, first instance only | Unix socket `/tmp/kicad/api.sock`, then `api-<pid>.sock` | same as macOS (Flatpak: under `~/.var/app/org.kicad.KiCad/`) |
| Error from the button | message box | stderr only | stderr only |
| Daemon files | `%LOCALAPPDATA%\copperlint` | `~/.cache/copperlint/run`, `~/.local/share/copperlint` | `$XDG_RUNTIME_DIR/copperlint`, `~/.local/share/copperlint` |

## What has been verified

The bridge (steps 5 to 7 and 9: reading, moving, one undo entry per step, user moves becoming holds, undo detection) is tested against
KiCad 10.0.8 in a container. The plugin scripts and the daemon's handling of the toolbar actions are covered by tests with a
simulated KiCad. The toolbar button itself, and the install from the Plugin and Content Manager, have not yet been confirmed on a real desktop KiCad, and nothing has been run on macOS (its paths follow KiCad's convention): if it does not appear, use
`copperlint app` and **Attach**, and please report it.
