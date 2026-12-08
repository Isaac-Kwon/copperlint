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

The server offers 21 tools:

| Group | Tools |
| --- | --- |
| Sessions | `list_sessions`, `open_session`, `get_board_summary` |
| Reading | `get_lint_report`, `get_violation`, `get_components`, `get_facts` |
| Changing | `preview_actions`, `apply_actions`, `apply_fix`, `begin`, `commit`, `rollback`, `revert_to` |
| KiCad | `render_overlays`, `clear_overlays`, `select_in_kicad`, `export_copy` |
| Jobs | `run_drc`, `get_job`, `request_human_checkpoint` |

Agents optimise only what the report measures. `preview_actions` is a dry run with score before and after;
`apply_actions` applies one step (one undo entry in KiCad) and refuses a set that would raise the HARD count unless
told otherwise; `commit` rolls the whole transaction back if the HARD count rose. Locked and held footprints are never
moved, and an offline session writes only to a new folder through `export_copy`.
