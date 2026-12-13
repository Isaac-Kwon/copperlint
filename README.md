<div align="center">

<img src="docs/site/assets/logo.svg" alt="" width="96" height="96">

# copperlint

**Lint and AI harness for PCB floorplanning in KiCad**

Engineering placement rules as machine-checkable lint, a deterministic placer,
a KiCad IPC bridge with live overlays, and an MCP server for coding agents.

[![CI](https://github.com/Isaac-Kwon/copperlint/actions/workflows/ci.yml/badge.svg)](https://github.com/Isaac-Kwon/copperlint/actions/workflows/ci.yml)
[![Docs](https://github.com/Isaac-Kwon/copperlint/actions/workflows/pages.yml/badge.svg)](https://isaac-kwon.github.io/copperlint/)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab)
![KiCad 10](https://img.shields.io/badge/KiCad-10.0-314cb0)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[**Documentation**](https://isaac-kwon.github.io/copperlint/) ·
[Quickstart in KiCad](https://isaac-kwon.github.io/copperlint/guide/quickstart-kicad/) ·
[Rule reference](https://isaac-kwon.github.io/copperlint/rules/) ·
[Report viewer demo](https://isaac-kwon.github.io/copperlint/demo/)

</div>

---

copperlint turns the placement rules that PCB engineers carry in their heads into checks a machine can run.
Every finding comes with a measured value and the limit it was judged against, so a person, the placer and a
coding agent all work from the same report.

## Features

- 🔍 **Lint** — reads a `.kicad_pcb` and never writes it. HARD rules are defects, SOFT rules are costs to
  reduce, and MANUAL items show up in every report as attested or unattested. The report is deterministic:
  the same inputs give a byte-identical report body.
- 🎛️ **Mixed-signal aware** — decoupling, references, converters, ground domains, analog front ends,
  guard rings and switcher loops, not only generic spacing.
- 📐 **Design intent** — a YAML file for groups, anchors, per-part limits and constraints. Agents may
  propose entries, but only entries a person approved are used.
- 🧩 **Deterministic placer** — places or repairs a floorplan under the same rules, deterministic per seed,
  and writes a separate copy of the board.
- 🖥️ **Live in KiCad** — a bridge over KiCad's IPC API re-lints as you drag parts, draws overlays and applies
  changes as commits, so every step is one undo entry. Locked footprints are never moved.
- 🤖 **MCP server and skills** — coding agents read the report, propose intent and move parts on the open
  board, with planner, placer and flow skills included.
- 📏 **KiCad custom rules** — compiles approved intent and the fab profile into `.kicad_dru` rules, so KiCad's
  own DRC enforces them.
- 🔒 **Stays on your machine** — the daemon and dashboard bind to loopback with a per-session token. The only
  outbound traffic is to an LLM endpoint you configure yourself. No telemetry.

## How it fits into KiCad

```text
 KiCad board (.kicad_pcb)  --read-only-->  copperlint lint  -->  report (JSON)  -->  viewer / dashboard
        ^                                        |
        | undoable IPC commits                   +--> placer: writes a separate copy of the board
        |                                        +--> .kicad_dru export: managed block of custom rules
 copperlint daemon  <---- MCP (stdio) ---- coding agents
```

## Install

### In KiCad (no terminal)

You need KiCad **10.0**. In the **Plugin and Content Manager**, click **Manage...**, add this repository,
then install **copperlint** from the *Plugins* tab:

```text
https://isaac-kwon.github.io/copperlint/pcm/repository.json
```

Open a board in the PCB editor and press **copperlint: start session** in the top toolbar. The
[KiCad quickstart](https://isaac-kwon.github.io/copperlint/guide/quickstart-kicad/) walks through it step by step.

### Desktop app (Windows)

A Windows app that shows the copperlint window and brings its own copy of copperlint, so it needs no Python.
**The first desktop release is not published yet.** It will be `copperlint_<version>_x64-setup.exe` on the
[GitHub Releases page](https://github.com/Isaac-Kwon/copperlint/releases). The installer is not code-signed: in the
SmartScreen notice choose **More info**, then **Run anyway**. See
[Desktop app (Windows)](https://isaac-kwon.github.io/copperlint/guide/desktop-app/).

### From a checkout

copperlint needs Python 3.11 or newer and is managed with [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/Isaac-Kwon/copperlint
cd copperlint
uv sync
uv run copperlint --help
```

## Quick start

```bash
uv run copperlint lint path/to/board.kicad_pcb --summary
```

This prints the score, the findings per rule and the top findings. The exit code is `0` with no HARD
violation, `1` with one, and `2` on a usage or input error. Use `-o report.json` to save the full report and
open it in the [report viewer](https://isaac-kwon.github.io/copperlint/demo/).

| Command | What it does |
| --- | --- |
| `copperlint lint BOARD` | Lint a board (`--drc` also runs KiCad's DRC; needs `kicad-cli` on the `PATH`) |
| `copperlint facts BOARD` | Print the derived board facts as JSON |
| `copperlint place BOARD` | Run the deterministic placer; writes a separate copy |
| `copperlint dru BOARD` | Compile approved intent into KiCad custom rules (`--in-place` edits only a managed block of `.kicad_dru`) |
| `copperlint serve` | Start the local daemon that serves the dashboard and the MCP server |
| `copperlint mcp-stdio` | MCP server over stdio for coding agents |
| `copperlint install-skills` | Copy the planner, placer and flow skills to `~/.claude/skills` |

For Claude Code: `claude mcp add copperlint -- copperlint mcp-stdio`. Other clients: see
[Daemon and MCP](https://isaac-kwon.github.io/copperlint/guide/daemon-mcp/).

## Learn more

- [Why copperlint](https://isaac-kwon.github.io/copperlint/philosophy/)
- [From schematic to placed board](https://isaac-kwon.github.io/copperlint/guide/flow/)
- [Lint and reports](https://isaac-kwon.github.io/copperlint/guide/lint/) ·
  [Design intent](https://isaac-kwon.github.io/copperlint/guide/intent/) ·
  [Placer](https://isaac-kwon.github.io/copperlint/guide/placer/)

The documentation is available in English, 한국어, Italiano, Français and Deutsch.

## Building the documentation

```bash
uv sync --group docs
uv run --no-sync python scripts/build_docs.py     # writes build/site
uv run --no-sync python -m http.server -d build/site 8000
```

The base path is taken from the `SITE_URL` environment variable (or `--site-url`); for a local preview the
default is fine, and the built pages use relative links.

<details>
<summary><b>Translations</b></summary>

English is the site root; each other language is a second MkDocs build in `build/site/<code>/` (Korean `ko`,
and `it`, `fr`, `de`), listed in `LANGUAGES` in `scripts/build_docs.py`, with a language selector that keeps
the current page.

To translate, add `docs/site/<code>/` files that mirror the English paths (`index.md`, `guide/*.md`) and start
each with front matter `translates: <hash>`, the value `python scripts/build_docs.py --hash docs/site/<english page>`
prints. A build lists stale and missing pages as warnings, never as a failure.

A page without a translation shows the English page, so the nav never breaks; generated rule, schema and demo
pages stay English. Nav labels and the dark/light toggle texts of a language go into its `LANGUAGES` row.

</details>

## License

[MIT](LICENSE)
