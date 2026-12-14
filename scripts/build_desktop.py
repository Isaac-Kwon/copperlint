"""Build the Windows installer of the desktop app.

    uv run --group sidecar python scripts/build_desktop.py [--native] [--skip-sidecar] [--out DIR]
    python scripts/build_desktop.py --sign-only [--out DIR]

Needs cargo and tauri-cli (``cargo install tauri-cli --version 2.13.1 --locked``). The result is
``DIR/copperlint_<version>_x64-setup.exe`` (default ``build/desktop``), and ``DIR/portable/``: the app next to
its bundled program, which runs without installing (for trying a build; it registers itself as the desktop app
while it runs, as the installed one does).

The update signature (``.sig``) and the update manifest (``latest.json``) are written only when
``TAURI_SIGNING_PRIVATE_KEY`` is set (with ``TAURI_SIGNING_PRIVATE_KEY_PASSWORD``, empty if the key has none)
and the app is configured with the public key of the same pair. Otherwise only the installer is built.
The private key is given to the signing command only, not to the build. ``--sign-only`` signs an installer
built before and needs only Python and tauri-cli; the release workflow does this in a job of its own.
The signature names the app version, and the app refuses one that does not match latest.json.
"""

import argparse
import base64
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"
NOTICES = ROOT / "THIRD_PARTY_NOTICES"
# licence texts of the native components, verbatim from their projects
LICENCE_TEXTS = ROOT / "packaging" / "sidecar" / "licences"
DIST = ROOT / "packaging" / "sidecar" / "dist" / "copperlint"
KEY_VAR = "TAURI_SIGNING_PRIVATE_KEY"
PASSWORD_VAR = "TAURI_SIGNING_PRIVATE_KEY_PASSWORD"
# crates compiled into what the installer carries: the app, and the optional kernels in the bundled program
MANIFESTS = (DESKTOP / "Cargo.toml", ROOT / "native" / "copperlint-native" / "Cargo.toml")
LICENCE_FILES = ("licen", "copying", "notice", "copyright", "unlicense")


def warn(message: str) -> None:
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: "
    print(prefix + message, flush=True)


def is_licence(name: str) -> bool:
    return name.lower().startswith(LICENCE_FILES)


def shipped_crates(manifest: Path) -> list[dict[str, Any]]:
    """The crates linked into a Windows x64 build of ``manifest``: no build tools, tests or macros."""
    cmd = ["cargo", "metadata", "--format-version", "1", "--locked"]
    cmd += ["--filter-platform", "x86_64-pc-windows-msvc", "--manifest-path", str(manifest)]
    meta = json.loads(subprocess.run(cmd, check=True, capture_output=True).stdout)
    packages = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    seen: set[str] = set()
    todo: list[str] = [meta["resolve"]["root"]]
    while todo:
        for dep in nodes[todo.pop()]["deps"]:
            found = dep["pkg"]
            if found in seen or not any(k["kind"] is None for k in dep["dep_kinds"]):
                continue
            if any("proc-macro" in t["kind"] for t in packages[found]["targets"]):
                continue
            seen.add(found)
            todo.append(found)
    return sorted((packages[i] for i in seen), key=lambda p: (p["name"], p["version"]))


def python_packages(notices: str) -> list[str]:
    """The names in the table of bundled Python packages."""
    section = notices.split("## Python packages", 1)[1].split("\n## ", 1)[0]
    rows = [line.split("|")[1].strip() for line in section.splitlines() if line.startswith("|")]
    return [name for name in rows[2:] if not name.startswith("CPython")]


def add_licences(dist: Path) -> None:
    """Put the notices and the licence texts into the bundled folder, so the installer carries them."""
    shutil.copy(ROOT / "LICENSE", dist / "LICENSE")
    shutil.copy(NOTICES, dist / NOTICES.name)
    out = dist / "licences"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    shutil.copytree(LICENCE_TEXTS, out, dirs_exist_ok=True)
    python_licence = Path(sys.base_prefix) / "LICENSE.txt"
    if python_licence.is_file():
        shutil.copy(python_licence, out / "CPython-LICENSE.txt")
    else:
        warn(f"no CPython licence text at {python_licence}")

    notices = NOTICES.read_text(encoding="utf-8")
    for name in python_packages(notices):
        try:
            files = importlib.metadata.files(name) or []
        except importlib.metadata.PackageNotFoundError:
            continue  # the native kernels are not there without --native
        for file in files:
            if file.parts[0].endswith(".dist-info") and is_licence(file.name):
                # the whole path: one package can hold several files of the same name
                shutil.copy(str(file.locate()), out / "-".join([name, *file.parts[1:]]))

    for manifest in MANIFESTS:
        for crate in shipped_crates(manifest):
            name, version = crate["name"], crate["version"]
            if f"| {name} | {version} |" not in notices:
                warn(f"{NOTICES.name} does not list the crate {name} {version}")
            for file in sorted(Path(crate["manifest_path"]).parent.iterdir()):
                if file.is_file() and is_licence(file.name):
                    shutil.copy(file, out / f"{name}-{version}-{file.name}")


def key_id(encoded: str) -> bytes:
    """The key id in a public key or a signature as Tauri writes them (base64 of a minisign file)."""
    line = base64.b64decode(encoded).decode("utf-8").splitlines()[1]
    return base64.b64decode(line)[2:10]


def signed_version(signature: str) -> str | None:
    """The app version in the trusted comment of a signature, which the signature itself covers."""
    comment = base64.b64decode(signature).decode("utf-8").splitlines()[2]
    fields = comment.removeprefix("trusted comment: ").split("\t")
    return next((f.removeprefix("version:") for f in fields if f.startswith("version:")), None)


