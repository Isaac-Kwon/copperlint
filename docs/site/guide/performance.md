# Performance and the native module

copperlint is pure Python and needs nothing else. An optional Rust module, `copperlint-native`, runs the hot
loops faster. Every kernel keeps its Python code as the reference: with the module, without it, or with
`COPPERLINT_NO_NATIVE=1` the lint report is byte-identical and the placer makes the same moves.

## What runs in Rust

| Kernel | Used by | What it replaces |
| --- | --- | --- |
| S-expression parser | every command that reads a `.kicad_pcb` | the regular-expression tokenizer |
| Site box filter | the placer's legalise search | one numpy box test per candidate pose, now one call per ring of poses |
| Ring queries | copper-graph rules (return path, via in pad, guard and web rules) | point-in-polygon and edges-in-box on zone outlines, with an interval tree for big outlines |
| Polygon overlap, penetration, gap and box broad phase | HARD-OVERLAP and the geometry helpers | the exact integer geometry in Python |
| Assignment (Hungarian) | PROX-DECAP | the Python assignment |
| Fixed-point rotation of points and pad boxes | pad and courtyard placement everywhere | numpy and Python integer code per point |

All of them use integer arithmetic with the same rounding rule as the Python code. Input a kernel does not
cover (a coordinate beyond about 1 m, a non-convex courtyard piece, a number that does not fit 128 bits) is
declined and the Python code answers, so the result never depends on which side ran.

## Speed

Typical gains, one Windows machine, CPython 3.12 (best of several runs; they vary with the board):

| Workload | Python | With the native module |
| --- | --- | --- |
| Parsing the board files of the test corpus | 1.5 s | 0.4 s (4x) |
| Full lint, 16 boards of 40 to 800 parts | 6.6 s | 4.2 s (1.6x) |
| Placer, 300 parts, 3000 candidates | 20.4 s | 7.4 s (2.8x; the assignment kernel alone gave 1.9x) |

Large rule areas and long routed nets gain more, small boards less: most of the time of a small lint is
starting Python. `bench/solver/native_speedup.py` repeats these numbers on your machine.

## Getting the module

The release attaches one wheel per platform (Windows x64, macOS Intel and Apple silicon, Linux x86_64), each
for Python 3.11 and later. Install the one for your platform next to copperlint:

```bash
pip install --no-deps copperlint_native-<version>-cp311-abi3-<platform>.whl
python -c "from copperlint import _native; print(_native.NATIVE is not None)"
```

To build it yourself you need Rust and maturin: `maturin develop --release -m native/copperlint-native/Cargo.toml`
inside the project's virtual environment. A module built from another version of the kernels is ignored.
`COPPERLINT_NO_NATIVE=1` turns it off.
