#!/usr/bin/env python3
"""Write the synthetic multi-channel board of the layout pattern tests, for inspection by hand.

usage: make_pattern_board.py --out PATH [--flat] [--placement ideal|reference|scrambled] [--seed N]

PATH must be outside the repository: the board is built by code and never committed.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from pattern_board_builder import write_board  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--flat", action="store_true", help="flat symbol paths and permuted references")
    parser.add_argument("--placement", choices=("ideal", "reference", "scrambled"), default="ideal")
    parser.add_argument("--seed", type=int, default=0, help="seed of the scrambled placement")
    args = parser.parse_args(argv)

    out: Path = args.out.resolve()
    if out.is_relative_to(ROOT):
        parser.error("--out must be outside the repository")
    write_board(out, sheets=not args.flat, placement=args.placement, seed=args.seed)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
