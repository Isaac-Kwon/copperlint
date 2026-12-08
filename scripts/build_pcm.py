"""Build the KiCad Plugin and Content Manager (PCM) package and a repository that serves it.

Two steps, both writing under ``build/pcm/`` by default:

* ``build``: the package zip ``copperlint-pcm-<version>.zip`` (metadata.json, ``plugins/`` with the plugin
  files, ``requirements.txt``, ``copperlint-requirements.txt`` and ``launcher.json``, ``resources/icon.png``),
  then the repository files ``repository.json``, ``packages.json`` and ``resources.zip`` for that zip;
* ``index``: only the repository files, for a zip that already exists (for example the one attached to a
  GitHub Release), so the hash that KiCad checks is the hash of the file people download.

KiCad makes a virtual environment for the plugin and runs ``pip install -r requirements.txt`` in it, with no
progress shown and the toolbar button dead until it ends. So requirements.txt is empty, and the packages are in
``copperlint-requirements.txt``, which the plugin's progress window (``plugin/progress.py``) installs into that
environment on the first button press, with ``--only-binary :all:`` (wheels only), showing pip's output. It
names the copperlint wheel by URL (a GitHub Release asset, built with ``uv build``) and pins ``kicad-python``;
``--source pypi`` names the package on PyPI instead.

``--with-native`` (off by default) adds the optional Rust kernels (``copperlint-native``, one abi3 wheel per
platform) to requirements.txt, one line per platform with an environment marker, so that pip takes the line
of the machine it runs on and skips the others. The wheels must already be attached to the same release.
pip installs a requirements file all or nothing: a marker that selects a URL that does not exist (or a wheel
this Python cannot use) fails the whole install of the plugin, so the markers name only the platform and
Python versions the wheels are built for, and the flag stays off until the owner has approved it.

The output is a pure function of the repository files, the version and ``SOURCE_DATE_EPOCH`` (default: the
time of the last commit): the same inputs give the same bytes. Nothing is uploaded and nothing is installed.

Usage: python scripts/build_pcm.py build [--base-url URL] [--release-url URL] [--out DIR]
       python scripts/build_pcm.py index --zip FILE --base-url URL [--download-url URL] [--out DIR]
"""

from __future__ import annotations

import argparse
import calendar
import hashlib
import io
import json
import os
import re
import struct
import subprocess
import sys
import time
import tomllib
import zipfile
import zlib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "plugin"

DEFAULT_BASE_URL = "https://isaac-kwon.github.io/copperlint/"
DEFAULT_REPO_URL = "https://github.com/Isaac-Kwon/copperlint"
PACKAGE_ID = "dev.isaack.copperlint"
KICAD_VERSION = "10.0"
KICAD_PYTHON = "kicad-python==0.9.3"
LAUNCHER_SCHEMA = "copperlint/plugin-launcher@0"
PACKAGES_FILE = "copperlint-requirements.txt"
KICAD_REQUIREMENTS = (
    "# Empty on purpose: KiCad shows no progress while it installs these. The copperlint button installs\n"
    f"# {PACKAGES_FILE} instead, in a window that shows what it is doing.\n"
)
SCHEMA_URL = "https://go.kicad.org/pcm/schemas/v1"
PLUGIN_SUFFIXES = (".json", ".py", ".png")
MIN_EPOCH = 315532800  # 1980-01-01, the earliest time a zip entry can carry

DESCRIPTION = "Placement lint and AI harness for PCB floorplanning, live inside the PCB editor."
DESCRIPTION_FULL = (
    "copperlint checks the placement of the board that is open in KiCad against engineering rules (decoupling, "
    "loops, return paths, mixed-signal partitioning and more), shows the findings in its own window and marks "
    "them on an overlay layer you choose. Every change it makes is a KiCad commit, so Undo works. Board data "
    "never leaves your machine. After installing, enable the KiCad API (the installer offers to) and press the "
    "copperlint button in the PCB editor toolbar. The first press downloads copperlint's Python packages (about "
    "100 MB) and shows the progress in your browser. Needs KiCad 10."
)


