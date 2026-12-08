"""The assembly plan file, ``assembly.yaml`` beside the intent file (JSON with the same shape is read when
the name ends in ``.json``). Written atomically (temp file in the same folder, then ``os.replace``); never
the board."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any

from copperlint.daemon.errors import ServiceError
from copperlint.intent.assembly import model

PLAN_NAME = "assembly.yaml"


class PlanStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> dict[str, Any] | None:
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
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise ServiceError("internal", f"cannot write the plan file: {exc}") from exc
