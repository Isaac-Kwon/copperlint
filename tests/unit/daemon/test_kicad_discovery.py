"""KiCad endpoint candidates (kipy's defaults, per-instance sockets / pipes) and the probe cache."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from copperlint.daemon import kicad_discovery as kd


def test_windows_default_and_instance_pipes() -> None:
    pipes = [
        "C:\\T\\kicad\\api.sock",
        "C:\\T\\kicad\\api-4242.sock",
        "C:\\T\\other\\api.sock",
        "mojo.1234",
    ]
    got = kd.candidates({}, windows=True, tempdir="C:\\T", pipes=lambda: pipes)
    assert got == ["ipc://C:\\T\\kicad\\api.sock", "ipc://C:\\T\\kicad\\api-4242.sock"]


def test_environment_socket_comes_first() -> None:
    got = kd.candidates({"KICAD_API_SOCKET": "ipc://X"}, windows=True, tempdir="C:\\T", pipes=lambda: [])
    assert got[0] == "ipc://X"


def test_posix_sockets_and_flatpak(tmp_path: Path) -> None:
    flat = tmp_path / ".var" / "app" / "org.kicad.KiCad" / "cache" / "tmp" / "kicad"
    flat.mkdir(parents=True)
    (flat / "api.sock").write_text("")
    (flat / "api-77.sock").write_text("")
    (flat / "notes.txt").write_text("")
    got = kd.candidates({}, windows=False, home=str(tmp_path))
    assert f"ipc://{(flat / 'api.sock').as_posix()}" in [g.replace("\\", "/") for g in got]
    assert any(g.endswith("api-77.sock") for g in got)
    assert not any(g.endswith("notes.txt") for g in got)


def test_discover_caches_and_keeps_only_answering_instances() -> None:
    calls: list[str] = []
    now = [100.0]

    def check(url: str) -> dict[str, Any] | None:
        calls.append(url)
        return {"socket": url, "board": None} if url == "ipc://a" else None

    kd._cache = None  # pyright: ignore[reportPrivateUsage]
    found = kd.discover(clock=lambda: now[0], find=lambda: ["ipc://a", "ipc://b"], check=check)
    assert found == [{"socket": "ipc://a", "board": None}]
    kd.discover(clock=lambda: now[0] + 1, find=lambda: ["ipc://a", "ipc://b"], check=check)
    assert calls == ["ipc://a", "ipc://b"]
    now[0] += 10
    kd.discover(clock=lambda: now[0], find=lambda: ["ipc://a"], check=check)
    assert calls[-1] == "ipc://a" and len(calls) == 3
    kd._cache = None  # pyright: ignore[reportPrivateUsage]
