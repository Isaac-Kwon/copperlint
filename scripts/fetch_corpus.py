#!/usr/bin/env python3
"""Download the public board corpus listed in fixtures/manifest.toml.

Every file is fetched from its pinned raw URL, checked against its sha256 and
stored under fixtures/fetched/<name>/orig/. The .kicad_pcb is then copied one
level up and upgraded to the installed KiCad file format with
`kicad-cli pcb upgrade` (when kicad-cli is found). Safe to run repeatedly.

usage: fetch_corpus.py [--only NAME ...] [--kicad-cli PATH] [--no-upgrade]
"""

import argparse
import hashlib
import os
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="+", metavar="NAME", help="fetch only these boards")
    ap.add_argument(
        "--kicad-cli", help="path to kicad-cli (default: PATH, then the standard KiCad 10 install)"
    )
    ap.add_argument("--no-upgrade", action="store_true", help="skip 'pcb upgrade'")
    args = ap.parse_args()

    boards = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))["board"]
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
        orig_dir = DEST / name / "orig"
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
            out = DEST / name / fname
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
        failures += 0 if ok else 1
    print(f"{len(boards) - failures}/{len(boards)} boards ready in {DEST}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
