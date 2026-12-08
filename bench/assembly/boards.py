"""Board sets by size. Sources: committed fixtures, fetched public corpora listed in manifests (read-only)."""

from __future__ import annotations

import subprocess
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[2]
BUCKETS: Final = {"small": (0, 99), "medium": (100, 299), "large": (300, 700)}


def main_checkout() -> Path:
    """The main checkout (holds the git-ignored corpus); this folder when not a worktree."""
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
            cwd=ROOT,
        ).stdout.strip()
        return Path(common).parent
    except (OSError, subprocess.CalledProcessError):
        return ROOT


def bucket_of(parts: int) -> str | None:
    for name, (lo, hi) in BUCKETS.items():
        if lo <= parts <= hi:
            return name
    return None


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    path: Path
    origin: str
    """``fixture`` (committed, public) or ``corpus`` (local only; results stay in the ignored folder)."""


def _manifest_cases(manifest: Path, fetched: Path, origin: str, holdout: bool) -> Iterator[Case]:
    if not manifest.is_file():
        return
    for b in tomllib.loads(manifest.read_text(encoding="utf-8")).get("board", []):
        if b.get("holdout") and not holdout:
            continue
        pcb = fetched / str(b["name"]) / Path(str(b["pcb"])).name
        if pcb.is_file():
            yield Case(str(b["name"]), pcb, origin)


def discover(*, holdout: bool = False) -> list[Case]:
    """Every board found, sorted by name: committed fixtures, then fetched corpora of the main checkout."""
    found: dict[str, Case] = {}
    for pcb in sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb")):
        found[pcb.parent.name] = Case(pcb.parent.name, pcb, "fixture")
    main = main_checkout()
    for manifest, fetched in (
        (main / "fixtures" / "manifest.toml", main / "fixtures" / "fetched"),
        (main / "private" / "corpus" / "manifest.toml", main / "private" / "corpus" / "fetched"),
    ):
        for c in _manifest_cases(manifest, fetched, "corpus", holdout):
            found.setdefault(c.name, c)
    return sorted(found.values(), key=lambda c: c.name)
