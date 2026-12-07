"""Board sessions over a fixture board for the daemon tests: a live session whose KiCad is a
``ModelBackend``, an offline session, and an event recorder."""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from copperlint.bridge.model_backend import ModelBackend
from copperlint.daemon.board import BoardOptions, BoardSession
from copperlint.daemon.jobs import JobRegistry

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "fixtures" / "boards" / "n0183to2k" / "n0183to2k.kicad_pcb"

FAST = BoardOptions(
    poll_min_s=0.03,
    poll_max_s=0.1,
    poll_selection_s=0.05,
    debounce_s=0.05,
    debounce_max_s=0.5,
    file_poll_s=0.1,
    reconnect_start_s=0.05,
    reconnect_cap_s=0.1,
    busy_wait_s=5.0,
    ui_busy_wait_s=0.05,
    queue_retry_s=0.05,
)


@dataclass
class Events:
    items: list[tuple[str, dict[str, Any]]] = field(default_factory=lambda: [])
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, type_: str, data: dict[str, Any]) -> None:
        with self.lock:
            self.items.append((type_, data))

    def of(self, type_: str) -> list[dict[str, Any]]:
        with self.lock:
            return [d for t, d in self.items if t == type_]

    def types(self) -> list[str]:
        with self.lock:
            return [t for t, _ in self.items]


def wait_for(pred: Callable[[], Any], timeout: float = 5.0) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def copy_board(tmp_path: Path) -> Path:
    dest = tmp_path / "boards" / FIXTURE.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE, dest)
    return dest


def live_session(
    tmp_path: Path, options: BoardOptions = FAST, **kw: Any
) -> tuple[BoardSession, ModelBackend, Events, Path]:
    board = copy_board(tmp_path)
    backend = ModelBackend(board)
    events = Events()
    session = BoardSession(
        "s1",
        "live",
        emit=events,
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "run" / "tmp",
        options=options,
        backend_factory=lambda: backend,
        job_registry=JobRegistry(),
        **kw,
    )
    return session, backend, events, board


def offline_session(tmp_path: Path, options: BoardOptions = FAST) -> tuple[BoardSession, Events, Path]:
    board = copy_board(tmp_path)
    events = Events()
    session = BoardSession(
        "s2",
        "offline",
        emit=events,
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "run" / "tmp",
        options=options,
        board_path=board,
        job_registry=JobRegistry(),
    )
    return session, events, board


def free_ref(session: BoardSession) -> str:
    return next(c["ref"] for c in session.components() if not c["locked"] and not c["held"])


def uuid_of(session: BoardSession, ref: str) -> str:
    cid = next(c["id"] for c in session.components() if c["ref"] == ref)
    static = session._static  # pyright: ignore[reportPrivateUsage]
    return static.footprints[static.index[cid]].fp_uuid
