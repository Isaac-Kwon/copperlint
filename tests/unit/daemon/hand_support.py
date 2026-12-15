"""Shared setup of the hand placement tests: a live session over the I2C moisture sensor board (every part
dropped beside the outline) with its plan, one leaf group set to ``person``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from assembly_support import FAST_PARAMS, live_stripped

from copperlint.daemon.assembly import board_box
from copperlint.daemon.board import BoardSession

BOARD = "i2c-moisture-sensor"
LEAF = "cl-45bfe24e81"
BLOCK = "blk-45bfe24e81"
PERSON = "human:ui"
AGENT = "agent:t"


def hand_session(tmp_path: Path, placement: str | None = "person") -> tuple[BoardSession, Any, Path]:
    s, backend, board = live_stripped(tmp_path, BOARD)
    out = s.propose_assembly({"start": "proposal", "ops": [FAST_PARAMS]}, AGENT)
    assert out["written"]
    if placement is not None:
        ops = [{"op": "set", "cluster": LEAF, "fields": {"placement": placement}}]
        res = s.propose_assembly({"ops": ops}, PERSON)
        assert res["written"], res
    return s, backend, board


def members(s: BoardSession, cid: str = LEAF) -> list[dict[str, Any]]:
    out = s.get_assembly("hand", cid, None, PERSON)
    return [r for r in out["rows"] if r["t"] == "m"]


def draft(s: BoardSession, keys: list[str], dx_mm: float = 0.0) -> list[dict[str, Any]]:
    """``move_to`` actions that put each part on the board (a narrow, tall outline), 20 mm apart, by key."""
    snap = s.assembly_snapshot()
    box = board_box(snap)
    assert box is not None
    cx, cy = (box[0] + box[2]) / 2e6, (box[1] + box[3]) / 2e6
    return [
        {"tool": "move_to", "args": {"id": k, "x_mm": cx + dx_mm, "y_mm": cy + 20.0 * (i - 1), "rot_deg": 0}}
        for i, k in enumerate(sorted(keys))
    ]


def state_hash(s: BoardSession) -> str:
    return str(s.get_assembly("hand", None, None, PERSON)["state_hash"])
