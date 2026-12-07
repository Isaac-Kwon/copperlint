"""3D model extents from STEP files, with an on-disk cache outside the repository.

Only the ``CARTESIAN_POINT`` records are read (text scan, streamed in chunks, so multi-megabyte models
cost little memory). The box of all points is an upper bound of the part body: it can include terminal
and pin points, which is what a spacing rule wants. Control points of curved surfaces make the box
slightly loose, never too small.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_POINT_RE: Final = re.compile(
    rb"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*"
    rb"([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)\s*\)\s*;",
    re.IGNORECASE,
)
_CHUNK: Final = 1 << 20
_CACHE_VERSION: Final = 1

Vec3 = tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class StepBox:
    """Extent of a model in mm, model frame (z up, board surface at z = 0)."""

    lo: Vec3
    hi: Vec3


def _unit_scale_to_mm(head: bytes) -> float:
    """Length unit of the file from its header/units records; KiCad models are mm."""
    text = head.decode("latin-1", "replace").upper()
    if re.search(r"CONVERSION_BASED_UNIT\(\s*'INCH'", text):
        return 25.4
    if re.search(r"SI_UNIT\(\s*\.MILLI\.\s*,\s*\.METRE\.", text):
        return 1.0
    if re.search(r"SI_UNIT\(\s*\.CENTI\.\s*,\s*\.METRE\.", text):
        return 10.0
    if re.search(r"SI_UNIT\(\s*\$\s*,\s*\.METRE\.", text):
        return 1000.0
    return 1.0


def read_step_box(path: Path) -> StepBox | None:
    """Bounding box of all points of a STEP file in mm, or None if it holds no points."""
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    found = False
    unit_text = bytearray()
    carry = b""
    with path.open("rb") as f:
        while True:
            chunk = f.read(_CHUNK)
            if not chunk:
                break
            data = carry + chunk
            cut = data.rfind(b";")
            if cut < 0:
                carry = data
                continue
            body, carry = data[: cut + 1], data[cut + 1 :]
            if len(unit_text) < 2_000_000:
                unit_text += b"".join(
                    m.group(0) for m in re.finditer(rb"(?:SI_UNIT|CONVERSION_BASED_UNIT)[^;]*;", body, re.I)
                )
            for m in _POINT_RE.finditer(body):
                for i in range(3):
                    v = float(m.group(i + 1))
                    if v < lo[i]:
                        lo[i] = v
                    if v > hi[i]:
                        hi[i] = v
                found = True
    if not found:
        return None
    k = _unit_scale_to_mm(bytes(unit_text))
    return StepBox((lo[0] * k, lo[1] * k, lo[2] * k), (hi[0] * k, hi[1] * k, hi[2] * k))


# --------------------------------------------------------------------------- cache


def default_cache_file() -> Path:
    """``<user cache dir>/copperlint/model_boxes.json`` (never inside a repository)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "copperlint" / "model_boxes.json"


class BoxCache:
    """JSON cache of model boxes keyed by path + mtime + size; a changed file is a different key."""

    def __init__(
        self, cache_file: Path | None = None, reader: Callable[[Path], StepBox | None] = read_step_box
    ):
        self.cache_file = cache_file if cache_file is not None else default_cache_file()
        self._reader = reader
        self._entries: dict[str, list[float] | None] = {}
        self._dirty = False
        self.hits = 0
        self.misses = 0
        try:
            raw = json.loads(self.cache_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("version") == _CACHE_VERSION:
                self._entries = dict(raw.get("entries", {}))
        except (OSError, ValueError):
            pass

    @staticmethod
    def key(path: Path) -> str:
        st = path.stat()
        return f"{path.resolve().as_posix()}|{st.st_mtime_ns}|{st.st_size}"

    def get_box(self, path: Path) -> StepBox | None:
        """Box of the STEP file at ``path`` (None if it has no points). Raises OSError if missing."""
        key = self.key(path)
        if key in self._entries:
            self.hits += 1
            v = self._entries[key]
            return None if v is None else StepBox((v[0], v[1], v[2]), (v[3], v[4], v[5]))
        self.misses += 1
        box = self._reader(path)
        self._entries[key] = None if box is None else [*box.lo, *box.hi]
        self._dirty = True
        return box

    def save(self) -> None:
        if not self._dirty:
            return
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"version": _CACHE_VERSION, "entries": self._entries}, sort_keys=True),
                encoding="utf-8",
            )
            tmp.replace(self.cache_file)
            self._dirty = False
        except OSError:
            pass
