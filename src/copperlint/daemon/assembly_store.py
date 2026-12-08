"""The assembly plan file, ``assembly.yaml`` beside the intent file (JSON with the same shape is read when
the name ends in ``.json``). Written atomically (temp file in the same folder, then ``os.replace``); never
the board.

Every read and write of one store goes through its lock, so a reader in the daemon (the flow, the window)
never holds the file open while the runner replaces it: on Windows that replace fails with a sharing error.
A reader outside the daemon (an editor, a virus scanner) can still hold it for a moment, so the replace is
tried a few times."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from pathlib import Path
from typing import Any, Final

from copperlint.daemon.errors import ServiceError
from copperlint.intent.assembly import model

PLAN_NAME = "assembly.yaml"
REPLACE_TRIES: Final = 5
REPLACE_PAUSE_S: Final = 0.05
"""Pause before the next try, times the try number (heuristic: a scanner holds a file for milliseconds)."""


def replace_retrying(
    src: Path, dst: Path, tries: int = REPLACE_TRIES, pause_s: float = REPLACE_PAUSE_S
) -> None:
    """``os.replace`` that tries again when another process has ``dst`` open (``PermissionError``)."""
    for k in range(1, tries + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if k == tries:
                raise
            time.sleep(pause_s * k)


class PlanStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()

    def read(self) -> dict[str, Any] | None:
        with self.lock:
            if not self.path.is_file():
                return None
            try:
                text = self.path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ServiceError("internal", f"cannot read the plan file: {exc}") from exc
        try:
            return model.loads(text, is_json=self.path.suffix == ".json")
        except model.PlanError as exc:
            raise ServiceError("invalid_plan", f"{self.path.name}: {exc.message}") from exc

    def write(self, doc: dict[str, Any]) -> None:
        text = model.dumps_json(doc) if self.path.suffix == ".json" else model.dumps(doc)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with self.lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                replace_retrying(tmp, self.path)
            except OSError as exc:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise ServiceError("internal", f"cannot write the plan file: {exc}") from exc
