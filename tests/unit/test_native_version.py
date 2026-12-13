"""The optional native wheel is released with the package, so it carries the package's version."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CRATE = ROOT / "native" / "copperlint-native"


def read(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_the_native_crate_has_the_package_version() -> None:
    version = read(ROOT / "pyproject.toml")["project"]["version"]
    assert read(CRATE / "pyproject.toml")["project"]["version"] == version
    assert read(CRATE / "Cargo.toml")["package"]["version"] == version
    locked = read(CRATE / "Cargo.lock")["package"]
    assert [p["version"] for p in locked if p["name"] == "copperlint-native"] == [version]
