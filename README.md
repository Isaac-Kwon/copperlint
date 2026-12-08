# copperlint

Lint and AI harness for PCB floorplanning in KiCad: engineering placement rules as machine-checkable lint,
a deterministic placer, a KiCad IPC bridge with live overlays, and an MCP server for coding agents.

## Documentation

Guides, the rule reference, the file schemas and a demo of the report viewer:
<https://isaac-kwon.github.io/copperlint/>

To build the site locally:

```bash
uv sync --group docs
uv run --no-sync python scripts/build_docs.py     # writes build/site
uv run --no-sync python -m http.server -d build/site 8000
```

The base path is taken from the `SITE_URL` environment variable (or `--site-url`); for a local preview the
default is fine, and the built pages use relative links.