# ---- inputs ---------------------------------------------------------------------------------------------


def project_version(root: Path = ROOT) -> str:
    """The version in pyproject.toml, in the form the PCM accepts (major.minor.patch, digits only)."""
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if not re.fullmatch(r"\d{1,4}\.\d{1,4}\.\d{1,6}", version):
        raise SystemExit(
            f"version {version!r} is not major.minor.patch with digits only; the PCM cannot take it"
        )
    return version


def source_epoch(root: Path = ROOT) -> int:
    """``SOURCE_DATE_EPOCH`` if set, else the time of the last commit, else 1980-01-01."""
    env = os.environ.get("SOURCE_DATE_EPOCH")
    if env:
        return max(int(env), MIN_EPOCH)
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "log", "-1", "--format=%ct"], capture_output=True, text=True, check=True
        ).stdout.strip()
        return max(int(out), MIN_EPOCH)
    except (OSError, subprocess.CalledProcessError, ValueError):
        return MIN_EPOCH


def wheel_name(version: str) -> str:
    return f"copperlint-{version}-py3-none-any.whl"


def zip_name(version: str) -> str:
    return f"copperlint-pcm-{version}.zip"


def release_url(base: str, version: str) -> str:
    """Where a tagged GitHub Release serves its assets."""
    return f"{base.rstrip('/')}/releases/download/v{version}/"


NATIVE_PYTHON_MARKER = 'python_version >= "3.11"'
"""The native wheels are abi3 for CPython 3.11 and later; an older interpreter cannot use them."""
NATIVE_PLATFORMS: tuple[tuple[str, str], ...] = (
    ("win_amd64", 'sys_platform == "win32" and platform_machine == "AMD64"'),
    ("macosx_10_12_x86_64", 'sys_platform == "darwin" and platform_machine == "x86_64"'),
    ("macosx_11_0_arm64", 'sys_platform == "darwin" and platform_machine == "arm64"'),
    (
        "manylinux_2_17_x86_64.manylinux2014_x86_64",
        'sys_platform == "linux" and platform_machine == "x86_64"',
    ),
)
"""Platform tag of each native wheel (as the release workflow builds it) and the marker that selects it."""


def native_wheel_name(version: str, platform_tag: str) -> str:
    return f"copperlint_native-{version}-cp311-abi3-{platform_tag}.whl"


def native_requirements(version: str, source: str, repo_url: str) -> str:
    """One requirement line per native platform, each with the marker that selects it."""
    lines = []
    for tag, marker in NATIVE_PLATFORMS:
        if source == "pypi":
            head = f"copperlint-native=={version}"
        else:
            head = f"copperlint-native @ {release_url(repo_url, version)}{native_wheel_name(version, tag)}"
        lines.append(f"{head} ; {marker} and {NATIVE_PYTHON_MARKER}\n")
    return "".join(lines)


def requirements_text(version: str, source: str, repo_url: str, native: bool = False) -> str:
    """The packages the plugin installs on first use. A direct URL to a wheel is allowed with
    ``--only-binary :all:``."""
    if source == "pypi":
        head = f"copperlint=={version}"
    elif source == "release":
        head = f"copperlint @ {release_url(repo_url, version)}{wheel_name(version)}"
    else:
        raise SystemExit(f"unknown source {source!r} (release or pypi)")
    extra = native_requirements(version, source, repo_url) if native else ""
    return f"{head}\n{extra}{KICAD_PYTHON}\n"


# ---- icon -----------------------------------------------------------------------------------------------


