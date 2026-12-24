"""Leak check for a built documentation site.

Fails when a text file in the site folder mentions a private path, an internal planning ID or an absolute
path into a home folder. Used by the Pages workflow before upload and by a unit test.

Usage: python scripts/check_site.py SITE_DIR
Exit codes: 0 clean, 1 findings, 2 usage error.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

TEXT_SUFFIXES = frozenset(
    {".html", ".htm", ".md", ".json", ".js", ".mjs", ".css", ".txt", ".xml", ".svg", ".yml", ".yaml", ".map"}
)

# Keep this family list in step with new planning id families, here and in the other guard
# (scripts/check_site.py and tests/unit/test_repo_hygiene.py).
# Built from parts so this file does not match itself in the repository hygiene test.
PLANNING_ID = re.compile(
    r"(?<![A-Za-z-])(?:[DJQT]-\d{3}|M\d-A"
    + r"C\d+|"
    + r"(?:VA|VDU|DOC|TQ|LNR|LR|RP|RK|I9|R2|IT|FW|PR|WS|RT|ZC|AS|LG|FU|HL|WP|PF|PE|HP|FG|ZQ)-\d{1,3}[a-z]?)\b"
)

# The same families in a file name: lowercase or uppercase, separated by - or _ from the rest of the name.
PLANNING_PATH_ID = re.compile(
    r"(?<![A-Za-z0-9])(?:VA|VDU|DOC|TQ|LNR|LR|RP|RK|I9|R2|IT|FW|PR|WS|RT|ZC|AS|LG|FU|HL|WP|PF|PE|HP|FG|ZQ)[-_]\d{1,3}[a-z]?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
PRIVATE_PATH = re.compile(r"docs[\\/]+priv" + r"ate|[\\/]priv" + r"ate[\\/]", re.IGNORECASE)
HOME_PATH = re.compile(r"(?i)\b[a-z]:[\\/]+users[\\/]+|(?<![\w.])/(?:home|Users)/[^/\s\"'<>]+/")


def _runtime_home() -> re.Pattern[str] | None:
    parts = [re.escape(p) for p in Path.home().parts if p not in ("/", "\\")]
    if not parts:
        return None
    parts[0] = re.sub(r"[\\/]+$", "", parts[0])
    return re.compile(r"[\\/]+".join(parts), re.IGNORECASE)


def scan_text(text: str, home: re.Pattern[str] | None = None) -> list[str]:
    """Names of the checks a text fails (one entry per kind, in a fixed order)."""
    found: list[str] = []
    if PRIVATE_PATH.search(text):
        found.append("private path")
    if PLANNING_ID.search(text):
        found.append("planning id")
    if HOME_PATH.search(text) or (home is not None and home.search(text)):
        found.append("home folder path")
    return found


def scan_site(root: Path) -> list[str]:
    """``relative/path: kind (line n)`` for every leak in the text files below ``root``."""
    home = _runtime_home()
    problems: list[str] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix()
        if PRIVATE_PATH.search("/" + rel):
            problems.append(f"{rel}: private path in the file name")
        if PLANNING_PATH_ID.search(rel):
            problems.append(f"{rel}: planning id in the file name")
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if not scan_text(text, home):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for kind in scan_text(line, home):
                problems.append(f"{rel}: {kind} (line {lineno})")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or not Path(args[0]).is_dir():
        print("usage: check_site.py SITE_DIR", file=sys.stderr)
        return 2
    problems = scan_site(Path(args[0]))
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        print(f"check_site: {len(problems)} leak(s) found", file=sys.stderr)
        return 1
    print("check_site: clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
