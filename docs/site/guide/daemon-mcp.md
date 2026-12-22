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

The daemon opens the window itself, in your browser or in the [desktop app](desktop-app.md), with a one-time link that works once, for about 20 seconds.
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

The server offers 28 tools:

| Group | Tools |
| --- | --- |
| Sessions | `list_sessions`, `open_session`, `get_board_summary` |
| Reading | `get_lint_report` (`violation`: one finding in full), `get_components`, `get_pins`, `get_placement_map`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph` |
| Changing | `apply_actions` (`dry_run`: preview only), `apply_fix`, `transaction` (`op`: begin, commit, rollback, revert) |
| KiCad | `overlays` (`op`: render, clear), `select_in_kicad`, `export_copy` |
| Flow and jobs | `get_flow`, `run_placer`, `run_drc`, `get_job`, `cancel_job`, `request_human_checkpoint` |
| Planning | `get_planner_context`, `propose_intent`, `get_assembly`, `assembly_step`, `propose_assembly` |

Tools that differed only in one argument are one tool with that argument. The old names (`get_violation`,
`preview_actions`, `begin`, `commit`, `rollback`, `revert_to`, `render_overlays`, `clear_overlays`) are no longer listed,
but a call to one still works with its old arguments, so saved prompts and scripts keep running.

### Stage tool sets

A model picks better from a short list. copperlint can give an MCP client only the tools of one stage: the
common tools (`list_sessions`, `open_session`, `get_board_summary`, `get_flow`, `get_job`, `cancel_job`,
`request_human_checkpoint`, `select_in_kicad`) plus those of its profile.

| Profile | Adds to the common tools | `tools/list` |
| --- | --- | --- |
| `planner` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_board_digest`, `get_project_docs`, `get_netgraph`, `get_planner_context`, `propose_intent`, `get_assembly`, `propose_assembly` | 19 tools, 19.7 kB |
| `placer` | `get_lint_report`, `get_components`, `get_pins`, `get_facts`, `get_placement_map`, `get_assembly`, `apply_actions`, `apply_fix`, `transaction`, `overlays`, `run_placer`, `run_drc`, `export_copy` | 21 tools, 18.3 kB |
| `assembly` | `get_lint_report`, `get_components`, `get_assembly`, `assembly_step`, `propose_assembly`, `overlays`, `export_copy` | 15 tools, 15.7 kB |
| `all` (default) | every tool | 28 tools, 29.3 kB |

The `copperlint-planner` skill needs `planner`, `copperlint-placer` needs `placer`, the `assemble_board` prompt
needs `assembly`, and `copperlint-flow` needs `all` (or `dynamic` below).

Stage tool sets are off until you turn them on: *Settings* in the copperlint window, *Stage tool sets for coding
agents*, or `stage_profiles` in the `[mcp]` section of `config.toml`.

- `off` (default): every client lists every tool. A client that asks for a profile still gets every tool; the
  server's instructions say so, and the daemon log says it once.
- `connect`: a client asks for its profile when it connects. Without one it gets `all`.
- `dynamic`: as `connect`, and a client that asks for no profile follows the flow stage of its board: `planner`
  up to the approve stage, `planner` and `assembly` at the assemble stage, `placer` from the place stage on and
  on a finished board. When the stage changes, the server's next answer to that client starts with
  `notifications/tools/list_changed`, sent as a short event stream before the answer; no stream stays open. A
  client that accepts only JSON sees the new list at its next `tools/list`. Only these clients get
  `tools.listChanged: true` in the server's capabilities.

A client asks for a profile like this:

```bash
claude mcp add copperlint-planner -- copperlint mcp-stdio --profile planner
copperlint mcp-config --profile placer          # the same for other clients
```

Over HTTP it is `/mcp?profile=planner`, or the header `Copperlint-Profile: planner`. An unknown profile is
refused when the client connects. A call of a tool outside the list is refused with the error `not_in_profile`,
which names the tool set the client has, the one that holds the tool, and how to connect for it
(`--profile placer`, or `all` for every tool). An old tool name follows the tool it became: `begin` is a
`transaction` call, so it is in `placer`. A changed setting applies to clients that connect afterwards.

The window saves its *Settings* in `settings.json` in the daemon's data folder. A value saved there wins over the
same key in `config.toml`:

```toml
[mcp]
stage_profiles = "connect"   # off | connect | dynamic

[chat]
stage_tools = true           # the AI chat's stage tool sets, see AI chat
```

`GET /api/v1/settings` lists the settings and `POST /api/v1/settings` with `{"values": {"mcp.stage_profiles":
"dynamic"}}` changes them; both take only the window's login.

Agents optimise only what the report measures. `apply_actions` with `dry_run: true` is a dry run with score before and
after; without it, `apply_actions` applies one step (one undo entry in KiCad) and refuses a set that would raise the HARD
count unless told otherwise; `transaction` `commit` rolls the whole transaction back if the HARD count rose. Locked and
held footprints are never moved, and an offline session writes only to a new folder through `export_copy`.

The planning tools belong to the [planner agent](planner.md): `get_planner_context` returns the parts, datasheets and
open questions, and `propose_intent` writes cited entries as `status: proposed`, which change no lint result until
a person approves them. `get_project_docs`, `get_netgraph` and `propose_assembly` are used to build the assembly plan
of a large board; see [planning a large board](planning.md).

## Variants and the colour map

`run_placer` with `variants` (2 to 8) makes that many placement candidates for the board, or for one group with a
`cluster` scope. Nothing is applied. Read them with `get_assembly` and `kind: variants`: the rank table first, then the
moves of each candidate in pages. The person compares and picks in the window (see [placement variants](variants.md)).
An agent does not pick, and it does not send a candidate's moves through `apply_actions`. It can run, list and show
the candidates and point the person to the window, where only the person picks. Routing previews run on a copy and are never applied.

The colour map **Where can it go?** is a window feature, a read-only question to the daemon about one part. It moves
nothing. An agent can ask the same question with `get_placement_map` (placer profile). See [placing a group by hand](hand.md#where-can-it-go).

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

The server also offers four MCP prompts. A prompt is a text template that tells the agent which tools to call in
which order; it runs nothing itself. In Claude Code they appear as slash commands of the server.

| Prompt | Does |
| --- | --- |
| `zero_to_placing` | Orchestrator: takes the board through the stages from wherever it stands and stops where you decide. See [from schematic to placed board](flow.md). |
| `plan_board` | Planner: reads the parts and datasheets and proposes cited design intent for you to approve. See [planner agent](planner.md). |
| `assemble_board` | Executor: works through the assembly plan of a large board one cluster at a time; it changes the plan only by split, merge and skip. See [staged assembly](assembly.md). |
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
