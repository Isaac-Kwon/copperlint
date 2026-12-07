"""Probe: cost of polling a board over IPC and which cheap signals reveal a change. Run in the box.

    /opt/kipy/bin/python poll_cost.py

Times (median of 7) get_footprints, get_item_bounding_box on all footprints, get_as_string, get_selection,
ping, get_open_documents; then checks which signal changes after (a) a 1 mm move, (b) a 180 degree rotation,
(c) a pure selection change, (d) an undo. Prints one JSON object.
"""

import hashlib
import json
import statistics
import time

from kipy import KiCad
from kipy.geometry import Angle, Vector2
from kipy.proto.common.types import DocumentType
from kipy.util.units import from_mm


def timed(fn, n=7):
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t) * 1000)
    return {"median_ms": round(statistics.median(ts), 1), "min_ms": round(min(ts), 1), "max_ms": round(max(ts), 1)}


def digest(s: str) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:10]


def main() -> None:
    k = KiCad(timeout_ms=60000)
    board = k.get_board()
    fps = list(board.get_footprints())
    out: dict = {"footprints": len(fps), "timings": {}}
    T = out["timings"]
    T["ping"] = timed(k.ping)
    T["get_open_documents"] = timed(lambda: k.get_open_documents(DocumentType.DOCTYPE_PCB))
    T["get_selection"] = timed(board.get_selection)
    T["get_footprints"] = timed(board.get_footprints, 5 if len(fps) < 800 else 3)
    T["get_footprints+pose_extract"] = timed(
        lambda: [(f.position.x, f.position.y, f.orientation.degrees, f.layer, f.locked) for f in board.get_footprints()],
        5 if len(fps) < 800 else 3,
    )
    T["get_item_bounding_box(all fp)"] = timed(lambda: board.get_item_bounding_box(fps), 5 if len(fps) < 800 else 3)
    T["get_as_string"] = timed(board.get_as_string, 5 if len(fps) < 800 else 3)

    def sig_poses() -> str:
        return digest(
            repr(sorted((f.id.value, f.position.x, f.position.y, round(f.orientation.degrees, 3), f.layer) for f in board.get_footprints()))
        )

    def sig_bbox() -> str:
        return digest(repr([(b.pos.x, b.pos.y, b.size.x, b.size.y) for b in board.get_item_bounding_box(fps)]))

    def sig_text() -> str:
        return digest(board.get_as_string())

    def sigs() -> dict:
        return {"poses": sig_poses(), "bbox": sig_bbox(), "text": sig_text()}

    def changed(a: dict, b: dict) -> list:
        return [k for k in a if a[k] != b[k]]

    base = sigs()
    ev: dict = {}
    # (c) selection only
    board.add_to_selection([fps[0]])
    ev["selection_only_changes"] = changed(base, sigs())
    board.clear_selection()
    # (a) 1 mm move in a commit
    f = board.get_footprints()[0]
    commit = board.begin_commit()
    f.position = Vector2.from_xy(f.position.x + from_mm(1), f.position.y)
    board.update_items([f])
    board.push_commit(commit, "probe move")
    after_move = sigs()
    ev["move_1mm_changes"] = changed(base, after_move)
    # (d) undo
    k.run_action("common.Interactive.undo")
    time.sleep(0.5)
    ev["undo_restores"] = changed(base, sigs())
    # (b) 180 degree rotation
    f = board.get_footprints()[0]
    commit = board.begin_commit()
    f.orientation = Angle.from_degrees(f.orientation.degrees + 180)
    board.update_items([f])
    board.push_commit(commit, "probe rotate")
    ev["rotate_180_changes"] = changed(base, sigs())
    k.run_action("common.Interactive.undo")
    time.sleep(0.5)
    ev["after_second_undo_changed"] = changed(base, sigs())
    out["change_signals"] = ev
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
