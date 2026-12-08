# copperlint

Lint and AI harness for PCB floorplanning in KiCad: engineering placement rules as machine-checkable lint,
a deterministic placer, a KiCad IPC bridge with live overlays, and an MCP server for coding agents.

## Before any work
If `docs/private/share/README.md` exists on this machine, read it, then `STATUS.md` and `04-invariants.md`
there. It is local-only and git-ignored, so it is absent inside git worktrees: there, use the absolute path
your brief gives. Never quote, copy or link its content in committed files or commit messages.

## Hard rules
- **Private data**: never open, copy, hash, snapshot or log anything under `private/` or `docs/private/`
  (except the shared agent docs you were pointed to, and `private/corpus/`, the local test-board corpus fetched
  from public sources: read it for validation, never commit it). Never send board data to any service other than an LLM
  endpoint the user configured. The few committed test boards in `fixtures/` stay, with their licence recorded; new
  test boards go to `private/corpus/` only.
- **The user's board file is never written directly.** Live changes go through KiCad IPC commits (undoable);
  offline output goes to a separate copy. Locked footprints are never moved.
- **Core purity**: `core`, `rules`, `intent`, `solver` import no KiCad, network or file-writing modules.
- **Units**: lengths are int nanometres, angles int millidegrees inside the code; mm / degrees only at I/O.
- **Determinism**: same inputs give a byte-identical lint report; solver deterministic per seed.
- **Contracts**: files with `schema: copperlint/<kind>@<n>` and rule IDs are versioned; never reuse a rule ID.
- Commit messages describe changes in plain words; no internal planning IDs.

## Commands (once the package exists)
- Gates: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -m "not kicad and not bench and not live" -q -n auto`
- KiCad-dependent tests: `uv run pytest -m kicad` (needs `kicad-cli` on PATH)
- Golden reports changed? State the reason per rule in the commit body.

## Dependencies
Report every added / removed / upgraded package with name, version, licence and reason. Prefer a small
in-repo implementation. Non-permissive licences need owner approval.

## Git
Stage explicit paths only (never `git add -A` / `git add .`). Never force-push. Never `git worktree remove --force`
or recursively delete a worktree.
