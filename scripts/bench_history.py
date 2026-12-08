"""Append placer bench runs to the history file, or show it.

    py -m uv run python scripts/bench_history.py append bench/results/local/replace_human.jsonl --note "why"
    py -m uv run python scripts/bench_history.py show --board hasp-switchplate

The file is JSON lines under ``bench/results/local/`` (git-ignored). See ``copperlint.tools.bench_history``.
"""

from __future__ import annotations

import sys

from copperlint.tools.bench_history import main

if __name__ == "__main__":
    sys.exit(main())
