# Optional native kernels

A Rust crate (`copperlint-native`, PyO3 + maturin, `abi3-py311`) with exact integer kernels. It is **not** part of
the default install: copperlint is pure Python, and every kernel keeps its Python version as the reference and the
fallback. `copperlint._native` loads the module once; each caller asks it at call time and runs its Python code
when the module is absent, switched off, of another `KERNEL_VERSION`, or declines the input (returns `None`, or
raises `OverflowError` for a number beyond 128 bits). Results are the same either way, ties and rounding included.

| Kernel (Rust) | Called from | Python reference |
| --- | --- | --- |
| `sexpr_parse` | `io/kicad_file/sexpr.parse` | `parse_py` |
| `site_scan` | `solver/place/legalise._native_ring_mask` (via `search_site(ring_mask=...)`) | `_on_board` + `Occupancy.free` |
| `Ring.contains`, `Ring.edges_in_box` | `copper/kernels.Ring` | the numpy / `_contains_edges` code in the same class |
| `overlap_area`, `penetration`, `gap`, `aabb_pairs`, `overlap_pen`, `rows_overlapping` | `core/geometry`, `rules/builtin/_courtyard` | `*_py` in `core/geometry`, numpy mask |
| `route_grid` | `solver/route/maze.route_grid` | `negotiate.route_grid_py` with `maze.search` |
| `hungarian` | `rules/builtin/_prox.hungarian` | `hungarian_py` |
| `to_board`, `rotate`, `pad_box` | `core/geometry.to_board`, `rotate`, `pad_box_on_board` | the numpy / Python integer code in the same functions |

Any change to what a kernel means bumps `KERNEL_VERSION` in `src/lib.rs` and in `src/copperlint/_native.py`.

`route_grid` (version 5) takes the search window margin (cells) and the number of rip-up rounds in `params[15]`: low 32 bits and bits 32 and up. A trace connection searches its bounding box plus the margin, doubling it on failure up to the board; after the legal pass of a mode 0 run, rip-up rounds put open nets first, raise `hist` along their nearest path and repeat the legal pass, keeping the result with the fewest open connections. `route@0` records `kernel_version` (the same with or without the module) and the envelope's `native`.

## Build (opt-in)

Needs a Rust toolchain (`cargo`) and maturin; maturin is a build tool and is not a dependency of copperlint.

    # from the repository root, with the project's virtual environment selected
    # (PowerShell: $env:VIRTUAL_ENV = "<repo>\.venv"; uv.exe must be on PATH)
    export VIRTUAL_ENV=<repo>/.venv
    uv tool run maturin develop --uv --release -m native/copperlint-native/Cargo.toml

A later plain `uv sync` removes the module again; run with `uv run --no-sync` to keep it. To make a wheel
instead: `uv tool run maturin build --release -m native/copperlint-native/Cargo.toml -o dist-native`.

Check: `uv run --no-sync python -c "from copperlint import _native; print(_native.NATIVE is not None)"`.

## Force pure Python

`COPPERLINT_NO_NATIVE=1` makes the module ignored even when built.

## Tests

- `uv run --no-sync pytest tests/native -q`: every kernel against its Python code (hypothesis; set
  `HYPOTHESIS_PROFILE=thorough` for more examples), a placer run and the lint report body of every committed
  board with and without the module. Skips when the module is absent or `COPPERLINT_NO_NATIVE=1`; fails on a
  build of another `KERNEL_VERSION`.
- `cargo test --manifest-path native/copperlint-native/Cargo.toml`: the crate's own tests.
- The normal gates must pass both with the module built and without it (and with `COPPERLINT_NO_NATIVE=1`).
- `uv run --no-sync python bench/solver/native_speedup.py [--corpus DIR]`: speed with and without the module.

## Wheels

`.github/workflows/native-wheels.yml` builds the abi3 wheels (Windows x64, macOS x86_64 and arm64, Linux x86_64
manylinux 2.17) and release.yml attaches them to the release of the same version tag. `scripts/build_pcm.py
--with-native` makes the KiCad package require them (off by default; see that script's docstring).
