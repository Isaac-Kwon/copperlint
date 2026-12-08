from __future__ import annotations

from pathlib import Path

import pytest
from oracle_support import MM, two_part_board

from copperlint.oracle import freerouting
from copperlint.oracle.dsn import build_dsn
from copperlint.oracle.ses import SesError, measure, parse_log


def test_skips_cleanly_without_java_and_jar(tmp_path: Path) -> None:
    doc = build_dsn(*two_part_board())
    env = {"PATH": str(tmp_path)}
    ok, why = freerouting.availability(env)
    assert not ok and "java" in why
    res = freerouting.run(doc, tmp_path / "a.dsn", tmp_path / "a.ses", env=env)
    assert res.status == "skipped" and "java" in res.reason
    assert res.as_dict()["status"] == "skipped"


def test_skips_without_jar_when_java_present(tmp_path: Path) -> None:
    fake_java = tmp_path / "java"
    fake_java.write_text("")
    env = {
        "COPPERLINT_JAVA": str(fake_java),
        "PATH": "",
        "COPPERLINT_FREEROUTING_JAR": str(tmp_path / "none.jar"),
    }
    ok, why = freerouting.availability(env)
    assert not ok and "jar" in why.lower()


def test_command_template(tmp_path: Path) -> None:
    cmd = freerouting.build_command("java", Path("fr.jar"), Path("a.dsn"), Path("a.ses"), passes=7)
    assert cmd[:3] == ["java", "-jar", "fr.jar"] and "-mp" in cmd and "7" in cmd
    custom = freerouting.build_command(
        "java", Path("x.jar"), Path("a.dsn"), Path("a.ses"), passes=1, args="--in {dsn}"
    )
    assert custom[-2] == "--in"


SES = """(session b (base_design b.dsn) (routes (resolution um 1000) (network_out
  (net "N1"
    (wire (path F.Cu 200 4500 -10000 14500 -10000) (type route))
    (via Via_600_300_um 14500 -10000))))
)"""


def test_measure_complete_net() -> None:
    doc = build_dsn(*two_part_board(dx=10 * MM), plane_nets={"GND"})
    r = measure(SES, doc)
    assert (r.nets, r.connections, r.connected, r.complete_nets) == (1, 1, 1, 1)
    assert r.completion_pct == 100.0
    assert r.vias == 1 and r.wires == 1 and r.length_nm == 10 * MM


def test_measure_incomplete_net() -> None:
    doc = build_dsn(*two_part_board(dx=10 * MM), plane_nets={"GND"})
    half = SES.replace("14500 -10000)", "9000 -10000)", 1).replace("(via Via_600_300_um 14500 -10000)", "")
    r = measure(half, doc)
    assert r.connected == 0 and r.completion_pct == 0.0 and r.complete_nets == 0
    empty = measure("(session b (routes (resolution um 1000) (network_out)))", doc)
    assert empty.completion_pct == 0.0 and empty.length_nm == 0


def test_measure_rejects_garbage() -> None:
    doc = build_dsn(*two_part_board())
    with pytest.raises(SesError):
        measure("(pcb x)", doc)
    with pytest.raises(SesError):
        measure("(session x)", doc)


def test_log_numbers() -> None:
    assert parse_log("done: 3 unrouted connections, 120 vias") == {"unrouted": 3, "vias": 120}
    assert parse_log("nothing") == {}
