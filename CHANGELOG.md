# Changelog

User-facing changes per release.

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
