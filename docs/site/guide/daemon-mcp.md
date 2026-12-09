# Daemon and MCP for coding agents

The daemon is one process per user. It holds the board sessions (live, offline or report-only), watches the files,
runs jobs (DRC, human checkpoints) and serves both the dashboard and the MCP server.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN] [--launch-url-on-console]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## Security

The daemon binds to the loopback interface only. Requests need a per-session bearer token (or the login cookie of a
copperlint window), and the Host and Origin headers are validated. Board data is never sent anywhere; the only
outbound traffic allowed is to an LLM endpoint you configured yourself.

A person's actions (approving intent, answering an assembly step, the chat's run buttons, releasing holds) take only
a window's login, never the bearer token. That keeps MCP clients and chat models out.

### How a window logs in

The daemon opens the window in your browser itself, with a one-time link that works once, for about 20 seconds.
`copperlint app`, `copperlint view` and the KiCad button only ask the daemon for a window; the answer says whether it
opened one, never the link. So a program that holds the bearer token (a coding agent, a script) can make a window
appear, but it does not get a login. The daemon opens at most one window every 2 seconds and six a minute.

Every open window shows a notice when another browser logs in (*New window login 3fa2c1d0, 14:02*) with *Sign out*.
**Logins** in the window's header (key `a`) lists the active logins: how each came (opened by copperlint, link for
another browser, link from the daemon console), when it started, when it was last seen and how many person actions
it took. *Sign out* ends a login at once: its next request is refused and its event stream closes. A link opened a
second time shows *This link was already used*; the first login stays, so check the list.

To log in another browser (both are yours to use, not an agent's):

- *Link for another browser* in **Logins** makes a one-time link, valid for two minutes, and shows it in that window.
- `copperlint serve --launch-url-on-console` runs the daemon in the foreground of a terminal and prints each window's
  link there instead of opening a browser; `copperlint status` and a banner in the window say so. A daemon in the
  background (`--detach`, or one started by `copperlint app`) refuses this option.

`copperlint app --print-url` and `--no-browser` were removed: a printed link is a login for whatever ran the command.

What this does not stop: a program that runs as your user on this machine can still tamper. It can read the link off
the browser's command line while the browser starts, take the browser's cookie, or run a changed copy of the daemon.
Such a login still shows in **Logins** and in the daemon log, which records every window opened and every login with
a short login id (never the code, the token, the cookie or the CSRF value). The plan's step log keeps that id on every
assembly answer given as the person.

## MCP

`copperlint mcp-stdio` speaks MCP over stdio and proxies to the daemon (starting it unless `--no-start`). Print the
configuration for your client with:

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

For Claude Code: `claude mcp add copperlint -- copperlint mcp-stdio`. When `copperlint` is not on your `PATH`, register
the command that `copperlint mcp-config` prints instead; run it inside copperlint's environment (for example
`uv run copperlint mcp-config`) so it names that environment's Python.

### When the `claude` command is not found

`/mcp` inside Claude Code reconnects, enables or disables servers that are already registered; it cannot add one. If your
terminal does not find `claude` (for example when you use only the VS Code extension), use either of these:

