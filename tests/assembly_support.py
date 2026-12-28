"""Helpers for the assembly tests: a fixture board with every part dropped beside the outline (as an update
from the schematic leaves it) and sessions over it."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from copperlint.core.geometry import pad_box_on_board, point_in
from copperlint.core.model import BoardStatic, Placement, Point, Routing
from copperlint.daemon.board import BoardOptions, BoardSession
from copperlint.daemon.jobs import JobRegistry
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import apply_poses

ROOT = Path(__file__).resolve().parents[1]
BOARDS = ROOT / "fixtures" / "boards"
FIXTURES = {
    "n0183to2k": BOARDS / "n0183to2k" / "n0183to2k.kicad_pcb",
    "i2c-moisture-sensor": BOARDS / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb",
    "hasp-switchplate": next((BOARDS / "hasp-switchplate").glob("*.kicad_pcb")),
}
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


def copper_freed(static: BoardStatic, placement: Placement, routing: Routing, ref: str) -> Routing:
    """``routing`` less every track, arc and via that ends on a pad of ``ref``, as a person removes the tracks
    that hold a part in KiCad: a fully routed fixture then keeps one part the assembly may move."""
    r = next(i for i, fp in enumerate(static.footprints) if fp.ref == ref)
    x, y, rot, side = (int(v[r]) for v in (placement.x, placement.y, placement.rot, placement.side))
    boxes = [pad_box_on_board(p, x, y, rot, side) for p in static.footprints[r].pads]

    def on(*pts: Point) -> bool:
        return any(point_in((int(px), int(py)), b) >= 0 for px, py in pts for b in boxes)

    return Routing(
        tracks=tuple(t for t in routing.tracks if not on(t.start, t.end)),
        arcs=tuple(a for a in routing.arcs if not on(a.start, a.end)),
        vias=tuple(v for v in routing.vias if not on(v.at)),
        zones=routing.zones,
    )


def stripped_text(text: str) -> str:
    """The board with every unlocked footprint (edge connectors too) on a grid 20 mm right of the outline."""
    rb = parse_board(text)
    static, pl = rb.static, rb.placement
    ox, oy = static.origin
    xs = [int(v) for v in pl.outline.outer.pts[:, 0]]
    ys = [int(v) for v in pl.outline.outer.pts[:, 1]]
    x0, y0 = max(xs) + 20_000_000 + ox, min(ys) + oy
    poses: dict[str, tuple[int, int, int]] = {}
    cols = 8
    pitch = 8_000_000
    k = 0
    for i, fp in enumerate(static.footprints):
        if bool(pl.locked[i]):
            continue
        poses[fp.fp_uuid] = (x0 + (k % cols) * pitch, y0 + (k // cols) * pitch, 0)
        k += 1
    return apply_poses(text, poses)


def stripped_board(tmp_path: Path, name: str) -> Path:
    src = FIXTURES[name]
    dest = tmp_path / "boards" / src.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(stripped_text(src.read_text(encoding="utf-8")), encoding="utf-8", newline="")
    for extra in src.parent.glob("*.kicad_pro"):
        shutil.copyfile(extra, dest.parent / extra.name)
    return dest


def offline(tmp_path: Path, name: str, **kw: Any) -> tuple[BoardSession, Path]:
    board = stripped_board(tmp_path, name)
    s = BoardSession(
        "s9",
        "offline",
        emit=lambda t, d: None,
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "run" / "tmp",
        options=FAST,
        board_path=board,
        job_registry=JobRegistry(),
        **kw,
    )
    return s, board


def live_stripped(tmp_path: Path, name: str, **kw: Any) -> tuple[BoardSession, Any, Path]:
    """A live session whose KiCad is a ``ModelBackend`` over the stripped board."""
    from copperlint.bridge.model_backend import ModelBackend

    board = stripped_board(tmp_path, name)
    backend = ModelBackend(board)
    s = BoardSession(
        "s8",
        "live",
        emit=lambda t, d: None,
        data_dir=tmp_path / "data",
        tmp_dir=tmp_path / "run" / "tmp",
        options=FAST,
        backend_factory=lambda: backend,
        job_registry=JobRegistry(),
        **kw,
    )
    return s, backend, board


FAST_PARAMS: dict[str, Any] = {
    "op": "params",
    "params": {
        "split": {"stage_budget": 3000, "stage_time_cap_s": 600},
        "place": {"k": 3, "sites_max": 60, "settle_budget": 800},
    },
}
