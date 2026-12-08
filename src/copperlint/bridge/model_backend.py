"""``ModelBackend``: the in-memory fake KiCad seeded from a real ``.kicad_pcb`` file.

Same commit / undo / busy semantics as ``FakeBackend`` (it is one), but its board text is the original file
text with the current footprint poses patched in by ``io.kicad_file.writer``, so the reader parses it and a
lint of that text equals a lint of the live model. Used for offline sessions (no KiCad) and as the fake
KiCad of end-to-end tests. Wrap it in the normal ``Bridge``; every write rule then applies as in live mode.

The original file is only read. ``save_as`` writes a copy elsewhere (never the original file or its
folder) together with the project's ``.kicad_pro`` / ``.kicad_dru`` under the new name, like KiCad's
"save as with project". Overlay shapes live only in memory and are never written.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from copperlint.bridge.kicad_ipc.fake import FakeBackend
from copperlint.bridge.kicad_ipc.port import FootprintPose, Refused, Side
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import apply_poses, board_layers

PROJECT_SUFFIXES = (".kicad_pro", ".kicad_dru")


def read_text(path: str | os.PathLike[str]) -> str:
    """Board text exactly as stored (no newline translation)."""
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def _same_path(a: str | os.PathLike[str], b: str | os.PathLike[str]) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


class ModelBackend(FakeBackend):
    """Fake KiCad over a board file. ``text`` overrides the file content (tests)."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        text: str | None = None,
        enabled_layers: Sequence[str] | None = None,
    ) -> None:
        self.source_path = os.path.abspath(os.fspath(path))
        self.original_text = read_text(self.source_path) if text is None else text
        read = parse_board(self.original_text)
        ox, oy = read.static.origin
        poses: list[FootprintPose] = []
        for i, fp in enumerate(read.static.footprints):
            pl = read.placement
            poses.append(
                FootprintPose(
                    uuid=fp.fp_uuid,
                    ref=fp.ref,
                    x=int(pl.x[i]) + ox,
                    y=int(pl.y[i]) + oy,
                    rot=int(pl.rot[i]),
                    side=Side(int(pl.side[i])),
                    locked=bool(pl.locked[i]),
                )
            )
        layers = list(enabled_layers) if enabled_layers is not None else board_layers(self.original_text)
        super().__init__(poses, enabled_layers=layers, path=self.source_path)
        self._text_cache: tuple[tuple[Any, ...], str] | None = None

    # -------------------------------------------------------------- text

    def current_text(self) -> str:
        """The original text with the current (pushed) footprint poses; no connection checks."""
        poses = tuple(sorted((p.uuid, p.x, p.y, p.rot) for p in self._state.footprints.values()))
        extra = tuple(it for kind in sorted(self._state.copper) for it in self._state.copper[kind])
        key = (poses, extra)
        if self._text_cache is not None and self._text_cache[0] == key:
            return self._text_cache[1]
        text = apply_poses(self.original_text, {u: (x, y, r) for u, x, y, r in poses})
        if extra:  # items added through ``user_edit_copper``: s-expression text appended to the board
            end = text.rstrip().rfind(")")
            text = text[:end] + "\n".join(extra) + "\n" + text[end:]
        self._text_cache = (key, text)
        return text

    def board_text(self) -> str:
        self._check_connected()  # answers while a modal is open, like KiCad
        self.board_text_calls += 1
        return self.current_text()

    def save_as(self, path: str) -> None:
        self._item_request("save_as")
        dest = Path(path)
        if not dest.is_absolute() or dest.suffix != ".kicad_pcb":
            raise Refused("unsafe_path", f"{path!r}: need an absolute path ending in .kicad_pcb")
        src = Path(self.source_path)
        if _same_path(dest, src) or _same_path(dest.parent, src.parent):
            raise Refused("unsafe_path", "copies never go into the board's own folder")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "w", encoding="utf-8", newline="") as fh:
            fh.write(self.current_text())
        for suffix in PROJECT_SUFFIXES:
            extra = src.with_suffix(suffix)
            if extra.is_file():
                shutil.copyfile(extra, dest.with_suffix(suffix))
        self.saved_copies.append(str(dest))
