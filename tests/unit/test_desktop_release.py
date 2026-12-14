"""What the Windows release must keep: licence texts for the notices, and a signature bound to its version."""

from __future__ import annotations

import base64
import importlib.util
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def _script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_desktop = _script("build_desktop")

# written into the licences folder from the installed numpy package, not kept in the repository
GENERATED = {"numpy-licenses-LICENSE.txt"}


def test_every_native_component_has_its_licence_text() -> None:
    notices = build_desktop.NOTICES.read_text(encoding="utf-8")
    section = notices.split("## Native libraries", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("|")][2:]
    named: set[str] = set()
    for row in rows:
        files = re.findall(r"`([^`]+)`", row.split("|")[-2])
        assert files, row
        named.update(files)
    kept = {file.name for file in build_desktop.LICENCE_TEXTS.iterdir()}
    assert named - GENERATED == kept
    assert all((build_desktop.LICENCE_TEXTS / name).stat().st_size > 0 for name in kept)


def test_the_app_requires_a_signed_version() -> None:
    conf = json.loads((ROOT / "desktop" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert conf["plugins"]["updater"]["requireSignedVersion"] is True


def test_signed_version_is_read_from_the_trusted_comment() -> None:
    def signature(comment: str) -> str:
        text = f"untrusted comment: x\nAAAA\ntrusted comment: {comment}\nBBBB\n"
        return base64.b64encode(text.encode()).decode()

    assert build_desktop.signed_version(signature("timestamp:1\tfile:a.exe\tversion:1.2.3")) == "1.2.3"
    assert build_desktop.signed_version(signature("timestamp:1\tfile:a.exe")) is None


def test_the_portable_copy_holds_the_app_next_to_its_program_and_replaces_an_old_one(tmp_path: Path) -> None:
    release = tmp_path / "release"
    (release / "copperlint" / "_internal").mkdir(parents=True)
    (release / "app.exe").write_bytes(b"new app")
    (release / "copperlint" / "copperlint.exe").write_bytes(b"new program")
    dest = tmp_path / "out" / "portable"
    (dest / "copperlint").mkdir(parents=True)
    (dest / "app.exe").write_bytes(b"old app")
    (dest / "stale.txt").write_text("left from an older build")
    assert build_desktop.portable(release, dest, "app.exe")
    assert (dest / "app.exe").read_bytes() == b"new app"
    assert (dest / "copperlint" / "copperlint.exe").read_bytes() == b"new program"
    assert not (dest / "stale.txt").exists()
    assert sorted(p.name for p in dest.parent.iterdir()) == ["portable"]
