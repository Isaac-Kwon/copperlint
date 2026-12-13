# Desktop app (Windows)

copperlint desktop is a Windows app that shows the copperlint window in its own frame instead of a browser tab. It
brings its own copy of copperlint, including the background program (the daemon), so it needs no Python.

!!! warning "Not published yet"
    The first desktop release is not published yet. The app will be on the
    [GitHub Releases page](https://github.com/Isaac-Kwon/copperlint/releases); until a release there has an installer,
    use the [KiCad plugin](quickstart-kicad.md) or a checkout. The KiCad side of the app (the hand-off and the status
    button) is not in the 0.1.1 plugin package either; it arrives with the next release.

## Install

1. From the [Releases page](https://github.com/Isaac-Kwon/copperlint/releases), download
   `copperlint_<version>_x64-setup.exe`.
2. Run it. The installer is not code-signed, so Windows SmartScreen says *Windows protected your PC*. Choose
   **More info**, then **Run anyway**. Do this only for a file you downloaded from that page.
3. The app installs for your account only and needs no administrator rights. It appears in the Start menu as
   **copperlint desktop**.

The app uses Microsoft's WebView2 runtime, which Windows 11 includes. Where it is missing, the installer downloads it.

The app does not add the button in KiCad. For that, install the [plugin](quickstart-kicad.md) as well.

## Who runs the background program

One daemon serves the copperlint window, the KiCad button and coding agents (MCP). You choose which copy of
copperlint starts it:

| Choice | The daemon is started from | The app |
| --- | --- | --- |
| **Desktop app** (recommended) | the copy installed with the app | starts it and shows its window |
| **KiCad plugin** | the plugin's Python environment in KiCad | only shows its window |

You are asked once: by the app at its first start, or, when the app is installed, at your first press of a copperlint
button in KiCad. You can change the choice at any time:

- in the copperlint window: **Settings**, section *copperlint daemon*. If the running daemon does not fit your new
  choice, press **Stop now**;
- in KiCad: the **copperlint: status** button (below).

A daemon that is working on a board is never stopped for a switch: copperlint says it is busy, and you try again when
it has finished.

With **Desktop app**, the KiCad buttons (all but **copperlint: status**) hand over to the app, which opens the window;
no browser tab and no progress
page appear. With **KiCad plugin**, or without the app, the buttons work as described in the
[quickstart](quickstart-kicad.md).

### Coding agents (MCP)

MCP clients keep connecting to `copperlint mcp-stdio`. It uses whichever daemon is running, and when none runs it
starts the one you chose, so a client set up earlier needs no change after a switch (one exception is below). (A
copperlint older than the
desktop app does not know about the choice and starts its own daemon when none runs.)

Without a Python installation, register the program that comes with the app. The window's coding agent setup does
this when the app's daemon is running. By hand, for Claude Code:

```powershell
claude mcp add copperlint -- "$env:LOCALAPPDATA\copperlint desktop\copperlint\copperlint.exe" mcp-stdio
```

With the choice **KiCad plugin**, that bundled program does not start a daemon: start copperlint from KiCad first.
See [Daemon and MCP](daemon-mcp.md) for the tools and other clients.

## Status window in KiCad

The **copperlint: status** button in the PCB editor's toolbar opens a small page in your browser. It shows whether the
daemon is running, who started it, its program, port and version, the plugin and app versions, whether this KiCad is
connected, how many board sessions, MCP clients and window logins there are, and your choice. Its buttons open the
copperlint window, choose or switch who runs the daemon, stop an idle daemon, and close the page. The page closes by
itself after about 10 minutes without being looked at.

The same page opens on its own when a button press needs an answer first: no choice has been made yet, the running
daemon is not the one you chose, or you chose the desktop app and it is not installed.

## When versions or choices do not match

The app never silently uses a daemon that does not match your choice or its own version. It asks:

| Situation | Buttons |
| --- | --- |
| You chose the desktop app, but a daemon from elsewhere, or of another version, is running | **Switch: stop it and start the app's**, **Open it in the browser**, **Quit** |
| You chose the KiCad plugin, and its daemon is a different version from the app | **Open in this app anyway**, **Open in the browser**, **Quit** |
| You chose the KiCad plugin, but the app's daemon is running | **Open it anyway**, **Stop it**, **Quit** |
| You chose the KiCad plugin, and no daemon is running | **Switch to the desktop app**, **Quit** (then start copperlint from KiCad) |

A busy daemon is not stopped. A daemon older than the desktop app cannot say whether it is busy, so the app asks before
stopping it. A window showing a daemon that does not match has its version and origin in the title bar.

Closing the app's last window quits the app. The daemon keeps running until its usual idle time is over. The app's
**copperlint** menu has *Open in the browser*.

## Updates

- When the app starts, it asks GitHub whether a newer release exists. Turn this off with *Check for updates on start*
  in the **copperlint** menu; *Check for updates...* there checks when you want.
- Nothing is installed without asking: you choose **Install now** or **Later**. If copperlint is in use, you can choose
  **Update on next start**.
  At that start the app installs it before starting the daemon. If a daemon is already running, the app asks first
  (**Install now** or **Later**). A busy daemon is never stopped.
- Updates are signed, and the app refuses a download whose signature does not match. A build without an update key
  has updating switched off.
- The update check and download are the app's only outbound requests besides the LLM endpoint you configure yourself.
  They carry no board data.
- If an AI coding tool is connected to copperlint (MCP), the app says what it has to close and asks first. **Yes**
  closes those connections, and you reconnect the tool afterwards; **No** changes nothing. A silent run of the
  installer closes nothing and stops.

The app updates only itself. The KiCad plugin is updated in KiCad's Plugin and Content Manager.

## Where things are, and uninstall

| Folder | Holds |
| --- | --- |
| `%LOCALAPPDATA%\copperlint desktop` | the installed app and its copy of copperlint |
| `%LOCALAPPDATA%\copperlint` | your data: settings, the choice of who runs the daemon, logs (`run\desktop.log` for the app) |
| `%LOCALAPPDATA%\dev.isaack.copperlint.desktop` | the app window's browser data |

Uninstall **copperlint desktop** in Windows *Settings*, *Apps*. This removes the app and its registration and keeps
your copperlint data folder and your boards. If the app's daemon is busy, the uninstaller asks you to retry or cancel.
If an AI coding tool is connected to copperlint (MCP), the
uninstaller, like an installer run over an earlier version, asks before it closes that connection.

Afterwards, if you had chosen **Desktop app**, the KiCad button opens the status window; press
**Use the KiCad plugin**. Register coding agents again if they pointed to the program inside the app's folder.

## One limitation to know

To open a window, the daemon starts the app (or your browser) with a one-time login link on its command line, valid for
about 20 seconds. Another program running as your user could read it there. Such a login is listed under **Logins** in
the window; see [how a window logs in](daemon-mcp.md#how-a-window-logs-in).
