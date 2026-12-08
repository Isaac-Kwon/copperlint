"""Optional external autorouter run (Freerouting). Bench only.

Freerouting is GPL-3.0. It is **never imported, vendored, bundled or shipped** by copperlint, and never
downloaded or installed by it: this module only starts it as a separate operating-system process when the
user has put a ``java`` runtime on the machine and pointed ``COPPERLINT_FREEROUTING_JAR`` at a Freerouting
jar. Without both, ``run`` returns a ``skipped`` result with the reason and nothing else happens. The
process gets a hard timeout and is killed when it runs over.

The command line is a template (``COPPERLINT_FREEROUTING_ARGS``, placeholders ``{dsn}`` ``{ses}``
``{passes}``); the default ``-de {dsn} -do {ses} -mp {passes}`` is the documented headless form of the
1.x / 2.x line and is unverified against the version you install, so adjust it if the run reports an error.

Results are read from the session file the router writes (see ``ses.measure``) and from its console log.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from copperlint.oracle.dsn import DsnDoc
from copperlint.oracle.ses import SesError, SesResult, measure, parse_log

ENV_JAR: Final = "COPPERLINT_FREEROUTING_JAR"
ENV_JAVA: Final = "COPPERLINT_JAVA"
ENV_ARGS: Final = "COPPERLINT_FREEROUTING_ARGS"
DEFAULT_ARGS: Final = "-de {dsn} -do {ses} -mp {passes}"
DEFAULT_TIMEOUT_S: Final = 300.0
DEFAULT_PASSES: Final = 20


def find_java(env: Mapping[str, str] | None = None) -> str | None:
    """Path of a ``java`` executable: ``COPPERLINT_JAVA``, then ``JAVA_HOME/bin``, then ``PATH``."""
    e = os.environ if env is None else env
    for cand in (e.get(ENV_JAVA), _java_home(e)):
        if cand and Path(cand).is_file():
            return cand
    return shutil.which("java", path=e.get("PATH"))


def _java_home(env: Mapping[str, str]) -> str | None:
    home = env.get("JAVA_HOME")
    if not home:
        return None
    for name in ("java.exe", "java"):
        p = Path(home) / "bin" / name
        if p.is_file():
            return str(p)
    return None


def find_jar(env: Mapping[str, str] | None = None) -> Path | None:
    """The Freerouting jar named by ``COPPERLINT_FREEROUTING_JAR`` if that file exists."""
    e = os.environ if env is None else env
    raw = e.get(ENV_JAR)
    if raw and Path(raw).is_file():
        return Path(raw)
    return None


def availability(env: Mapping[str, str] | None = None) -> tuple[bool, str]:
    """``(usable, reason)``; the reason says what is missing."""
    java, jar = find_java(env), find_jar(env)
    if java is None:
        return False, "java not found (set COPPERLINT_JAVA or JAVA_HOME, or put java on PATH)"
    if jar is None:
        return False, f"no Freerouting jar ({ENV_JAR} unset or not a file)"
    return True, f"java {java}, jar {jar}"


@dataclass(slots=True)
class RouterResult:
    status: str
    """``ok``, ``skipped``, ``timeout`` or ``error``."""
    reason: str = ""
    seconds: float = 0.0
    measured: SesResult | None = None
    log_numbers: dict[str, int] = field(default_factory=lambda: {})
    log_tail: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "reason": self.reason,
            "seconds": round(self.seconds, 2),
        }
        if self.measured is not None:
            out.update(self.measured.as_dict())
        if self.log_numbers:
            out["log"] = dict(sorted(self.log_numbers.items()))
        return out


def build_command(
    java: str, jar: Path, dsn: Path, ses: Path, *, passes: int, args: str | None = None
) -> list[str]:
    template = args if args is not None else os.environ.get(ENV_ARGS, DEFAULT_ARGS)
    words = shlex.split(template.format(dsn=str(dsn), ses=str(ses), passes=passes), posix=os.name != "nt")
    return [java, "-jar", str(jar), *words]


def run(
    doc: DsnDoc,
    dsn_path: Path,
    ses_path: Path,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    passes: int = DEFAULT_PASSES,
    env: Mapping[str, str] | None = None,
) -> RouterResult:
    """Route ``dsn_path`` (written from ``doc``) into ``ses_path``; a missing tool gives ``skipped``."""
    ok, why = availability(env)
    if not ok:
        return RouterResult("skipped", why)
    java, jar = find_java(env), find_jar(env)
    assert java is not None and jar is not None
    cmd = build_command(java, jar, dsn_path, ses_path, passes=passes)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        raw = exc.stdout
        tail = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else (raw or "")
        return RouterResult(
            "timeout", f"killed after {timeout_s:g} s", time.monotonic() - t0, log_tail=tail[-2000:]
        )
    except OSError as exc:
        return RouterResult("error", f"cannot start: {exc}", time.monotonic() - t0)
    secs = time.monotonic() - t0
    log = (proc.stdout or "") + (proc.stderr or "")
    nums = parse_log(log)
    if proc.returncode != 0 or not ses_path.is_file():
        return RouterResult(
            "error",
            f"exit {proc.returncode}, session file {'present' if ses_path.is_file() else 'missing'}",
            secs,
            log_numbers=nums,
            log_tail=log[-2000:],
        )
    try:
        measured = measure(ses_path.read_text(encoding="utf-8", errors="replace"), doc)
    except SesError as exc:
        return RouterResult(
            "error", f"session unreadable: {exc}", secs, log_numbers=nums, log_tail=log[-2000:]
        )
    return RouterResult("ok", "", secs, measured, nums, log[-2000:])
