# Optional native kernels

A Rust crate (`copperlint-native`, PyO3 + maturin) with exact integer kernels. It is **not** part of the
default install: copperlint is pure Python, and every kernel keeps its Python version as the reference.

Used today by the code itself: the PROX assignment (`copperlint.rules.builtin._prox.hungarian`) calls
`copperlint_native.hungarian` when the module imports and the input fits (integer costs below 2**100, at
most 1024 rows). Otherwise, or when the native side declines, it runs `hungarian_py`. Results, ties included,
are identical either way. The other kernels (box broad phase, polygon area / penetration / gap) are spike
code behind `native/shim/copperlint_accel.py` and are not called by the package.

## Build (opt-in, dev only)

Needs a Rust toolchain (`cargo`) and maturin; maturin is a build tool and is not a dependency of copperlint.

    uvx maturin build --release -m native/copperlint-native/Cargo.toml -o dist-native
    uv pip install --python .venv/Scripts/python.exe --no-deps dist-native/copperlint_native-*.whl

(`.venv/bin/python` on Linux.) Name the venv's interpreter with `--python`: plain `uv pip install` targets
another Python. A later `uv sync` removes the module again (run with `uv run --no-sync` to keep it).

Check: `uv run --no-sync python -c "from copperlint.rules.builtin import _prox; print(_prox.NATIVE_AVAILABLE)"`.

## Force pure Python

`COPPERLINT_NO_NATIVE=1` makes the module ignored even when built.

## Tests

- `uv run pytest tests/unit/rules/prox_decap -q`: the trace-equality tests against the reference run with
  whichever side is active; the test that calls the native function directly skips when it is not built.
- `uv run pytest native/tests -q`: kernel parity (skips when the module is absent).
- Gates must pass both with the module built and without it (and with `COPPERLINT_NO_NATIVE=1`).
