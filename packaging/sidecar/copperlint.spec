# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe: the copperlint command line as a one-folder Windows program.

Run through ``scripts/build_sidecar.py``, which also places ``schemas/`` and ``fab_profiles/`` beside the exe.
"""

import importlib.util
import os
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parents[1]


def tree(source, dest):
    """Every file below ``source`` (without bytecode caches), in a fixed order."""
    base = ROOT / source
    return [
        (str(f), (Path(dest) / f.parent.relative_to(base)).as_posix())
        for f in sorted(base.rglob("*"))
        if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc"
    ]


def version_resource():
    if sys.platform != "win32":
        return None
    from PyInstaller.utils.win32 import versioninfo as vi

    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    parts = [int(p) for p in version.split(".")[:3]]
    numbers = tuple(parts + [0] * (4 - len(parts)))
    strings = {
        "CompanyName": "copperlint",
        "FileDescription": "copperlint",
        "FileVersion": version,
        "InternalName": "copperlint",
        "LegalCopyright": "MIT License",
        "OriginalFilename": "copperlint.exe",
        "ProductName": "copperlint",
        "ProductVersion": version,
    }
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            vi.StringFileInfo(
                [vi.StringTable("040904B0", [vi.StringStruct(k, v) for k, v in strings.items()])]
            ),
            vi.VarFileInfo([vi.VarStruct("Translation", [1033, 1200])]),
        ],
    )


datas = sorted(collect_data_files("copperlint"))
datas += tree("plugin", "copperlint/plugin_files")
datas += tree("skills", "copperlint/skills_files")

# copperlint imports many of its modules only when a command needs them
hiddenimports = sorted(collect_submodules("copperlint")) + sorted(collect_submodules("kipy"))
hiddenimports += ["pynng", "google.protobuf", "pypdf"]
if importlib.util.find_spec("copperlint_native") is not None:
    hiddenimports.append("copperlint_native")

a = Analysis(
    [os.path.join(SPECPATH, "entry.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "hypothesis", "pyright"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="copperlint",
    console=True,
    upx=False,
    version=version_resource(),
)
coll = COLLECT(exe, a.binaries, a.datas, name="copperlint", upx=False)
