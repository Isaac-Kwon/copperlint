"""The KiCad Plugin and Content Manager package builder: metadata shape, zip contents, hashes, determinism."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[2]
KICAD_SCHEMAS = sorted(Path("C:/Program Files/KiCad").glob("*/share/kicad/schemas"))


def _script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pcm = _script("build_pcm")
EPOCH = 1_800_000_000


def build(**kw: Any) -> bytes:
    return pcm.write_zip(pcm.package_files("1.2.3", **kw), EPOCH)


def names(blob: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(blob)).namelist()


def test_version_comes_from_pyproject() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", pcm.project_version())


def test_zip_layout_follows_the_pcm_plugin_rules() -> None:
    got = names(build())
    assert "metadata.json" in got and "resources/icon.png" in got
    assert all(n == "metadata.json" or n.split("/")[0] in ("plugins", "resources") for n in got)
    for must in (
        "plugin.json",
        "start.py",
        "launcher.py",
        "requirements.txt",
        "copperlint-requirements.txt",
        "launcher.json",
        "progress.py",
        "icon-48.png",
    ):
        assert f"plugins/{must}" in got
    assert got == sorted(got)
    assert not any(n.startswith("plugins/plugins/") for n in got)


def test_metadata_has_the_required_keys_and_one_ipc_version() -> None:
    meta = json.loads(zipfile.ZipFile(io.BytesIO(build())).read("metadata.json"))
    for key in (
        "name",
        "description",
        "description_full",
        "identifier",
        "type",
        "author",
        "license",
        "resources",
        "versions",
    ):
        assert key in meta
    assert meta["type"] == "plugin" and meta["license"] == "MIT"
    assert re.fullmatch(r"^[a-zA-Z][-a-zA-Z0-9.]{0,98}[a-zA-Z0-9]$", meta["identifier"])
    plugin_json = json.loads((ROOT / "plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert meta["identifier"] == plugin_json["identifier"]  # one name for the package and the plugin
    assert len(meta["description"]) <= 150
    (v,) = meta["versions"]
    assert v["version"] == "1.2.3" and v["runtime"] == "ipc" and v["kicad_version"] == "10.0"
    assert not any(k.startswith("download_") for k in v)


@pytest.mark.skipif(not KICAD_SCHEMAS, reason="KiCad's PCM schema is not installed here")
def test_metadata_and_repository_validate_against_kicads_v1_schema() -> None:
    schema = json.loads((KICAD_SCHEMAS[-1] / "pcm.v1.schema.json").read_text(encoding="utf-8"))
    blob = build()
    meta = json.loads(zipfile.ZipFile(io.BytesIO(blob)).read("metadata.json"))
    jsonschema.validate(meta, schema)
    files = pcm.repository_files(blob, "https://example.test/site/pcm/", "https://example.test/z.zip")
    sub = {"$schema": schema["$schema"], "definitions": schema["definitions"]}
    jsonschema.validate(json.loads(files["repository.json"]), {**sub, "$ref": "#/definitions/Repository"})
    jsonschema.validate(json.loads(files["packages.json"]), {**sub, "$ref": "#/definitions/PackageArray"})


def test_the_packages_pin_the_wheel_by_url_and_kicad_python() -> None:
    z = zipfile.ZipFile(io.BytesIO(build()))
    reqs = z.read("plugins/copperlint-requirements.txt").decode().splitlines()
    assert reqs[0] == (
        "copperlint @ https://github.com/Isaac-Kwon/copperlint/releases/download/v1.2.3/copperlint-1.2.3-py3-none-any.whl"
    )
    assert any(r.startswith("kicad-python==") for r in reqs)
    pypi = (
        zipfile.ZipFile(io.BytesIO(build(source="pypi"))).read("plugins/copperlint-requirements.txt").decode()
    )
    assert pypi.splitlines()[0] == "copperlint==1.2.3"


def test_kicads_own_requirements_install_nothing() -> None:
    """KiCad shows no progress while it runs pip and the button stays dead until pip ends, so KiCad gets a
    file with comments only (pip accepts it) and the progress window installs the packages."""
    text = zipfile.ZipFile(io.BytesIO(build())).read("plugins/requirements.txt").decode()
    assert text.strip() and all(
        not line.strip() or line.lstrip().startswith("#") for line in text.splitlines()
    )
    assert "copperlint-requirements.txt" in text


def test_launcher_json_uses_the_interpreter_placeholder_and_names_the_packages() -> None:
    launcher = json.loads(zipfile.ZipFile(io.BytesIO(build())).read("plugins/launcher.json"))
    assert launcher["command"] == ["{python}", "-m", "copperlint"]
    assert launcher["requirements"] == "copperlint-requirements.txt"


def test_plugin_files_in_the_zip_equal_the_source_files() -> None:
    z = zipfile.ZipFile(io.BytesIO(build()))
    for f in (ROOT / "plugin").glob("*.py"):
        if f.name != "launcher.json":
            assert z.read(f"plugins/{f.name}") == f.read_bytes()
    assert z.read("plugins/plugin.json") == (ROOT / "plugin" / "plugin.json").read_bytes()


def test_package_icon_is_a_64_square_png() -> None:
    icon = zipfile.ZipFile(io.BytesIO(build())).read("resources/icon.png")
    assert icon[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(icon[16:20], "big") == 64 and int.from_bytes(icon[20:24], "big") == 64


def test_output_is_deterministic_and_changes_with_inputs() -> None:
    assert build() == build()
    assert build() != build(status="stable")
    other = pcm.write_zip(pcm.package_files("1.2.3"), EPOCH + 86400)
    assert other != build()


def test_repository_hashes_sizes_and_urls_match_the_zip() -> None:
    blob = build()
    base, dl = "https://example.test/copperlint/pcm/", "https://example.test/rel/copperlint-pcm-1.2.3.zip"
    files = pcm.repository_files(blob, base, dl)
    assert set(files) == {"repository.json", "packages.json", "resources.zip"}
    repo = json.loads(files["repository.json"])
    assert repo["schema_version"] == 1
    assert repo["packages"]["url"] == base + "packages.json"
    assert repo["packages"]["sha256"] == hashlib.sha256(files["packages.json"]).hexdigest()
    assert repo["resources"]["sha256"] == hashlib.sha256(files["resources.zip"]).hexdigest()
    assert repo["packages"]["update_timestamp"] == EPOCH
    (pkg,) = json.loads(files["packages.json"])["packages"]
    (v,) = pkg["versions"]
    assert v["download_url"] == dl
    assert v["download_sha256"] == hashlib.sha256(blob).hexdigest()
    assert v["download_size"] == len(blob)
    z = zipfile.ZipFile(io.BytesIO(blob))
    assert v["install_size"] == sum(i.file_size for i in z.infolist())
    assert zipfile.ZipFile(io.BytesIO(files["resources.zip"])).namelist() == [f"{pkg['identifier']}/icon.png"]
    assert pcm.repository_files(blob, base, dl) == files


def test_cli_build_then_index_agree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", str(EPOCH))
    a, b = tmp_path / "a", tmp_path / "b"
    assert pcm.main(["build", "--out", str(a), "--base-url", "https://example.test/x/"]) == 0
    version = pcm.project_version()
    zipf = a / pcm.zip_name(version)
    assert (
        pcm.main(["index", "--zip", str(zipf), "--out", str(b), "--base-url", "https://example.test/x/"]) == 0
    )
    for name in ("repository.json", "packages.json", "resources.zip"):
        assert (a / name).read_bytes() == (b / name).read_bytes()
    assert "https://example.test/x/pcm/packages.json" in (a / "repository.json").read_text(encoding="utf-8")


def test_a_wheel_with_the_wrong_name_is_refused(tmp_path: Path) -> None:
    wheel = tmp_path / "copperlint-9.9.9-py3-none-any.whl"
    wheel.write_bytes(b"x")
    assert pcm.main(["build", "--out", str(tmp_path / "o"), "--wheel", str(wheel)]) == 2


# ---- the optional native wheels ----------------------------------------------------------------------------


def _reqs(blob: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(blob)).read("plugins/copperlint-requirements.txt").decode().splitlines()


def test_native_wheels_are_off_by_default() -> None:
    assert not any("native" in r for r in _reqs(build()))
    assert build() == build(native=False)


def test_native_requirements_pick_one_wheel_per_platform() -> None:
    from packaging.requirements import Requirement

    reqs = [Requirement(r) for r in _reqs(build(native=True)) if "native" in r]
    assert len(reqs) == 4 and all(r.name == "copperlint-native" and r.url for r in reqs)
    envs = {
        "win_amd64": {"sys_platform": "win32", "platform_machine": "AMD64"},
        "macosx_10_12_x86_64": {"sys_platform": "darwin", "platform_machine": "x86_64"},
        "macosx_11_0_arm64": {"sys_platform": "darwin", "platform_machine": "arm64"},
        "manylinux_2_17_x86_64.manylinux2014_x86_64": {"sys_platform": "linux", "platform_machine": "x86_64"},
    }
    for tag, env in envs.items():
        chosen = [r for r in reqs if r.marker and r.marker.evaluate({**env, "python_version": "3.12"})]
        assert len(chosen) == 1 and chosen[0].url is not None
        assert chosen[0].url.endswith(f"/v1.2.3/copperlint_native-1.2.3-cp311-abi3-{tag}.whl")
        # an interpreter older than the wheels' abi3 floor, or another machine, selects nothing
        assert not any(r.marker and r.marker.evaluate({**env, "python_version": "3.10"}) for r in reqs)
    other = {"sys_platform": "linux", "platform_machine": "aarch64", "python_version": "3.12"}
    assert not any(r.marker and r.marker.evaluate(other) for r in reqs)


def test_native_lines_keep_the_plugin_requirements_in_place() -> None:
    lines = _reqs(build(native=True))
    assert lines[0].startswith("copperlint @ ") and lines[-1].startswith("kicad-python==")
    assert _reqs(build(native=True, source="pypi"))[1].startswith("copperlint-native==1.2.3 ; ")
