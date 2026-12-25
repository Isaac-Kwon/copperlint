"""``copperlint agent-place`` end to end with a real private daemon and the mock provider, plus the
benchmark script's stripped copies. Local only: no endpoint is contacted."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from copperlint.cli import main
from copperlint.daemon.runtime import Paths, wait_for_daemon

ROOT = Path(__file__).resolve().parents[3]
BOARD = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"


def _bench() -> object:
    spec = importlib.util.spec_from_file_location(
        "bench_placer_arms", ROOT / "scripts" / "bench_placer_arms.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def daemon_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, str]]:
    tmp = tmp_path_factory.mktemp("agent")
    env = {k: v for k, v in os.environ.items() if not k.startswith("COPPERLINT_")}
    env.update(COPPERLINT_RUN_DIR=str(tmp / "run"), COPPERLINT_DATA_DIR=str(tmp / "data"))
    # Start the daemon here and wait for it with a bound fit for a loaded machine: agent-place waits only
    # 30 s for a daemon it starts itself, and under the parallel suite a start can take longer than that.
    # serve --detach gives up after 30 s too, but the daemon it spawned keeps starting.
    subprocess.run(
        [sys.executable, "-m", "copperlint", "serve", "--detach"], env=env, capture_output=True, timeout=180
    )
    assert wait_for_daemon(Paths.from_env(env), 180.0) is not None, "the test daemon did not start"
    yield env
    subprocess.run([sys.executable, "-m", "copperlint", "stop"], env=env, capture_output=True, timeout=60)


def agent(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "copperlint", "agent-place", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )


@pytest.fixture(scope="module")
def stripped(tmp_path_factory: pytest.TempPathFactory) -> Path:
    mod = _bench()
    dst = tmp_path_factory.mktemp("strip") / "stripped.kicad_pcb"
    refs = mod.strip_board(BOARD, dst, 6)  # type: ignore[attr-defined]
    assert len(refs) == 6
    return dst


def test_the_none_provider_repairs_a_stripped_board_into_a_separate_copy(
    daemon_env: dict[str, str], stripped: Path, tmp_path: Path
) -> None:
    before = stripped.read_bytes()
    out = tmp_path / "copy.kicad_pcb"
    res = tmp_path / "run.json"
    p = agent(daemon_env, str(stripped), "-o", str(out), "--provider", "none", "--result", str(res))
    assert p.returncode == 0, p.stderr + p.stdout
    assert stripped.read_bytes() == before  # the source board is never written
    assert out.exists() and out.read_bytes() != before
    doc = json.loads(res.read_text(encoding="utf-8"))
    assert doc["score_start"]["hard"] > 0 and doc["score_end"]["hard"] == 0
    assert doc["score_end"]["soft_cost"] < doc["score_start"]["soft_cost"]
    assert doc["steps_applied"] >= 1 and doc["tokens"] == 0
    log = [
        json.loads(x)
        for x in (tmp_path / "copy.kicad_pcb.agent.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert log[0]["kind"] == "run" and log[0]["provider"] == "none" and log[-1]["kind"] == "end"
    turns = [r for r in log if r["kind"] == "turn"]
    assert turns and all("sent" in t and "reply" in t for t in turns)


def test_hybrid_runs_the_placer_first_and_keeps_both_records(
    daemon_env: dict[str, str], stripped: Path, tmp_path: Path
) -> None:
    out = tmp_path / "h.kicad_pcb"
    res = tmp_path / "h.json"
    p = agent(
        daemon_env, str(stripped), "-o", str(out), "--provider", "none", "--hybrid",
        "--place-mode", "scratch", "--place-budget", "5000", "--result", str(res),
    )  # fmt: skip
    assert p.returncode == 0, p.stderr + p.stdout
    doc = json.loads(res.read_text(encoding="utf-8"))
    assert doc["solver"]["score_before"]["hard"] > 0 and doc["solver"]["score_after"]["hard"] == 0
    assert (tmp_path / "h.kicad_pcb.place.json").exists()
    assert not [x for x in tmp_path.iterdir() if x.name.startswith(".copperlint")]  # scratch folders removed


def test_refusals_leave_no_trace(daemon_env: dict[str, str], stripped: Path, tmp_path: Path) -> None:
    p = agent(daemon_env, str(stripped), "-o", str(stripped), "--provider", "none")
    assert p.returncode == 2 and "refusing to write the input board" in p.stderr
    p = agent(daemon_env, str(stripped), "--provider", "none")
    assert p.returncode == 2 and "-o" in p.stderr
    p = agent(daemon_env, str(stripped), "-o", str(tmp_path / "x.kicad_pcb"), "--provider", "openai")
    assert p.returncode == 2 and "--model" in p.stderr
    p = agent(daemon_env, "--provider", "none", "--hybrid")
    assert p.returncode == 2
    assert not list(tmp_path.glob("*.kicad_pcb"))


def test_the_command_is_registered(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["agent-place", "--help"]) == 0
    assert "--hybrid" in capsys.readouterr().out
