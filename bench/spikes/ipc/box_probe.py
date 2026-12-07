"""Probe of the KiCad IPC API against a live PCB editor. Run inside the container:

    /opt/kipy/bin/python /opt/box_probe.py [--shot /tmp/shot.png]

Prints one JSON object with results and timings (ms) and exits non-zero when a check fails.
"""

import argparse
import json
import os
import subprocess
import sys
import time

from kipy import KiCad
from kipy.board_types import BoardLayer, BoardSegment
from kipy.geometry import Vector2
from kipy.util.units import from_mm, to_mm


def timed(out, key, fn):
    t = time.perf_counter()
    r = fn()
    out.setdefault("timings_ms", {})[key] = round((time.perf_counter() - t) * 1000, 1)
    return r


def connect(socket_path=None, timeout_ms=10000):
    return (
        KiCad(socket_path=socket_path, timeout_ms=timeout_ms) if socket_path else KiCad(timeout_ms=timeout_ms)
    )


def probe(shot=None):
    out, checks = {}, {}
    kicad = connect()
    out["version"] = str(timed(out, "get_version", kicad.get_version))
    board = kicad.get_board()
    fps = timed(out, "get_footprints", board.get_footprints)
    out["footprint_count"] = len(fps)
    fp = fps[0]
    before = (fp.position.x, fp.position.y)
    out["footprint0"] = {
        "uuid": fp.id.value,
        "x_mm": to_mm(fp.position.x),
        "y_mm": to_mm(fp.position.y),
        "orientation_deg": fp.orientation.degrees,
        "locked": fp.locked,
        "reference": fp.reference_field.text.value,
    }

    # Move one footprint by +1 mm inside a commit, then read it back.
    commit = board.begin_commit()
    fp.position = Vector2.from_xy(before[0] + from_mm(1), before[1])
    board.update_items(fp)
    board.push_commit(commit, "probe move")
    after = next(f for f in board.get_footprints() if f.id.value == fp.id.value)
    checks["move_verified"] = (after.position.x, after.position.y) == (before[0] + from_mm(1), before[1])

    # Undo: kipy has no undo call; fall back to moving it back.
    commit = board.begin_commit()
    after.position = Vector2.from_xy(*before)
    board.update_items(after)
    board.push_commit(commit, "probe move back")
    back = next(f for f in board.get_footprints() if f.id.value == fp.id.value)
    checks["move_back"] = (back.position.x, back.position.y) == before

    # Move every footprint by +0.1 mm: latency of update_items for the whole board.
    fps = board.get_footprints()
    for f in fps:
        f.position = Vector2.from_xy(f.position.x + from_mm(0.1), f.position.y)
    timed(out, "update_items_all", lambda: board.update_items(list(fps)))
    for f in fps:
        f.position = Vector2.from_xy(f.position.x - from_mm(0.1), f.position.y)
    board.update_items(list(fps))

    # Create and delete a graphic line on a user layer. A layer that is not enabled on the
    # board (e.g. User.1 on this demo) is silently ignored by create_items, so use Cmts.User.
    seg = BoardSegment()
    seg.layer = BoardLayer.BL_Cmts_User
    seg.start = Vector2.from_xy_mm(10, 10)
    seg.end = Vector2.from_xy_mm(20, 20)
    created = timed(out, "create_items", lambda: board.create_items(seg))
    ids = [c.id.value for c in created]
    checks["shape_created"] = any(s.id.value in ids for s in board.get_shapes())
    board.remove_items(created)
    checks["shape_deleted"] = not any(s.id.value in ids for s in board.get_shapes())

    text = timed(out, "get_as_string", board.get_as_string)
    out["board_string_bytes"] = len(text)
    checks["board_string_ok"] = text.lstrip().startswith("(kicad_pcb")

    if shot:
        subprocess.run(
            ["import", "-display", os.environ.get("DISPLAY", ":99"), "-window", "root", shot], check=True
        )
        checks["screenshot"] = os.path.getsize(shot) > 1000

    out["checks"] = checks
    out["ok"] = all(checks.values())
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--shot")
    result = probe(ap.parse_args().shot)
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["ok"] else 1)
