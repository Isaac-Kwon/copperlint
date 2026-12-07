"""Command-line entry point."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from copperlint import __version__


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(f"copperlint {__version__}")
        return 0
    parser = argparse.ArgumentParser(prog="copperlint")
    sub = parser.add_subparsers(dest="command", required=True)
    v = sub.add_parser("view", help="open a lint report in the local viewer")
    v.add_argument("report", type=Path)
    v.add_argument("--no-browser", action="store_true", help="only print the URL")
    from copperlint.render.cli import add_parser as add_render_parser

    add_render_parser(sub)
    ns = parser.parse_args(args)
    if ns.command == "view":
        from copperlint.dashboard.viewer import view

        return view(ns.report, open_browser=not ns.no_browser)
    if ns.command == "render":
        from copperlint.render.cli import run as run_render

        return run_render(ns)
    return 0


if __name__ == "__main__":
    sys.exit(main())
