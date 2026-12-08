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

### Translations

English is the site root; each other language is a second MkDocs build in `build/site/<code>/` (Korean `ko`, and
`it`, `fr`, `de`), listed in `LANGUAGES` in `scripts/build_docs.py`, with a language selector that keeps the current
page. To translate, add `docs/site/<code>/` files that mirror the English paths (`index.md`, `guide/*.md`) and start each
with front matter `translates: <hash>`, the value `python scripts/build_docs.py --hash docs/site/<english page>` prints
(a build lists stale and missing pages as warnings, never as a failure). A page without a
translation shows the English page, so the nav never breaks; generated rule, schema and demo pages stay English. Nav
labels and the dark/light toggle texts of a language go into its `LANGUAGES` row.