def _read_png_rgba(data: bytes) -> tuple[int, int, bytes]:
    """Width, height and raw RGBA rows of a non-interlaced 8-bit RGBA PNG (what plugin/icon-*.png are)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, size = 8, b"", None
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            size = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    if size is None or size[2:] != (8, 6, 0, 0, 0):
        raise ValueError("only non-interlaced 8-bit RGBA PNG is supported")
    w, h = size[0], size[1]
    raw = zlib.decompress(idat)
    stride, bpp = w * 4, 4
    rows: list[bytearray] = []
    prev = bytearray(stride)
    for y in range(h):
        ft = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ft == 1:
                line[i] = (line[i] + a) & 255
            elif ft == 2:
                line[i] = (line[i] + b) & 255
            elif ft == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif ft == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 255
        rows.append(line)
        prev = line
    return w, h, b"".join(bytes(r) for r in rows)


def _png(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = b"".join(b"\x00" + rgba[y * width * 4 : (y + 1) * width * 4] for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


def package_icon(plugin_dir: Path = PLUGIN_DIR, size: int = 64) -> bytes:
    """The 64x64 icon the PCM shows: the 48x48 toolbar icon centred on a transparent square."""
    w, h, rgba = _read_png_rgba((plugin_dir / "icon-48.png").read_bytes())
    ox, oy = (size - w) // 2, (size - h) // 2
    canvas = bytearray(size * size * 4)
    for y in range(h):
        start = ((y + oy) * size + ox) * 4
        canvas[start : start + w * 4] = rgba[y * w * 4 : (y + 1) * w * 4]
    return _png(size, size, bytes(canvas))


# ---- the package ----------------------------------------------------------------------------------------


def contact() -> dict[str, Any]:
    return {"name": "Minjae Kwon", "contact": {"web": DEFAULT_REPO_URL}}


def package_metadata(
    version: str, repo_url: str = DEFAULT_REPO_URL, status: str = "testing"
) -> dict[str, Any]:
    """metadata.json as it goes inside the archive: one version, no download_* keys."""
    return {
        "$schema": SCHEMA_URL,
        "name": "copperlint",
        "description": DESCRIPTION,
        "description_full": DESCRIPTION_FULL,
        "identifier": PACKAGE_ID,
        "type": "plugin",
        "author": contact(),
        "license": "MIT",
        "resources": {"homepage": repo_url},
        "versions": [
            {"version": version, "status": status, "kicad_version": KICAD_VERSION, "runtime": "ipc"}
        ],
    }


def _json_bytes(doc: Any) -> bytes:
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def package_files(
    version: str,
    *,
    source: str = "release",
    repo_url: str = DEFAULT_REPO_URL,
    status: str = "testing",
    plugin_dir: Path = PLUGIN_DIR,
    native: bool = False,
) -> dict[str, bytes]:
    """Archive path -> content, for every file of the package."""
    files: dict[str, bytes] = {}
    for f in sorted(plugin_dir.iterdir()):
        if f.is_file() and f.suffix in PLUGIN_SUFFIXES and f.name != "launcher.json":
            files[f"plugins/{f.name}"] = f.read_bytes()
    files["plugins/requirements.txt"] = KICAD_REQUIREMENTS.encode("utf-8")
    files[f"plugins/{PACKAGES_FILE}"] = requirements_text(version, source, repo_url, native).encode("utf-8")
    files["plugins/launcher.json"] = _json_bytes(
        {
            "schema": LAUNCHER_SCHEMA,
            "command": ["{python}", "-m", "copperlint"],
            "requirements": PACKAGES_FILE,
        }
    )
    files["resources/icon.png"] = package_icon(plugin_dir)
    files["metadata.json"] = _json_bytes(package_metadata(version, repo_url, status))
    return files


def write_zip(files: dict[str, bytes], epoch: int) -> bytes:
    """A zip with sorted entries, fixed times and modes, so the same files give the same bytes."""
    stamp = time.gmtime(max(epoch, MIN_EPOCH))[:6]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info.create_system = 3
            z.writestr(info, files[name], compresslevel=9)
    return buf.getvalue()


# ---- the repository -------------------------------------------------------------------------------------


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def zip_epoch(zip_bytes: bytes) -> int:
    """The newest entry time in a zip: the build time recorded by write_zip."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        return max(calendar.timegm((*i.date_time, 0, 0, 0)) for i in z.infolist())


