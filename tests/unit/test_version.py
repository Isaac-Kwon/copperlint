"""The version is written in three files; an app that differs from its bundled program cannot update."""

import tomllib
from pathlib import Path

import copperlint

ROOT = Path(__file__).resolve().parents[2]


def test_package_project_and_desktop_app_have_one_version() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    app = tomllib.loads((ROOT / "desktop" / "Cargo.toml").read_text("utf-8"))["package"]
    assert copperlint.__version__ == project["version"] == app["version"]
