"""The wheel carries the data folders, and a copy unpacked away from the repository reads them."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOLDERS = ("fab_profiles", "schemas")

# what a user of an installed copy does: a fab profile by name, an intent file, both intent schemas
USE = """
import copperlint
from copperlint.intent.lint import load_schema, policy_schema_errors
from copperlint.pipeline import load_fab, load_intent

print(copperlint.__file__)
load_fab("jlcpcb_2l_standard")
load_intent({"schema": "copperlint/intent@0", "project": {"name": "t"}})
load_schema()
policy_schema_errors({})
"""


def test_built_wheel_has_the_data_folders(tmp_path: Path) -> None:
    uv = os.environ.get("UV") or shutil.which("uv")  # "uv run" sets UV
    if uv is None:
        pytest.skip("uv was not found")
    subprocess.run(
        [uv, "build", "--wheel", "--quiet", "--out-dir", str(tmp_path / "dist")], cwd=ROOT, check=True
    )
    (wheel,) = (tmp_path / "dist").glob("*.whl")
    site = tmp_path / "site"
    with zipfile.ZipFile(wheel) as z:
        names = set(z.namelist())
        z.extractall(site)
    wanted = {
        f"copperlint/{folder}_files/{f.relative_to(ROOT / folder).as_posix()}"
        for folder in FOLDERS
        for f in (ROOT / folder).rglob("*")
        if f.is_file() and "__pycache__" not in f.parts
    }
    assert wanted
    assert sorted(wanted - names) == []
    out = subprocess.run(
        [sys.executable, "-c", USE],
        cwd=tmp_path,
        env=dict(os.environ, PYTHONPATH=str(site)),
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    assert Path(out.stdout.splitlines()[0]).is_relative_to(site)
