# Daemon and MCP for coding agents

The daemon is one process per user. It holds the board sessions (live, offline or report-only), watches the files,
runs jobs (DRC, human checkpoints) and serves both the dashboard and the MCP server.

```bash
copperlint serve [--port PORT] [--detach] [--idle-exit MIN]
copperlint status      # shows the running daemon, never the token
copperlint stop
```

## Security

The daemon binds to the loopback interface only. Requests need a per-session bearer token (or a login cookie obtained
from a one-time launch code), and the Host and Origin headers are validated. Board data is never sent anywhere; the
only outbound traffic allowed is to an LLM endpoint you configured yourself.

## MCP

`copperlint mcp-stdio` speaks MCP over stdio and proxies to the daemon (starting it unless `--no-start`). Print the
configuration for your client with:

```bash
copperlint mcp-config          # Claude Code command and generic JSON
copperlint mcp-config --http   # direct HTTP configuration with the current token
```

For Claude Code: `claude mcp add copperlint -- copperlint mcp-stdio`.

The server offers 25 tools:

| Group | Tools |
| --- | --- |
| Sessions | `list_sessions`, `open_session`, `get_board_summary` |
| Reading | `get_lint_report`, `get_violation`, `get_components`, `get_facts` |
| Changing | `preview_actions`, `apply_actions`, `apply_fix`, `begin`, `commit`, `rollback`, `revert_to` |
| KiCad | `render_overlays`, `clear_overlays`, `select_in_kicad`, `export_copy` |
| Flow and jobs | `get_flow`, `run_placer`, `run_drc`, `get_job`, `request_human_checkpoint` |
| Planning | `get_planner_context`, `propose_intent` |

Agents optimise only what the report measures. `preview_actions` is a dry run with score before and after;
`apply_actions` applies one step (one undo entry in KiCad) and refuses a set that would raise the HARD count unless
told otherwise; `commit` rolls the whole transaction back if the HARD count rose. Locked and held footprints are never
moved, and an offline session writes only to a new folder through `export_copy`.

The planning tools belong to the [planner agent](planner.md): `get_planner_context` returns the parts, datasheets and
open questions, and `propose_intent` writes cited entries as `status: proposed`, which change no lint result until
a person approves them.

## Prompts and skills

`get_flow` says where the board stands between schematic and placed board and how to do the next stage;
`run_placer` runs the placer on the open board as one undoable step. See [from schematic to placed board](flow.md).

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