def manifest_json(version: str, signature: str, url: str, notes: str, date: str) -> str:
    platform = {"signature": signature, "url": url}
    data = {"version": version, "notes": notes, "pub_date": date, "platforms": {"windows-x86_64": platform}}
    return json.dumps(data, indent=2) + "\n"


def sign(installer: Path, version: str, conf: dict[str, Any], secrets: dict[str, str], notes: str) -> None:
    updater = conf["plugins"]["updater"]
    pubkey = updater.get("pubkey", "").strip()
    if not secrets.get(KEY_VAR):
        warn(f"{KEY_VAR} is not set: the installer is NOT signed; no .sig and no latest.json")
        return
    if not pubkey:
        warn("the app has no updater public key to verify a signature with: no .sig and no latest.json")
        return
    env = dict(os.environ, **secrets)
    env.setdefault(PASSWORD_VAR, "")  # without it the signing command asks on the terminal
    subprocess.run(
        ["cargo", "tauri", "signer", "sign", "--app-version", version, str(installer)],
        check=True,
        cwd=DESKTOP,
        env=env,
    )
    signature_file = installer.with_name(installer.name + ".sig")
    signature = signature_file.read_text(encoding="utf-8").strip()
    if key_id(signature) != key_id(pubkey):
        signature_file.unlink()
        raise SystemExit("error: the private key does not belong to the app's public key; nothing to publish")
    # the app refuses a signature that does not name the version that latest.json announces
    if signed_version(signature) != version:
        signature_file.unlink()
        raise SystemExit(f"error: the signature is not bound to version {version}; nothing to publish")
    releases = updater["endpoints"][0].split("/releases/")[0] + "/releases"
    url = f"{releases}/download/v{version}/{installer.name}"
    date = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = manifest_json(version, signature, url, notes or f"{releases}/tag/v{version}", date)
    (installer.parent / "latest.json").write_text(text, encoding="utf-8", newline="\n")


def portable(release: Path, dest: Path, exe_name: str) -> bool:
    """Copy the built app and its bundled program (``copperlint/`` next to the app, where it looks for it) to
    ``dest``. A running copy cannot be replaced: it is left whole with a warning, never half deleted."""
    if dest.exists():
        old = dest.with_name(dest.name + ".old")
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
        try:
            dest.rename(old)  # fails while a file in it is in use, before anything is removed
        except OSError:
            warn(f"the portable copy in {dest} is in use and was not updated: close it and build again")
            return False
        shutil.rmtree(old, ignore_errors=True)
    staging = dest.with_name(dest.name + ".new")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    shutil.copy2(release / exe_name, staging / exe_name)
    shutil.copytree(release / "copperlint", staging / "copperlint")
    staging.rename(dest)
    return True


def merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in patch.items():
        old = out.get(key)
        out[key] = merge(old, value) if isinstance(old, dict) and isinstance(value, dict) else value
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--native", action="store_true", help="build the Rust kernels into the program")
    parser.add_argument("--skip-sidecar", action="store_true", help="reuse the program built before")
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "desktop", help="folder for the results")
    parser.add_argument("--config", type=Path, help="JSON file merged over desktop/tauri.conf.json")
    parser.add_argument("--notes-file", type=Path, help="release notes to put into latest.json")
    parser.add_argument("--sign-only", action="store_true", help="sign the installer already in --out")
    ns = parser.parse_args(argv)

    secrets = {name: os.environ.pop(name) for name in (KEY_VAR, PASSWORD_VAR) if name in os.environ}
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    conf = json.loads((DESKTOP / "tauri.conf.json").read_text(encoding="utf-8"))
    extra: list[str] = []
    if ns.config:
        conf = merge(conf, json.loads(ns.config.read_text(encoding="utf-8")))
        extra = ["--config", str(ns.config.resolve())]

    out: Path = ns.out.resolve()
    installer = out / f"copperlint_{version}_x64-setup.exe"
    notes = ns.notes_file.read_text(encoding="utf-8") if ns.notes_file else ""
    if ns.sign_only:
        if not installer.is_file():
            raise SystemExit(f"error: no installer to sign at {installer}")
        sign(installer, version, conf, secrets, notes)
        return 0

    if not ns.skip_sidecar:
        cmd = [sys.executable, str(ROOT / "scripts" / "build_sidecar.py")]
        subprocess.run(cmd + (["--native"] if ns.native else []), check=True, cwd=ROOT)
    add_licences(DIST)

    # signing is a separate step below, so the build itself never asks for a key
    cmd = ["cargo", "tauri", "build", "--ci", *extra]
    cmd += ["--config", json.dumps({"bundle": {"createUpdaterArtifacts": False}}), "--", "--locked"]
    subprocess.run(cmd, check=True, cwd=DESKTOP)

    metadata = ["cargo", "metadata", "--format-version", "1", "--no-deps"]
    found = subprocess.run(metadata, check=True, cwd=DESKTOP, capture_output=True)
    target = Path(json.loads(found.stdout)["target_directory"])
    built = target / "release" / "bundle" / "nsis" / f"{conf['productName']}_{version}_x64-setup.exe"

    out.mkdir(parents=True, exist_ok=True)
    for old in [*out.glob("copperlint_*_x64-setup.exe*"), out / "latest.json"]:
        old.unlink(missing_ok=True)
    shutil.copy(built, installer)
    sign(installer, version, conf, secrets, notes)
    if portable(target / "release", out / "portable", f"{conf['mainBinaryName']}.exe"):
        print(f"{out / 'portable' / (conf['mainBinaryName'] + '.exe')} (runs without installing)")
    for file in sorted([*out.glob("copperlint_*_x64-setup.exe*"), *out.glob("latest.json")]):
        print(f"{file} ({file.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
