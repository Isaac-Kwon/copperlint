"""Probe: what do get_footprints / get_selection / get_as_string return during an interactive move?

Run inside the KiCad box. Two interactions are driven with xdotool: the ``m`` hotkey (move tool, part
follows the cursor) and a mouse-button-down drag. Prints one JSON object.
"""

import json
import os
import re
import subprocess
import time

from kipy import KiCad
from kipy.util.units import to_mm

ENV = {**os.environ, "DISPLAY": ":99"}


def xdo(*args):
    subprocess.run(["xdotool", *args], env=ENV, check=True)


def timed(fn):
    t = time.perf_counter()
    try:
        res, err = fn(), None
    except Exception as e:  # noqa: BLE001
        res, err = None, f"{type(e).__name__}: {e}"
    return res, err, round((time.perf_counter() - t) * 1000, 1)


def pos(board, ref):
    for f in board.get_footprints():
        if f.reference_field.text.value == ref:
            return (round(to_mm(f.position.x), 3), round(to_mm(f.position.y), 3))
    return None


def sample(k, board, ref, label, out):
    rec = {}
    p, err, ms = timed(lambda: pos(board, ref))
    rec["get_footprints"] = {"pos_mm": p, "error": err, "ms": ms}
    s, err, ms = timed(lambda: [i.id.value for i in board.get_selection()])
    rec["get_selection"] = {"n": None if s is None else len(s), "error": err, "ms": ms}
    s, err, ms = timed(lambda: len(board.get_as_string()))
    rec["get_as_string"] = {"chars": s, "error": err, "ms": ms}
    s, err, ms = timed(lambda: k.ping())
    rec["ping"] = {"error": err, "ms": ms}
    out[label] = rec


def main():
    k = KiCad(timeout_ms=10000)
    board = k.get_board()
    fps = board.get_footprints()
    target = next(f for f in fps if f.reference_field.text.value == "U5") if any(
        f.reference_field.text.value == "U5" for f in fps
    ) else fps[0]
    ref = target.reference_field.text.value
    out = {"ref": ref, "start_mm": pos(board, ref)}

    k.run_action("common.Control.zoomFitScreen")
    time.sleep(0.5)
    board.clear_selection()
    board.add_to_selection([target])
    k.run_action("common.Control.zoomFitSelection")
    time.sleep(1.0)
    cx, cy = 670, 383  # canvas centre in the 1280x720 window

    # 1. move tool via hotkey
    xdo("mousemove", str(cx), str(cy))
    time.sleep(0.3)
    xdo("key", "m")
    time.sleep(0.5)
    for step in range(1, 4):
        xdo("mousemove", str(cx + 60 * step), str(cy + 20 * step))
        time.sleep(0.4)
    sample(k, board, ref, "during_move_hotkey", out)
    time.sleep(0.5)
    sample(k, board, ref, "during_move_hotkey_2nd_sample", out)
    xdo("key", "Escape")
    time.sleep(0.8)
    sample(k, board, ref, "after_escape", out)

    # 2. mouse drag
    board.clear_selection()
    k.run_action("common.Control.zoomFitSelection")
    board.add_to_selection([target])
    k.run_action("common.Control.zoomFitSelection")
    time.sleep(1.0)
    xdo("mousemove", str(cx), str(cy))
    time.sleep(0.3)
    xdo("mousedown", "1")
    time.sleep(0.3)
    for step in range(1, 6):
        xdo("mousemove", str(cx + 40 * step), str(cy + 15 * step))
        time.sleep(0.3)
    sample(k, board, ref, "during_mouse_drag", out)
    xdo("key", "Escape")
    xdo("mouseup", "1")
    time.sleep(0.8)
    sample(k, board, ref, "after_drag_cancelled", out)
    out["end_mm"] = pos(board, ref)
    print(json.dumps(out, indent=1))

def drag_poses() -> dict:
    """During the move tool: pose of the dragged part as seen by get_selection and get_as_string."""
    k = KiCad(timeout_ms=10000)
    board = k.get_board()
    target = next(f for f in board.get_footprints() if f.reference_field.text.value == "U5")
    k.run_action("common.Control.zoomFitScreen")
    time.sleep(0.5)
    board.clear_selection()
    board.add_to_selection([target])
    k.run_action("common.Control.zoomFitSelection")
    time.sleep(1.0)
    xdo("mousemove", "670", "383")
    time.sleep(0.3)
    xdo("key", "m")
    time.sleep(0.5)
    xdo("mousemove", "800", "450")
    time.sleep(0.6)
    sel = board.get_selection()
    sel_pos = [(round(to_mm(i.position.x), 3), round(to_mm(i.position.y), 3)) for i in sel if hasattr(i, "position")]
    text = board.get_as_string()
    at = None
    marker = "\n\t(footprint "
    starts = [m.start() for m in re.finditer(re.escape(marker), text)]
    for i, s in enumerate(starts):
        block = text[s : starts[i + 1] if i + 1 < len(starts) else len(text)]
        if f'(uuid "{target.id.value}")' in block:
            a = re.search(r"\(at ([-\d.]+) ([-\d.]+)", block)
            at = a.groups() if a else None
            break
    xdo("key", "Escape")
    time.sleep(0.5)
    return {"selection_pos_mm": sel_pos, "board_string_at": at, "original_mm": (207.899, 107.95)}


if __name__ == "__main__":
    if os.environ.get("LP4_POSES"):
        print(json.dumps(drag_poses()))
    else:
        main()
