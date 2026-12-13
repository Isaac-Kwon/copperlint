"""Build the one-folder ``copperlint`` program with PyInstaller.

    uv run --group sidecar python scripts/build_sidecar.py [--native] [--out DIR]

The result is ``DIR/copperlint/`` (default ``packaging/sidecar/dist``): ``copperlint.exe``, ``_internal/``,
and beside them ``schemas/`` and ``fab_profiles/``, which the program looks for one level above the package.
``--native`` first builds the Rust kernels into the current environment (needs cargo; see native/README.md).
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIDECAR = ROOT / "packaging" / "sidecar"
# repository folders that the program reads from the folder that holds the executable
BESIDE_EXE = ("fab_profiles", "schemas")


def build_native() -> None:
    uv = os.environ.get("UV") or shutil.which("uv")
    if uv is None:
        raise SystemExit("error: uv was not found (needed for --native)")
    env = dict(os.environ, VIRTUAL_ENV=sys.prefix)
    env["PATH"] = str(Path(uv).parent) + os.pathsep + env.get("PATH", "")
    manifest = ROOT / "native" / "copperlint-native" / "Cargo.toml"
    cmd = [uv, "tool", "run", "maturin", "develop", "--uv", "--release", "-m", str(manifest)]
    subprocess.run(cmd, check=True, cwd=ROOT, env=env)


def build(out: Path) -> Path:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN"]
    cmd += ["--distpath", str(out), "--workpath", str(SIDECAR / "build")]
    cmd.append(str(SIDECAR / "copperlint.spec"))
    subprocess.run(cmd, check=True, cwd=ROOT, env=dict(os.environ, PYTHONHASHSEED="0"))
    dist = out / "copperlint"
    for name in BESIDE_EXE:
        target = dist / name
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(ROOT / name, target, ignore=shutil.ignore_patterns("__pycache__"))
    return dist


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--native", action="store_true", help="build the Rust kernels first")
    parser.add_argument("--out", type=Path, default=SIDECAR / "dist", help="folder to build into")
    ns = parser.parse_args(argv)
    if ns.native:
        build_native()
    print(build(ns.out.resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
