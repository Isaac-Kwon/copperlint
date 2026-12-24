"""The repository is public: tracked files must hold no private material.

Checks what git tracks (not the working tree): no path inside a folder named
``private``, no ``.env`` files, no internal planning IDs and no absolute paths
into this machine's home folder in tracked text.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SELF = Path(__file__).resolve()

# Keep this family list in step with new planning id families, here and in the other guard
# (scripts/check_site.py and tests/unit/test_repo_hygiene.py).
# Built from parts so this file does not match itself.
_PLANNING_ID = re.compile(
    r"(?<![A-Za-z-])(?:[DJQT]-\d{3}|M\d-A"
    + r"C\d+|"
    + r"(?:VA|VDU|DOC|TQ|LNR|LR|RP|RK|I9|R2|IT|FW|PR|WS|RT|ZC|AS|LG|FU|HL|WP|PF|PE|HP|FG|ZQ)-\d{1,3}[a-z]?)\b"
)

# The same families in a file name: lowercase or uppercase, separated by - or _ from the rest of the name.
_PLANNING_PATH_ID = re.compile(
    r"(?<![A-Za-z0-9])(?:VA|VDU|DOC|TQ|LNR|LR|RP|RK|I9|R2|IT|FW|PR|WS|RT|ZC|AS|LG|FU|HL|WP|PF|PE|HP|FG|ZQ)[-_]\d{1,3}[a-z]?(?![A-Za-z0-9])",
    re.IGNORECASE,
)


def _home_pattern() -> re.Pattern[str]:
    """This machine's home folder in either slash style (read at run time, never written here)."""
    parts = [re.escape(p) for p in Path.home().parts if p not in ("/", "\\")]
    parts[0] = re.sub(r"[\\/]+$", "", parts[0])  # escaped drive "C:\\" -> "C:"
    return re.compile(r"[/\\]+".join(parts), re.IGNORECASE)


def _tracked() -> list[str]:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        capture_output=True,
        check=True,
    ).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def test_no_private_or_secret_paths_tracked() -> None:
    bad = []
    for path in _tracked():
        parts = path.split("/")
        name = parts[-1]
        if "private" in parts[:-1] or ".private." in name:
            bad.append(path)
        elif name == ".env" or name.startswith(".env."):
            bad.append(path)
    assert bad == [], f"private or secret files are tracked: {bad}"


def test_no_planning_ids_or_home_paths_in_tracked_text() -> None:
    home = _home_pattern()
    bad = []
    for path in _tracked():
        file = ROOT / path
        if file.resolve() == SELF or not file.is_file():
            continue
        try:
            text = file.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if _PLANNING_ID.search(line) or home.search(line):
                bad.append(f"{path}:{lineno}: {line.strip()[:120]}")
    assert bad == [], "internal IDs or home paths in tracked files:\n" + "\n".join(bad)


def test_no_planning_ids_in_tracked_file_names() -> None:
    bad = [p for p in _tracked() if _PLANNING_PATH_ID.search(p)]
    assert bad == [], f"planning ids in tracked file names: {bad}"


def test_ci_steps_never_hide_a_failure() -> None:
    """A failing CI step must fail the run: no step may swallow its own failure."""
    hiding = re.compile(r"continue-on-error\s*:\s*true|\|\|\s*true\b")
    bad = []
    for file in sorted((ROOT / ".github" / "workflows").glob("*.y*ml")):
        for lineno, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
            if hiding.search(line):
                bad.append(f"{file.name}:{lineno}: {line.strip()}")
    assert bad == [], "CI steps that hide failures:\n" + "\n".join(bad)
