"""Fixture that runs KiCad (GUI under Xvfb, IPC API on) in Docker for live-bridge tests.

The API socket is a Unix socket inside the container, so tests run Python *in* the container
through ``box.python(...)`` (kipy lives in /opt/kipy). Tests are marked ``live``.
"""

import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass, field

import pytest

IMAGE = os.environ.get("COPPERLINT_KICAD_IMAGE", "copperlint-kicad-gui:10.0.8")
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def pytest_configure(config):
    config.addinivalue_line("markers", "live: needs the KiCad-in-Docker box (docker/kicad-gui)")


def _docker(*args, check=True, timeout=600):
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        check=check,
        timeout=timeout,
        env={**os.environ, "MSYS_NO_PATHCONV": "1"},
    )


@dataclass
class KicadBox:
    name: str
    api_ready_seconds: float = 0.0
    env: dict = field(default_factory=dict)

    def exec(self, *cmd, timeout=120):
        r = _docker("exec", self.name, *cmd, check=False, timeout=timeout)
        return r.returncode, r.stdout, r.stderr

    def python(self, code, timeout=120):
        """Run code with kipy's interpreter inside the container; returns (rc, stdout, stderr)."""
        return self.exec("/opt/kipy/bin/python", "-c", code, timeout=timeout)

    def screenshot(self, dest):
        self.exec("sh", "-c", "DISPLAY=:99 import -window root /tmp/shot.png")
        _docker("cp", f"{self.name}:/tmp/shot.png", dest)
        return dest


@pytest.fixture(scope="session")
def kicad_box():
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    if _docker("info", check=False).returncode != 0:
        pytest.skip("docker daemon is not running")
    if _docker("image", "inspect", IMAGE, check=False).returncode != 0:
        pytest.skip(f"image {IMAGE} not built; see docker/kicad-gui/README.md")

    name = f"copperlint-kicad-{uuid.uuid4().hex[:8]}"
    _docker("run", "-d", "--name", name, "--cpus", "4", "--shm-size", "512m", IMAGE)
    try:
        t0 = time.time()
        box = KicadBox(name)
        while time.time() - t0 < 180:
            if box.exec("test", "-f", "/tmp/api_ready")[0] == 0:
                box.api_ready_seconds = time.time() - t0
                break
            time.sleep(1)
        else:
            logs = _docker("logs", name, check=False).stdout
            pytest.fail(f"KiCad API not ready within 180 s\n{logs}")
        yield box
    finally:
        _docker("rm", "-f", name, check=False)
