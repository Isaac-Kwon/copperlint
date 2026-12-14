"""The KiCad plugin files: manifest, launcher scripts and install."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import jsonschema
import pytest

from copperlint.daemon import plugin

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
SCRIPTS = ("start", "lint", "show", "clear")
KICAD_SCHEMA = sorted(Path("C:/Program Files/KiCad").glob("*/share/kicad/schemas/api.v1.schema.json"))


@pytest.fixture(autouse=True)
def _own_data_folders(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """The launcher reads the desktop app's registration: an app installed here must not leak in."""
    base = tmp_path_factory.mktemp("copperlint-dirs")
    monkeypatch.setenv("COPPERLINT_DATA_DIR", str(base / "data"))
    monkeypatch.setenv("COPPERLINT_RUN_DIR", str(base / "run"))


def load_launcher() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cl_launcher", PLUGIN / "launcher.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_p1_plugin_scripts_import_only_the_standard_library() -> None:
    local = {"launcher"}
    for path in sorted(PLUGIN.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                top = n.split(".")[0]
                assert top in sys.stdlib_module_names or top in local, (path.name, n)


def test_entry_scripts_are_short_and_name_their_action() -> None:
    for name in SCRIPTS:
        text = (PLUGIN / f"{name}.py").read_text(encoding="utf-8")
        assert len(text.splitlines()) <= 40
        assert f'launcher.run("{name}")' in text
    assert len((PLUGIN / "launcher.py").read_text(encoding="utf-8").splitlines()) <= 110


def test_manifest_matches_kicad_rules() -> None:
    doc = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
    assert doc["identifier"] == plugin.IDENTIFIER
    # KiCad's own check on top of the schema (api_plugin.cpp, also in kicommon.dll): a reverse-DNS identifier.
    # A plain name passes the schema but KiCad silently skips the plugin: no environment and no button.
    assert re.search(r"[\w\d]{2,}\.[\w\d]+\.[\w\d]+", doc["identifier"])
    assert re.fullmatch(r"^[a-zA-Z][-_a-zA-Z0-9.]{0,98}[a-zA-Z0-9]$", doc["identifier"])
    assert doc["runtime"]["type"] in ("python", "exec")
    ids = [a["identifier"] for a in doc["actions"]]
    assert ids == [*plugin.ACTIONS, "status"] and len(set(ids)) == len(ids)
    for a in doc["actions"]:
        assert re.fullmatch(r"^[a-zA-Z][-_a-zA-Z0-9.]{0,48}[a-zA-Z0-9]$", a["identifier"])
        assert len(a["name"]) <= 200 and len(a["description"]) <= 500
        assert (PLUGIN / a["entrypoint"]).is_file()
        assert a["scopes"] == ["pcb"]
        for icon in a.get("icons-light", []) + a.get("icons-dark", []):
            assert icon.endswith(".png") and (PLUGIN / icon).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert [a["identifier"] for a in doc["actions"] if a.get("show-button")] == ["start", "status"]


@pytest.mark.skipif(not KICAD_SCHEMA, reason="KiCad's api.v1 schema is not installed here")
def test_manifest_validates_against_the_installed_kicad_schema() -> None:
    schema = json.loads(KICAD_SCHEMA[-1].read_text(encoding="utf-8"))
    jsonschema.validate(json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8")), schema)


def test_launcher_runs_the_command_detached_with_the_environment_not_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod: Any = load_launcher()
    (tmp_path / "launcher.json").write_text(json.dumps({"command": ["py", "-m", "copperlint"]}))
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc://x")
    monkeypatch.setenv("KICAD_API_TOKEN", "SECRET-TOKEN")
    seen: dict[str, Any] = {}

    def fake_popen(args: list[str], **kw: Any) -> None:
        seen["args"], seen["kw"] = args, kw

    assert mod.run("lint", here=tmp_path, popen=fake_popen) == 0
    assert seen["args"] == ["py", "-m", "copperlint", "plugin-action", "lint"]
    assert not any("SECRET" in a or "ipc://" in a for a in seen["args"])
    assert seen["kw"]["env"]["KICAD_API_TOKEN"] == "SECRET-TOKEN"
    assert seen["kw"]["env"]["KICAD_API_SOCKET"] == "ipc://x"


def test_launcher_reports_missing_setup_and_missing_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod: Any = load_launcher()
    shown: list[str] = []
    monkeypatch.setattr(mod, "message", shown.append)
    assert mod.run("start", here=tmp_path) == 2
    assert "install-plugin" in shown[0]
    (tmp_path / "launcher.json").write_text(json.dumps({"command": ["nope"]}))

    def boom(*a: Any, **k: Any) -> None:
        raise FileNotFoundError("nope")

    assert mod.run("start", here=tmp_path, popen=boom) == 2
    assert "nope" in shown[1]
    (tmp_path / "launcher.json").write_text("{not json")
    assert mod.run("start", here=tmp_path) == 2


def test_installed_scripts_start_the_command_with_the_kicad_environment(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    out = tmp_path / "probe.json"
    probe.write_text(
        "import json, os, sys\n"
        f"open({str(out)!r}, 'w').write(json.dumps({{'argv': sys.argv[1:],"
        " 'sock': os.environ.get('KICAD_API_SOCKET'),"
        " 'tok': os.environ.get('KICAD_API_TOKEN')}))\n"
    )
    root = tmp_path / "plugins"
    assert plugin.install_plugin(root, command=[sys.executable, str(probe)], out=lambda s: None) == 0
    env = {
        "KICAD_API_SOCKET": "ipc://kicad-sock",
        "KICAD_API_TOKEN": "T0K",
        "SYSTEMROOT": "C:/Windows",
        "PATH": "",
    }
    res = subprocess.run([sys.executable, str(root / "copperlint" / "clear.py")], env=env, timeout=30)
    assert res.returncode == 0
    for _ in range(100):
        if out.exists() and out.read_text():
            break
        time.sleep(0.1)
    doc = json.loads(out.read_text())
    assert doc == {"argv": ["plugin-action", "clear"], "sock": "ipc://kicad-sock", "tok": "T0K"}


def test_install_copies_files_and_writes_launcher(tmp_path: Path) -> None:
    lines: list[str] = []
    assert plugin.install_plugin(tmp_path, command=["x", "y"], out=lines.append) == 0
    target = tmp_path / "copperlint"
    assert {p.name for p in target.iterdir()} == {p.name for p in PLUGIN.iterdir() if p.is_file()} | {
        "launcher.json"
    }
    launcher = json.loads((target / "launcher.json").read_text())
    assert launcher == {"schema": plugin.LAUNCHER_SCHEMA, "command": ["x", "y"]}
    assert not (PLUGIN / "launcher.json").exists()
    assert plugin.install_plugin(tmp_path, out=lines.append) == 0  # again: replaces our own files
    again = json.loads((target / "launcher.json").read_text())
    assert again["command"][1:] == ["-m", "copperlint"]
    assert any("installed" in x for x in lines)


def test_install_never_touches_a_foreign_folder(tmp_path: Path) -> None:
    other = tmp_path / "copperlint"
    other.mkdir()
    (other / "plugin.json").write_text(json.dumps({"identifier": "someone-else"}))
    (other / "keep.txt").write_text("mine")
    lines: list[str] = []
    assert plugin.install_plugin(tmp_path, out=lines.append) == 2
    assert (other / "keep.txt").read_text() == "mine" and not (other / "launcher.json").exists()
    assert "not touching" in lines[0]


def test_plugin_folder_by_platform() -> None:
    env = {"HOME": "/home/u", "XDG_DATA_HOME": "/data", "USERPROFILE": "C:/Users/u"}
    assert plugin.kicad_plugins_dir("10.0", env, "linux") == Path("/data/kicad/10.0/plugins")
    assert plugin.kicad_plugins_dir("10.0", {"HOME": "/home/u"}, "linux") == Path(
        "/home/u/.local/share/kicad/10.0/plugins"
    )
    assert plugin.kicad_plugins_dir("10.0", env, "darwin") == Path("/home/u/Documents/KiCad/10.0/plugins")
    assert plugin.kicad_plugins_dir("10.0", {"COPPERLINT_KICAD_PLUGINS": "/x"}, "linux") == Path("/x")
    win = plugin.kicad_plugins_dir("10.0", env, "win32")
    assert win.parts[-3:] == ("KiCad", "10.0", "plugins")


def test_cli_install_plugin_and_print_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from copperlint.cli import main

    assert main(["install-plugin", "--dest", str(tmp_path)]) == 0
    assert (tmp_path / "copperlint" / "plugin.json").is_file()
    capsys.readouterr()
    assert main(["install-plugin", "--dest", str(tmp_path), "--print-dir"]) == 0
    assert capsys.readouterr().out.strip() == str(tmp_path)


def test_launcher_expands_the_python_placeholder_to_its_own_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod: Any = load_launcher()
    (tmp_path / "launcher.json").write_text(json.dumps({"command": ["{python}", "-m", "copperlint"]}))
    seen: dict[str, Any] = {}
    assert mod.run("lint", here=tmp_path, popen=lambda args, **kw: seen.update(args=args)) == 0
    assert seen["args"] == [sys.executable, "-m", "copperlint", "plugin-action", "lint"]
    monkeypatch.setattr(mod.importlib.util, "find_spec", lambda name: None)
    assert mod.run("lint", here=tmp_path, popen=lambda args, **kw: seen.update(args=args)) == 0
    assert seen["args"] == [sys.executable, str(tmp_path / "progress.py"), "lint"]  # installs first


@pytest.mark.parametrize("action", ["start", "show"])
def test_window_actions_always_open_the_progress_window_first(tmp_path: Path, action: str) -> None:
    mod: Any = load_launcher()
    for command in (["{python}", "-m", "copperlint"], ["C:/py/python.exe", "-m", "copperlint"]):
        (tmp_path / "launcher.json").write_text(json.dumps({"command": command}))
        seen: dict[str, Any] = {}

        def popen(args: list[str], seen: dict[str, Any] = seen, **kw: Any) -> None:
            seen.update(args=args, kw=kw)

        assert mod.run(action, here=tmp_path, popen=popen) == 0
        assert seen["args"] == [sys.executable, str(tmp_path / "progress.py"), action]
        assert seen["kw"]["stdout"] == subprocess.DEVNULL and seen["kw"]["close_fds"]


def test_installed_follows_the_marker_written_after_the_packages_went_in(tmp_path: Path) -> None:
    mod: Any = load_launcher()
    prefix = tmp_path / "venv"
    prefix.mkdir()
    (tmp_path / "pkgs.txt").write_text("copperlint==1.2.3\n")
    doc = {"command": ["{python}", "-m", "copperlint"], "requirements": "pkgs.txt"}
    assert not mod.installed(tmp_path, doc, prefix)  # no marker yet
    marker = prefix / mod.MARKER
    marker.write_text(json.dumps({"requirements_sha256": mod.requirements_hash(tmp_path, doc)}))
    assert mod.installed(tmp_path, doc, prefix)
    (tmp_path / "pkgs.txt").write_text("copperlint==1.2.4\n")  # an update brings another list
    assert not mod.installed(tmp_path, doc, prefix)
    marker.write_text("{broken")
    assert not mod.installed(tmp_path, doc, prefix)
    assert mod.installed(tmp_path, {"command": ["C:/py/python.exe", "-m", "copperlint"]}, prefix)
