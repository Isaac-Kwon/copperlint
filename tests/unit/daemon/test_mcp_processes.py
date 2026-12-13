"""Which processes ``copperlint mcp-connections`` may close."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from copperlint.daemon import mcp_processes as m

PROGRAM = r"C:\Users\x\AppData\Local\copperlint desktop\copperlint\copperlint.exe"


def proc(pid: int, *args: str, exe: str = PROGRAM, parent: str | None = None) -> m.Proc:
    return m.Proc(pid, exe, (exe, *args), parent)


def test_only_mcp_stdio_processes_of_this_program_are_selected() -> None:
    mine = [proc(30, "mcp-stdio", "--profile", "lint"), proc(20, "mcp-stdio")]
    others = [
        proc(1, "serve", "--detach", "--hosted-by", "app"),
        proc(2, "stop", "--if-idle"),
        proc(3, "mcp-connections", "--close"),
        proc(4, "lint", "mcp-stdio"),  # a board of that name
        proc(5),
        proc(6, "mcp-stdio", exe=r"C:\venv\Scripts\copperlint.exe"),
        proc(7, "mcp-stdio", exe=PROGRAM + ".old"),
        m.Proc(8, r"C:\Program Files\claude\claude.exe", ("claude", "mcp-stdio")),
        m.Proc(9, PROGRAM, ()),  # its command line could not be read
        proc(99, "mcp-stdio"),  # the caller itself
    ]
    assert m.select_mcp([*mine, *others], PROGRAM, own_pid=99) == [mine[1], mine[0]]


def test_the_path_is_compared_as_windows_does() -> None:
    other_case = proc(1, "mcp-stdio", exe=PROGRAM.upper().replace("\\", "/"))
    assert m.select_mcp([other_case], PROGRAM, own_pid=0) == [other_case]


def test_the_description_counts_and_names_the_parents() -> None:
    one = proc(1, "mcp-stdio")
    assert m.describe([one]) == "1 MCP connection (copperlint.exe mcp-stdio)"
    two = [proc(1, "mcp-stdio", parent="claude.exe"), proc(2, "mcp-stdio", parent="claude.exe")]
    assert m.describe(two) == "2 MCP connections (copperlint.exe mcp-stdio), started by claude.exe"


def test_only_the_named_connections_may_be_ended() -> None:
    found = [proc(10, "mcp-stdio"), proc(11, "mcp-stdio")]
    assert m.approved(found, m.parse_pids("11,999")) == [found[1]]
    for bad in ("", "0", "-1", "1,", "all", "copperlint.exe"):
        with pytest.raises(ValueError):
            m.parse_pids(bad)


@pytest.mark.parametrize("host", ["app", "plugin", "cli"])
@pytest.mark.parametrize(
    ("answer", "busy"),
    [({"busy": True}, True), ({"busy": False}, False), ({}, True), (OSError("no"), True)],
)
def test_a_busy_daemon_of_any_host_refuses(
    monkeypatch: pytest.MonkeyPatch, host: str, answer: dict[str, bool] | OSError, busy: bool
) -> None:
    def call(*args: object) -> dict[str, bool]:
        if isinstance(answer, OSError):
            raise answer
        return answer

    monkeypatch.setattr(m, "read_info", lambda paths: SimpleNamespace(host=host))
    monkeypatch.setattr(m.client, "health", lambda info: {})
    monkeypatch.setattr(m.client, "call", call)
    assert m._daemon_busy() is busy  # noqa: SLF001


def test_no_daemon_is_not_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(m, "read_info", lambda paths: None)
    assert m._daemon_busy() is False  # noqa: SLF001


def test_from_source_nothing_is_listed_or_closed(capsys: pytest.CaptureFixture[str]) -> None:
    # the executable is then the Python interpreter, which must never be treated as this program
    assert m.cmd_mcp_connections(close=frozenset({1})) == m.EXIT_ERROR
    assert capsys.readouterr().out == ""
