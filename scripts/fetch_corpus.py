#!/usr/bin/env python3
"""Download the public board corpus listed in fixtures/manifest.toml.

Every file is fetched from its pinned raw URL, checked against its sha256 and
stored under fixtures/fetched/<name>/orig/. The .kicad_pcb is then copied one
level up and upgraded to the installed KiCad file format with
`kicad-cli pcb upgrade` (when kicad-cli is found). The board's .kicad_pro, .kicad_dru and every
sub-sheet schematic referenced from the root schematic (and the symbol cache library of a KiCad 4/5
schematic) are fetched too (same repo and commit, not
hash-pinned, untrusted). Safe to run repeatedly.

usage: fetch_corpus.py [--only NAME ...] [--kicad-cli PATH] [--no-upgrade] [--manifest FILE] [--dest DIR]
"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "fixtures" / "manifest.toml"
DEST = ROOT / "fixtures" / "fetched"
DEFAULT_CLI = r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "copperlint-corpus-fetch"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    tmp.replace(dest)


def find_cli(arg: str | None) -> str | None:
    for cand in (arg, os.environ.get("KICAD_CLI"), shutil.which("kicad-cli"), DEFAULT_CLI):
        if cand and Path(cand).exists():
            return cand
    return None


SHEET_FILE_RE = re.compile(r'\(property\s+"Sheet ?file"\s+"([^"]+)"')


def raw_base(board: dict) -> str:
    """Raw-content URL prefix of the board's repo at its pinned commit."""
    owner_repo = board["repo"].rstrip("/").removeprefix("https://github.com/")
    return f"https://raw.githubusercontent.com/{owner_repo}/{board['commit']}/"


def fetch_extras(board: dict, board_dir: Path) -> list[str]:
    """Also fetch the project file, custom rules and every sub-sheet of the root schematic.

    Same repo and commit as the board. The files are untrusted data (parsed, never run) and are not
    hash-pinned; names that would leave the board's directory are refused. Missing files are normal.
    """
    base = raw_base(board)
    repo_dir = str(Path(board["pcb"]).parent).replace("\\", "/")
    repo_dir = "" if repo_dir == "." else repo_dir + "/"
    notes: list[str] = []

    def get(rel: str) -> Path | None:
        rel = rel.replace("\\", "/")
        if rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
            notes.append(f"refused {rel}")
            return None
        target = board_dir / Path(rel).name
        if target.exists():
            return target
        try:
            download(base + repo_dir + rel, target)
        except Exception:
            return None
        notes.append(f"fetched {rel}")
        return target

    stem = Path(board["pcb"]).stem
    for ext in (".kicad_pro", ".kicad_dru"):
        get(stem + ext)
    queue = [Path(board["sch"]).name] if board.get("sch") else []
    seen: set[str] = set()
    while queue and len(seen) < 100:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        path = get(name)
        if path is None:
            continue
        if name.endswith(".sch"):
            # KiCad 4/5 schematic: its symbol cache library carries the pin names the board file lacks
            get(name[: -len(".sch")] + "-cache.lib")
        for ref in SHEET_FILE_RE.findall(path.read_text(encoding="utf-8", errors="replace")):
            queue.append(ref)
    return notes


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="+", metavar="NAME", help="fetch only these boards")
    ap.add_argument(
        "--kicad-cli", help="path to kicad-cli (default: PATH, then the standard KiCad 10 install)"
    )
    ap.add_argument("--no-upgrade", action="store_true", help="skip 'pcb upgrade'")
    ap.add_argument(
        "--manifest", type=Path, default=MANIFEST, help="manifest file (default: fixtures/manifest.toml)"
    )
    ap.add_argument("--dest", type=Path, default=DEST, help="download folder (default: fixtures/fetched)")
    args = ap.parse_args()
    dest_root: Path = args.dest

    boards = tomllib.loads(args.manifest.read_text(encoding="utf-8"))["board"]
    if args.only:
        known = {b["name"] for b in boards}
        missing = [n for n in args.only if n not in known]
        if missing:
            print("unknown board(s): " + ", ".join(missing), file=sys.stderr)
            return 2
        boards = [b for b in boards if b["name"] in args.only]

    cli = None if args.no_upgrade else find_cli(args.kicad_cli)
    if not args.no_upgrade and cli is None:
        print("kicad-cli not found: files are verified but not upgraded", file=sys.stderr)

    failures = 0
    for b in boards:
        name = b["name"]
        orig_dir = dest_root / name / "orig"
        orig_dir.mkdir(parents=True, exist_ok=True)
        ok = True
        for f in b["files"]:
            fname = Path(f["path"]).name
            target = orig_dir / fname
            if target.exists() and sha256(target) == f["sha256"]:
                state = "cached"
            else:
                try:
                    download(f["url"], target)
                except Exception as e:  # network or HTTP failure
                    print(f"FAIL  {name}/{fname}: download: {e}")
                    ok = False
                    continue
                got = sha256(target)
                if got != f["sha256"]:
                    print(f"FAIL  {name}/{fname}: sha256 mismatch (got {got})")
                    target.unlink()
                    ok = False
                    continue
                state = "downloaded"
            print(f"ok    {name}/{fname}: {state}, sha256 verified")
            out = dest_root / name / fname
            if not out.exists() or out.stat().st_mtime < target.stat().st_mtime:
                shutil.copy2(target, out)
                if f["role"] == "pcb" and cli:
                    r = subprocess.run([cli, "pcb", "upgrade", str(out)], capture_output=True, text=True)
                    if r.returncode != 0:
                        print(
                            f"WARN  {name}/{fname}: pcb upgrade failed: "
                            f"{r.stderr.strip() or r.stdout.strip()}"
                        )
                        out.unlink()
                        ok = False
        if ok:
            for note in fetch_extras(b, dest_root / name):
                print(f"extra {name}: {note}")
        failures += 0 if ok else 1
    print(f"{len(boards) - failures}/{len(boards)} boards ready in {dest_root}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
