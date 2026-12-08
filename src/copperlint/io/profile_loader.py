"""Reads the packaged interface profile files (``intent/data/interface_profiles``)."""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources
from typing import Any

import yaml

from copperlint.intent.profiles import ProfileError, parse_ref

_PACKAGE = "copperlint.intent"
_DIR = "data/interface_profiles"


def list_profiles() -> list[str]:
    """``builtin:<name>@<version>`` of every packaged profile, sorted."""
    out: list[str] = []
    for item in resources.files(_PACKAGE).joinpath(_DIR).iterdir():
        if item.name.endswith(".yaml"):
            data: Mapping[str, Any] = yaml.safe_load(item.read_text("utf-8"))
            out.append(f"builtin:{data['name']}@{data['version']}")
    return sorted(out)


def load_profile(ref: str) -> Mapping[str, Any]:
    name, version = parse_ref(ref)
    path = resources.files(_PACKAGE).joinpath(f"{_DIR}/{name}.yaml")
    if not path.is_file():
        raise ProfileError(f"no packaged profile {ref}; known: {', '.join(list_profiles())}")
    data: Mapping[str, Any] = yaml.safe_load(path.read_text("utf-8"))
    if int(data.get("version", 0)) != version:
        raise ProfileError(f"profile {name} is at version {data.get('version')}, not {version}")
    return data
