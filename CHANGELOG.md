# Changelog

User-facing changes per release.

## Unreleased

### Desktop and window

- The desktop app no longer shows its window through a background program started by another copy of the app
  or before the app was last built or installed (same version, older files): it offers to stop it and start its own.
- New: the copperlint window can show Korean. Choose the language in Settings (`window.language`: auto, en, ko);
  the default follows the system language. Texts from the daemon, such as rule messages, stay English.
- New: the desktop app's menu, dialogs, window titles, splash page and installer are available in Korean. The
  language follows the window's language setting (`auto` uses the Windows display language).
- New: the board picture in the copperlint window is an interactive board view. The wheel zooms at the pointer, drag
  pans, buttons and the keys + - 0 and arrows zoom, fit and move. Parts show their reference, value where there is room
  and a tint by kind; hovering one shows its details and findings. Every part with a finding is marked by its worst
  tier (switch it off with "Mark findings"), clicking one selects its finding in the list, and the selected finding
  is drawn with what its rule measured (gap, overlap or limit ring) next to a panel with the numbers. A legend says
  what the picture and its colours mean.

### Placement

- New: "Clear the board" (Flow tab, Start fresh block). A person presses it in the window and confirms; it moves every
  part that is not locked into a grid beside the board outline, plus the held parts the person releases in the same
  dialog (asked every time), and turns on ignoring the current placement. It is one transaction: one undo step in KiCad,
  a change to the copy on an offline session, refused on a report session; the board file is never written. It is the
  only change that keeps a rise of the HARD count (HARD-OUTLINE rises while the parts are off the board, which the
  answer says is expected); every other change is still rolled back when HARD rises. The exemption is logged with who,
  when, HARD before and after, and the parts moved. Window login only: no agent, MCP tool or command can start it.

- New: a per-board switch, "Ignore the current placement" (Flow tab, Start fresh), for a board that is partly
  placed. While it is on (`project.found_placement: ignore` in the design intent file), the positions found on the
  board carry no intent: the flow shows the place stage as a fresh start (the placer from scratch) and refine waits
  for it, `run_placer` without a mode starts from scratch, the assembly stages every part that is not locked or held
  anew (a plan written as trusted is read as untrusted, and its file and plan hash stay as they are; new plans are
  written untrusted), and coding agents are told the positions carry no intent. The switch moves nothing by itself and
  the lint report judges the same findings. Only a person sets it, in the window; an agent sees it read-only. Turning
  it on asks which held parts to release (select all or none); released parts become like any other unlocked part,
  kept holds stay where they are. Locked parts never move.

### Layout patterns

- New: the design intent has a `layout_patterns` section for channel arrays, mirrored pairs, daisy chains, signal
  flow, resistor banks, connector rails, rows, grid tidying, block rooms and test points. Only approved entries count.
- New rules, all SOFT: SYM-CHANNEL, PAT-GRID, PAT-BLOCK, PAT-ORDER, CHAIN-HOP, BANK-CROSS, EDGE-PITCH, FLOW,
  ROW-ALIGN, GRID-SNAP and TESTPOINT.
- New action `apply_pattern` moves the parts of one entry in one undoable step, with a dry run first. Locked, held and
  anchored parts stay, and no part changes board side.
- `run_placer` and `copperlint place` take `patterns: rigid|off` (`--patterns`). By default an approved array or mirror
  whose channels already agree moves as one body.
- The planner agent can draft arrays, mirrors, chains, banks and connector rails from the netlist and the sheets.
- KiCad's Repeat Layout is not used, and no copper is copied.
- See the [layout patterns guide](docs/site/guide/patterns.md).

### Fixes

- Settings and Keys in the copperlint window opened nothing and left the window unclickable until Esc. They open
  again.

## 0.2.0

### Desktop app (Windows)

- New: copperlint desktop shows the copperlint window in its own frame instead of a browser tab. It brings its own
  copy of copperlint, so it needs no Python. It installs for your account only.
- You choose who runs the background program (the daemon): the desktop app or the KiCad plugin. With the desktop
  app, the KiCad buttons hand over to it. The app asks before acting on a daemon that does not match your choice or
  its version.
- New **copperlint: status** button in KiCad: see the daemon, switch who runs it, or stop an idle one.
- The app checks GitHub for a newer release and installs nothing without asking. It installs only updates
  signed with the project's update key.
- Closing the window while an update installs no longer ends it half way: the app says the update continues and
  closes by itself when it is done or stopped. The "background program has stopped" message no longer appears
  during an update.
- An update put off to the next start is offered for installing at that start even when the background program is
  already running. A busy one is not stopped.
- Updating, installing over or uninstalling the app can close the MCP connections of AI coding tools itself, after
  saying what it will close and getting your yes. The tool then has to reconnect. A silent run closes nothing.
- When the running daemon does not match your choice, the message names versions only where they differ.
- With no board open, the window says so instead of showing a broken picture.
- The installer is not code-signed, so Windows SmartScreen warns before running it.
- See the [desktop app guide](docs/site/guide/desktop-app.md). The app does not add the KiCad buttons; install the
  plugin for those.

### Also in this release

- Fixed: copies installed from the wheel (pip, uv, the KiCad plugin), including 0.1.1, lacked the fab profiles and
  file schemas, so `--fab <name>` found nothing and checking an intent file failed.
- Staged assembly for large boards, with an assembly tab in the window and a chat assistant that works on the board.
- A guided path from a finished schematic to a placed board; every flow stage can be done from the window.