def repository_files(zip_bytes: bytes, base_url: str, download_url: str) -> dict[str, bytes]:
    """repository.json, packages.json and resources.zip for one package zip.

    ``base_url`` is where these three files will be served (the folder ``pcm/`` under the site), and
    ``download_url`` is where the zip itself is downloaded from.
    """
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        meta = json.loads(z.read("metadata.json"))
        icon = z.read("resources/icon.png")
        install_size = sum(i.file_size for i in z.infolist())
    epoch = zip_epoch(zip_bytes)
    entry = dict(meta)
    entry.pop("$schema", None)
    entry["versions"] = [
        {
            **v,
            "download_url": download_url,
            "download_sha256": _sha256(zip_bytes),
            "download_size": len(zip_bytes),
            "install_size": install_size,
        }
        for v in meta["versions"]
    ]
    packages = _json_bytes({"packages": [entry]})
    resources = write_zip({f"{meta['identifier']}/icon.png": icon}, epoch)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))
    base = base_url.rstrip("/") + "/"
    repository = {
        "$schema": "https://gitlab.com/kicad/code/kicad/-/raw/master/kicad/pcm/schemas/pcm.v1.schema.json#/definitions/Repository",
        "name": "copperlint",
        "maintainer": contact(),
        "schema_version": 1,
        "packages": {
            "url": f"{base}packages.json",
            "sha256": _sha256(packages),
            "update_timestamp": epoch,
            "update_time_utc": stamp,
        },
        "resources": {
            "url": f"{base}resources.zip",
            "sha256": _sha256(resources),
            "update_timestamp": epoch,
            "update_time_utc": stamp,
        },
    }
    return {
        "repository.json": _json_bytes(repository),
        "packages.json": packages,
        "resources.zip": resources,
    }


def pcm_base_url(site_url: str) -> str:
    """The folder of the repository files on the documentation site."""
    return site_url.rstrip("/") + "/pcm/"


# ---- command line ---------------------------------------------------------------------------------------


def _write_all(out: Path, files: dict[str, bytes]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (out / name).write_bytes(data)
        print(f"{name}  {len(data)} bytes  sha256 {_sha256(data)}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "index"):
        p = sub.add_parser(name)
        p.add_argument(
            "--base-url",
            default=os.environ.get("SITE_URL") or DEFAULT_BASE_URL,
            help="documentation site URL; the repository is served under <base>/pcm/",
        )
        p.add_argument("--out", type=Path, default=ROOT / "build" / "pcm")
        p.add_argument(
            "--download-url", help="where the zip is downloaded from (default: the GitHub Release)"
        )
        p.add_argument("--repo-url", default=DEFAULT_REPO_URL, help="the GitHub repository (release assets)")
    b = sub.choices["build"]
    b.add_argument("--source", choices=("release", "pypi"), default="release")
    b.add_argument("--status", choices=("stable", "testing", "development", "deprecated"), default="testing")
    b.add_argument(
        "--with-native",
        action="store_true",
        help="also require the native kernel wheels (one marker line per platform; see the module docstring)",
    )
    b.add_argument("--wheel", type=Path, help="a built wheel: checked for the right name and copied to --out")
    sub.choices["index"].add_argument("--zip", type=Path, required=True, dest="zip_path")
    args = ap.parse_args(argv)

    out: Path = args.out
    if args.cmd == "build":
        version = project_version()
        if args.wheel is not None:
            if args.wheel.name != wheel_name(version):
                print(f"error: {args.wheel.name} is not {wheel_name(version)}", file=sys.stderr)
                return 2
        zip_bytes = write_zip(
            package_files(
                version,
                source=args.source,
                repo_url=args.repo_url,
                status=args.status,
                native=args.with_native,
            ),
            source_epoch(),
        )
        files = {zip_name(version): zip_bytes}
        if args.wheel is not None:
            files[args.wheel.name] = args.wheel.read_bytes()
    else:
        zip_bytes = args.zip_path.read_bytes()
        version = json.loads(zipfile.ZipFile(io.BytesIO(zip_bytes)).read("metadata.json"))["versions"][0][
            "version"
        ]
        files = {}
    download = args.download_url or release_url(args.repo_url, version) + zip_name(version)
    files.update(repository_files(zip_bytes, pcm_base_url(args.base_url), download))
    _write_all(out, files)
    print(f"add this repository in KiCad: {pcm_base_url(args.base_url)}repository.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