- **The CLI inside the VS Code extension.** The extension keeps the `claude` program in its folder under
  `resources/native-binary/`. On Windows, with the newest version folder of the extension:

  ```powershell
  & "$env:USERPROFILE\.vscode\extensions\anthropic.claude-code-<version>-win32-x64\resources\native-binary\claude.exe" mcp add copperlint -- <command printed by copperlint mcp-config>
  ```

  This registers the server for this project folder and your account only (Claude Code's default `local` scope).

- **A `.mcp.json` file** in the project folder, holding the generic JSON that `copperlint mcp-config` prints. Claude Code
  asks once whether to allow the server when the next session starts. The file holds a path that is valid only on your
  machine, so do not commit it.

Then start a new Claude Code session, or pick copperlint in `/mcp` and reconnect. `/mcp` lists the server and its state.

The server offers 27 tools:

| Group | Tools |
| --- | --- |
| Sessions | `list_sessions`, `open_session`, `get_board_summary` |
| Reading | `get_lint_report` (`violation`: one finding in full), `get_components`, `get_pins`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph` |
| Changing | `apply_actions` (`dry_run`: preview only), `apply_fix`, `transaction` (`op`: begin, commit, rollback, revert) |
| KiCad | `overlays` (`op`: render, clear), `select_in_kicad`, `export_copy` |
| Flow and jobs | `get_flow`, `run_placer`, `run_drc`, `get_job`, `cancel_job`, `request_human_checkpoint` |
| Planning | `get_planner_context`, `propose_intent`, `get_assembly`, `assembly_step`, `propose_assembly` |

Tools that differed only in one argument are one tool with that argument. The old names (`get_violation`,
`preview_actions`, `begin`, `commit`, `rollback`, `revert_to`, `render_overlays`, `clear_overlays`) are no longer listed,
but a call to one still works with its old arguments, so saved prompts and scripts keep running.

Agents optimise only what the report measures. `apply_actions` with `dry_run: true` is a dry run with score before and
after; without it, `apply_actions` applies one step (one undo entry in KiCad) and refuses a set that would raise the HARD
count unless told otherwise; `transaction` `commit` rolls the whole transaction back if the HARD count rose. Locked and
held footprints are never moved, and an offline session writes only to a new folder through `export_copy`.

The planning tools belong to the [planner agent](planner.md): `get_planner_context` returns the parts, datasheets and
open questions, and `propose_intent` writes cited entries as `status: proposed`, which change no lint result until
a person approves them.

## Prompts and skills

`get_flow` says where the board stands between schematic and placed board and how to do the next stage;
`run_placer` runs the placer on the open board as one undoable step. See [from schematic to placed board](flow.md).

Jobs run in the background. `get_job` takes `wait_s` (0 to 60): it blocks until the job's status or stage changes or
the time is up, and a running placer job carries `progress` (stage, candidates used, elapsed seconds), so an agent
waits instead of polling. `cancel_job` stops a running placer job at its next budget check; nothing is applied and the
status is `cancelled`. `run_placer` takes `time_cap_s` (1 to 600, default 120): at the cap the best placement so far
is applied and the result says `time_capped`. Without `mode` it runs scratch when more than half of the movable parts
lie outside the board outline, else improve, and the result says which and why. `get_lint_report` with
`view: "summary"` answers in under 1 kB (counts by tier and rule, parts outside the outline, the ten parts with most
findings); a `cursor` takes no other argument, so change a filter by starting again without it.

The server also offers three MCP prompts. A prompt is a text template that tells the agent which tools to call in
which order; it runs nothing itself. In Claude Code they appear as slash commands of the server.

| Prompt | Does |
| --- | --- |
| `zero_to_placing` | Orchestrator: takes the board through the stages from wherever it stands and stops where you decide. See [from schematic to placed board](flow.md). |
| `plan_board` | Planner: reads the parts and datasheets and proposes cited design intent for you to approve. See [planner agent](planner.md). |
| `place_board` | Placer: fixes the lint report in small undoable steps; it needs approved intent. See [placer agent](placer-agent.md). |

All take the arguments `session_id`, `board_path` and `focus`, all optional; `zero_to_placing` also takes
`plan_path`, a plan made elsewhere to merge in as proposed entries.

To teach Claude Code the same workflows as skills, copy the skills of the repository into your skills folder:

```bash
copperlint install-skills              # copies skills/* to ~/.claude/skills
copperlint install-skills --print-dir  # shows the folder and exits
copperlint install-skills --force      # overwrite the files of skills that already exist
```

The skills are not installed with the package. Run `copperlint install-skills` once (`uv run copperlint install-skills`
inside copperlint's environment), and again with `--force` after an update to get the new versions. Claude Code reads the
skills folder when a session starts, so open a new session afterwards; `copperlint-flow`, `copperlint-planner` and
`copperlint-placer` then appear among its skills. The skills call the MCP server, so register it as well (see above).
