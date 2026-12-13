"""The frozen ``copperlint`` program. Skips unless ``scripts/build_sidecar.py`` has built it."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

import pytest
from support.mkpdf import make_pdf

from copperlint.io.documents import DEFAULT_EXTRACTOR, DocStore

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "packaging" / "sidecar" / "dist" / "copperlint"
EXE = DIST / "copperlint.exe"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
BOARDS = sorted((ROOT / "fixtures" / "boards").glob("*/*.kicad_pcb"))

pytestmark = [
    pytest.mark.sidecar,
    pytest.mark.skipif(not EXE.is_file(), reason="the sidecar has not been built"),
]


def _env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COPPERLINT_", "KICAD_API_", "PYTHON"))}
    env["COPPERLINT_RUN_DIR"] = str(home / "run")
    env["COPPERLINT_DATA_DIR"] = str(home / "data")
    env["COPPERLINT_CONFIG"] = str(home / "config.toml")
    return env


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(command, cwd=cwd, env=_env(cwd), capture_output=True, timeout=300, check=False)


def _untimed(data: bytes) -> bytes:
    """A report without the one field that says when it was made."""
    return re.sub(rb'"generated_at": "[^"]*"', b'"generated_at": ""', data)


def _check_version(exe: Path, cwd: Path) -> None:
    res = _run([str(exe)], cwd)
    assert res.returncode == 0, res.stderr
    assert res.stdout.decode().strip() == f"copperlint {VERSION}"


def _request(url: str, token: str | None = None, data: bytes | None = None) -> tuple[int, bytes]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(urllib.request.Request(url, data=data, headers=headers), timeout=10) as res:
        return res.status, res.read()


def _check_serve(exe: Path, home: Path, port: int) -> None:
    log = home / "serve.log"
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [str(exe), "serve", "--port", str(port), "--idle-exit", "1"],
            cwd=home,
            env=_env(home),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        info_path = home / "run" / "daemon.json"
        deadline = time.monotonic() + 60
        while not info_path.is_file():
            assert proc.poll() is None, log.read_text(errors="replace")
            assert time.monotonic() < deadline, "daemon.json did not appear"
            time.sleep(0.1)
        info = json.loads(info_path.read_text(encoding="utf-8"))
        assert info["port"] == port
        url, token = info["url"], info["token"]
        status, body = _request(f"{url}/api/v1/health", token)
        assert status == 200
        assert json.loads(body)["version"] == VERSION
        static = ROOT / "src" / "copperlint" / "dashboard" / "static"
        status, body = _request(f"{url}/")
        assert status == 200
        assert body == (static / "index.html").read_bytes()
        status, _ = _request(f"{url}/api/v1/shutdown", token, b"{}")
        assert status == 200
        assert proc.wait(timeout=30) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)


def test_no_argument_prints_version(tmp_path: Path) -> None:
    _check_version(EXE, tmp_path)


def test_serve(tmp_path: Path) -> None:
    _check_serve(EXE, tmp_path, 8711)


def test_runs_from_a_path_with_spaces_and_non_ascii(tmp_path: Path) -> None:
    copy = tmp_path / "copper lint ü"
    shutil.copytree(DIST, copy)
    _check_version(copy / "copperlint.exe", tmp_path)
    # its own port: the other serve test may run at the same time
    _check_serve(copy / "copperlint.exe", tmp_path, 8712)


@pytest.mark.parametrize(
    "extra",
    [
        [],
        ["--summary"],
        # these two read fab_profiles/ and schemas/ from beside the executable
        [
            "--fab",
            "jlcpcb_2l_standard",
            "--intent",
            str(ROOT / "schemas" / "examples" / "intent.example.yaml"),
        ],
    ],
    ids=["plain", "summary", "fab-intent"],
)
@pytest.mark.parametrize("board", BOARDS, ids=lambda p: p.stem)
def test_lint_matches_the_python_package(board: Path, extra: list[str], tmp_path: Path) -> None:
    results = []
    for name, command in (("frozen", [str(EXE)]), ("python", [sys.executable, "-m", "copperlint"])):
        cwd = tmp_path / name
        cwd.mkdir()
        printed = _run([*command, "lint", str(board), *extra], cwd)
        written = _run([*command, "lint", str(board), *extra, "-o", "report.json"], cwd)
        report = cwd / "report.json"
        results.append(
            (
                printed.returncode,
                _untimed(printed.stdout),
                printed.stderr,
                written.returncode,
                written.stdout,
                _untimed(report.read_bytes()) if report.is_file() else None,
            )
        )
    assert results[0][0] in (0, 1), results[0][2]
    assert results[0] == results[1]


def test_install_plugin_copies_the_plugin_files(tmp_path: Path) -> None:
    res = _run([str(EXE), "install-plugin", "--dest", str(tmp_path / "plugins")], tmp_path)
    assert res.returncode == 0, res.stderr
    (target,) = (tmp_path / "plugins").iterdir()
    source = ROOT / "plugin"
    expected = {f.name for f in source.iterdir() if f.is_file() and f.suffix in (".json", ".py", ".png")}
    assert expected <= {f.name for f in target.iterdir()}
    for name in expected - {"launcher.json"}:
        assert (target / name).read_bytes() == (source / name).read_bytes()


def test_pdf_text_is_extracted_by_the_executable(tmp_path: Path) -> None:
    pdf = tmp_path / "note ü.pdf"
    pdf.write_bytes(make_pdf([["Place the capacitor close to the pin."], ["Second page"]]))
    # what DEFAULT_EXTRACTOR is inside the frozen program, where sys.executable is the exe
    store = DocStore(tmp_path / "docs", extractor=(str(EXE), *DEFAULT_EXTRACTOR[1:]), timeout_s=60)
    text = store.text(store.register_file(pdf).doc)
    assert text is not None and text.error is None, text
    assert len(text.pages) == 2
    assert "Place the capacitor close to the pin." in text.pages[0]
    assert "Second page" in text.pages[1]
    # the project documents view adds -X utf8
    res = _run([str(EXE), "-X", "utf8", *DEFAULT_EXTRACTOR[1:], str(pdf)], tmp_path)
    assert res.returncode == 0, res.stderr
    assert len(json.loads(res.stdout.decode("utf-8"))["pages"]) == 2


def test_the_executable_runs_no_other_module(tmp_path: Path) -> None:
    res = _run([str(EXE), "-I", "-m", "platform"], tmp_path)
    assert res.returncode == 2
    assert res.stdout == b""
