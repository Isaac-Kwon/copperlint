"""``copperlint install-skills``: copy the repo's agent skills into a Claude Code skills folder.

Each folder of ``skills/`` that holds a ``SKILL.md`` is copied as one skill. An existing skill folder is
left alone unless ``--force``, which overwrites its files but deletes nothing. Writes only under the
destination. Nothing is sent anywhere.

Exit codes: 0 done (also when some skills were skipped), 2 usage, missing skills or unwritable destination.
"""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_ERROR = 2
SKIP_NAMES = {"__pycache__"}


def skills_source() -> Path:
    """The ``skills`` folder: the installed package's copy, else the repository's."""
    here = Path(__file__).resolve()
    for cand in (here.parents[1] / "skills_files", here.parents[3] / "skills"):
        if cand.is_dir():
            return cand
    raise FileNotFoundError("the copperlint skills folder was not found")


def default_dest(env: dict[str, str] | None = None) -> Path:
    e = os.environ if env is None else env
    base = e.get("CLAUDE_CONFIG_DIR")
    if base:
        return Path(base) / "skills"
    return Path(e.get("USERPROFILE") or e.get("HOME") or str(Path.home())) / ".claude" / "skills"


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "install-skills", help="copy the copperlint agent skills into Claude Code's skills folder"
    )
    p.add_argument("--dest", type=Path, default=None, help="skills folder (default: ~/.claude/skills)")
    p.add_argument("--print-dir", action="store_true", help="print the skills folder and exit")
    p.add_argument("--force", action="store_true", help="overwrite the files of skills that already exist")
    p.add_argument("--only", action="append", default=[], metavar="NAME", help="install only this skill")


def _copy(src: Path, dst: Path) -> None:
    for item in sorted(src.rglob("*")):
        rel = item.relative_to(src)
        if any(part in SKIP_NAMES for part in rel.parts):
            continue
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)


def run(ns: argparse.Namespace) -> int:
    dest: Path = ns.dest or default_dest()
    if ns.print_dir:
        print(dest)
        return EXIT_OK
    try:
        source = skills_source()
    except FileNotFoundError as exc:
        print(f"copperlint: {exc}")
        return EXIT_ERROR
    skills = sorted(d for d in source.iterdir() if (d / "SKILL.md").is_file())
    if ns.only:
        missing = sorted(set(ns.only) - {d.name for d in skills})
        if missing:
            print(f"copperlint: no such skill: {', '.join(missing)}")
            return EXIT_ERROR
        skills = [d for d in skills if d.name in ns.only]
    if not skills:
        print("copperlint: no skills found")
        return EXIT_ERROR
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"copperlint: cannot create {dest}: {exc}")
        return EXIT_ERROR
    skipped = 0
    for d in skills:
        target = dest / d.name
        existed = target.exists()
        if existed and not ns.force:
            print(f"skipped   {d.name}: {target} exists (use --force to overwrite its files)")
            skipped += 1
            continue
        try:
            _copy(d, target)
        except OSError as exc:
            print(f"copperlint: cannot write {target}: {exc}")
            return EXIT_ERROR
        print(f"{'updated  ' if existed else 'installed'} {d.name} -> {target}")
    print()
    print("Next: connect Claude Code to copperlint once with")
    print("  claude mcp add copperlint -- copperlint mcp-stdio")
    print("(`copperlint mcp-config` prints the same for other clients.) The server also offers the prompts")
    print('plan_board and place_board. Then ask: "plan this board" with the board open.')
    if skipped:
        print(f"{skipped} skill(s) skipped because they exist.")
    return EXIT_OK
