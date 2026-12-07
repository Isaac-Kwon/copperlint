"""Fab profiles validate against the schema and every value is sourced and dated."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[2]
PROFILES = sorted((ROOT / "fab_profiles").glob("*.yaml"))
SCHEMA = json.loads((ROOT / "schemas" / "fab.schema.json").read_text(encoding="utf-8"))


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _checker() -> Any:
    spec = importlib.util.spec_from_file_location(
        "check_fab_profiles", ROOT / "scripts" / "check_fab_profiles.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_profiles_exist() -> None:
    assert len(PROFILES) >= 3


@pytest.mark.parametrize("path", PROFILES, ids=lambda p: p.name)
def test_profile_validates(path: Path) -> None:
    validator = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
    errors = [e.message for e in validator.iter_errors(_load(path))]
    assert not errors


@pytest.mark.parametrize("path", PROFILES, ids=lambda p: p.name)
def test_every_value_has_source_url_and_date(path: Path) -> None:
    data = _load(path)
    profile_source = data["source"]
    assert profile_source.get("url") and profile_source.get("retrieved")
    for name, value in data["values"].items():
        source = value.get("source")
        assert source, name
        assert source.get("url"), name
        assert source.get("retrieved"), name
        assert source.get("quote"), f"{name}: quote missing"


def test_checker_reports_changed_and_missing(tmp_path: Path) -> None:
    checker = _checker()
    profile = {
        "values": {
            "a": {"source": {"url": "https://x.test/p", "quote": ["alpha 1", "beta 2"], "note": "comment"}},
        }
    }
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")
    problems, _ = checker.check(tmp_path, fetch=lambda url: "alpha 1 and beta 3")
    assert len(problems) == 1 and "beta 2" in problems[0]
    problems, _ = checker.check(tmp_path, fetch=lambda url: "alpha 1 beta 2")
    assert problems == []

    def boom(url: str) -> str:
        raise OSError("down")

    problems, _ = checker.check(tmp_path, fetch=boom)
    assert problems and "cannot fetch" in problems[0]
