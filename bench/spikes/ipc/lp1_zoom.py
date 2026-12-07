"""Probe: zoom to the selection in KiCad 10.0.8. Run inside the KiCad box with the box's kipy interpreter.

    /opt/kipy/bin/python lp1_zoom.py [REF]

For each candidate (run_action names, then the raw FocusOnItem / SyncSelection commands) it selects one
footprint far from the view centre, resets the view, runs the candidate and compares a screenshot of the
screen with the reset screenshot (ImageMagick compare, number of differing pixels). Prints one JSON object.
"""

import json
import os
import subprocess
import sys
import time

from kipy import KiCad
from kipy.proto.common.commands import cross_probe_commands_pb2 as cp
from kipy.proto.common.commands import editor_commands_pb2 as ec

ENV = {**os.environ, "DISPLAY": ":99"}


def shot(path):
    subprocess.run(["import", "-window", "root", path], env=ENV, check=True)


def diff(a, b):
    r = subprocess.run(["compare", "-metric", "AE", a, b, "null:"], env=ENV, capture_output=True, text=True)
    return int(float(r.stderr.strip().split()[0]))


def windows():
    r = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", ""], env=ENV, capture_output=True, text=True)
    names = []
    for w in r.stdout.split():
        n = subprocess.run(["xdotool", "getwindowname", w], env=ENV, capture_output=True, text=True).stdout.strip()
        if n:
            names.append(n)
    return sorted(set(names))


def main():
    k = KiCad(timeout_ms=10000)
    board = k.get_board()
    fps = board.get_footprints()
    ref = sys.argv[1] if len(sys.argv) > 1 else None
    if ref is None:
        # footprint farthest from the centroid
        cx = sum(f.position.x for f in fps) / len(fps)
        cy = sum(f.position.y for f in fps) / len(fps)
        far = max(fps, key=lambda f: (f.position.x - cx) ** 2 + (f.position.y - cy) ** 2)
    else:
        far = next(f for f in fps if f.reference_field.text.value == ref)
    ref = far.reference_field.text.value
    out = {"ref": ref, "version": str(k.get_version()), "tests": {}}
    # known good starting view
    k.run_action("common.Control.zoomFitScreen")
    time.sleep(0.8)

    def attempt(name, fn):
        board.clear_selection()
        board.add_to_selection([far])
        k.run_action("common.Control.zoomFitScreen")
        time.sleep(0.8)
        shot("/tmp/lp1_base.png")
        t = time.perf_counter()
        try:
            res = fn()
            err = None
        except Exception as e:  # noqa: BLE001
            res, err = None, f"{type(e).__name__}: {e}"
        ms = round((time.perf_counter() - t) * 1000, 1)
        time.sleep(1.0)
        shot("/tmp/lp1_after.png")
        out["tests"][name] = {
            "result": None if res is None else str(res).strip().replace("\n", " "),
            "error": err,
            "ms": ms,
            "pixels_changed": diff("/tmp/lp1_base.png", "/tmp/lp1_after.png"),
            "windows": windows(),
        }

    for action in [
        "common.Control.zoomFitSelection",
        "common.Control.centerSelection",
        "common.Control.zoomCenter",
        "common.Control.zoomFitObjects",
        "common.Control.zoomFitScreen",
        "pcbnew.Control.zoomFitSelection",
        "pcbnew.Control.zoomFitObjects",
        "common.Control.zoomInCenter",
        "common.Control.nonexistentAction",
    ]:
        attempt(f"run_action {action}", lambda a=action: k.run_action(a))

    spec = cp.SelectionSpec()
    spec.footprint.reference = ref
    cmd = cp.FocusOnItem()
    cmd.focus_item.CopyFrom(spec)
    attempt("FocusOnItem(ref)", lambda: k._client.send(cmd, cp.SyncSelectionResponse))

    sync = cp.SyncSelection()
    sync.mode = cp.SSM_ITEMS_ONLY
    sync.context = cp.SSC_EXPLICIT
    sync.focus_item.CopyFrom(spec)
    sync.items.append(spec)
    attempt("SyncSelection(ref, explicit)", lambda: k._client.send(sync, cp.SyncSelectionResponse))

    out["selection_after"] = [str(getattr(i, "reference_field", None) and i.reference_field.text.value) for i in board.get_selection()]
    _ = ec
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
