"""Live board sessions in the KiCad box: the daemon's ``BoardSession`` over the real ``KipyBackend``.

The package (with its schemas) is copied into the container and run with the box's kipy interpreter;
numpy and pyyaml are installed into a side folder when the image predates them. Each test leaves the
board as it found it (KiCad undo, or no committed change).
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest

pytestmark = pytest.mark.live

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEPS = "/tmp/pydeps"

PRELUDE = """
import json, time, threading
from pathlib import Path
from copperlint.bridge.kicad_ipc.kipy_adapter import KipyBackend
from copperlint.daemon.board import BoardOptions, BoardSession
from copperlint.daemon.jobs import JobRegistry
from copperlint.session.transaction import SessionLog
out = {}
events = []
lock = threading.Lock()
def emit(t, d):
    with lock:
        events.append((t, d))
def of(t):
    with lock:
        return [d for k, d in events if k == t]
def wait(pred, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    return None
OPTS = BoardOptions(poll_min_s=0.2, poll_max_s=1.0, debounce_s=0.3, file_poll_s=1.0)
def open_session():
    return BoardSession("live1", "live", emit=emit, data_dir=Path("/tmp/cl-data"),
                        tmp_dir=Path("/tmp/cl-run/tmp"),
                        options=OPTS, backend_factory=lambda: KipyBackend(), job_registry=JobRegistry())
def nudge(ref):
    return [{"tool": "nudge", "args": {"ref": ref, "dx_mm": 0.5, "dy_mm": 0}}]
def free_ref(s):
    return next(c["ref"] for c in s.components() if not c["locked"] and not c["held"])
"""


@pytest.fixture(scope="module")
def box(kicad_box):  # type: ignore[no-untyped-def]
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    kicad_box.exec(
        "sh", "-c", "rm -rf /tmp/cl /tmp/cl-data /tmp/cl-run && mkdir -p /tmp/cl/src /tmp/cl-run/tmp"
    )
    for src, dest in (("src/copperlint", "/tmp/cl/src/copperlint"), ("schemas", "/tmp/cl/schemas")):
        subprocess.run(
            ["docker", "cp", os.path.join(REPO, src), f"{kicad_box.name}:{dest}"],
            check=True,
            capture_output=True,
            env=env,
        )
    rc, _out, _err = kicad_box.python("import numpy, yaml")
    if rc != 0:
        rc, so, se = kicad_box.exec(
            "/opt/kipy/bin/pip", "install", "-q", "--target", DEPS, "numpy", "pyyaml", timeout=300
        )
        if rc != 0:
            pytest.skip(f"numpy / pyyaml not installable in the box: {so}{se}")
    return kicad_box


def run(box, body: str, timeout: int = 300) -> dict:  # type: ignore[no-untyped-def]
    code = PRELUDE + body + "\nprint(json.dumps(out))\n"
    rc, stdout, stderr = box.exec(
        "env", f"PYTHONPATH=/tmp/cl/src:{DEPS}", "/opt/kipy/bin/python", "-c", code, timeout=timeout
    )
    assert rc == 0, stdout + stderr
    result = json.loads(stdout.strip().splitlines()[-1])
    print(json.dumps(result, indent=1))
    return result


def test_live_report_equals_lint_of_a_kicad_saved_copy(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
from copperlint.pipeline import lint_board
s = open_session()
try:
    out["mode"] = s.info()["mode"]
    out["connection"] = s.info()["connection"]
    copy = "/tmp/cl-run/copy/board.kicad_pcb"
    Path(copy).parent.mkdir(parents=True, exist_ok=True)
    s._call(lambda: s._bridge.save_copy(copy))
    a = json.dumps(s.report()["body"], sort_keys=True)
    b = json.dumps(lint_board(Path(copy)).report["body"], sort_keys=True)
    out["equal"] = a == b
    out["footprints"] = s.info()["board"]["footprints"]
finally:
    s.close()
""",
    )
    assert out["mode"] == "live" and out["connection"] == "connected"
    assert out["footprints"] > 0
    assert out["equal"]


def test_agent_step_is_one_undo_entry_and_undo_is_detected(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
s = open_session()
try:
    ref = free_ref(s)
    before = s.info()["state_hash"]
    r = s.apply(nudge(ref), "live nudge", before, False,
                "agent:live")
    out["committed"] = r["committed"]
    out["prediction_matched"] = r["prediction_matched"]
    out["moved"] = r["step"]["moved_refs"]
    out["after_differs"] = s.info()["state_hash"] != before
    if r["committed"]:
        k = KipyBackend()
        k.run_action("common.Interactive.undo")
        out["revert"] = bool(wait(lambda: of("revert_detected")))
        out["restored"] = bool(wait(lambda: s.info()["state_hash"] == before))
        try:
            s.apply(nudge(ref), None, None, False, "agent:live")
            out["notice"] = None
        except Exception as e:
            out["notice"] = getattr(e, "code", str(e))
        if out["notice"] is None:
            k.run_action("common.Interactive.undo")
finally:
    s.close()
""",
    )
    if not out["committed"]:
        pytest.skip("the nudge raised HARD on this board and was rolled back")
    assert out["prediction_matched"] and out["after_differs"]
    assert out["revert"] and out["restored"]
    assert out["notice"] == "revert_detected"


def test_user_move_in_kicad_becomes_a_hold(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.port import FootprintTransform, Step
s = open_session()
try:
    ref = free_ref(s)
    uuid = next(fp.fp_uuid for fp in s._static.footprints if fp.ref == ref)
    other = Bridge(KipyBackend())  # a second client standing in for the user
    p = next(p for p in other.placements() if p.uuid == uuid)
    other.apply_step(Step(transforms=(FootprintTransform(uuid, x=p.x + 1_000_000),), message="user move"))
    got = wait(lambda: of("user_changes"))
    out["moved_refs"] = got[0]["moved_refs"] if got else None
    out["held"] = bool(wait(lambda: next(c for c in s.components() if c["ref"] == ref)["held"]))
    try:
        s.apply(nudge(ref), None, None, False, "agent:live")
        out["agent"] = "applied"
    except Exception as e:
        out["agent"] = getattr(e, "code", str(e))
    other.undo()
finally:
    s.close()
""",
    )
    assert out["moved_refs"] and out["held"]
    assert out["agent"] == "held"


def test_writer_matches_kicad_for_moved_and_rotated_footprints(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
from copperlint.bridge.kicad_ipc.bridge import Bridge
from copperlint.bridge.kicad_ipc.port import FootprintTransform, Step
from copperlint.io.kicad_file.reader import parse_board
from copperlint.io.kicad_file.writer import apply_poses, file_poses
b = Bridge(KipyBackend())
Path("/tmp/cl-run/w").mkdir(parents=True, exist_ok=True)
b.save_copy("/tmp/cl-run/w/before.kicad_pcb")
before = Path("/tmp/cl-run/w/before.kicad_pcb").read_text(encoding="utf-8")
free = [p for p in b.placements() if not p.locked][:4]
rots = (90_000, 180_000, 270_000, 45_000)
b.apply_step(Step(transforms=tuple(
    FootprintTransform(p.uuid, x=p.x + 1_234_000, y=p.y - 567_000, rot=(p.rot + r) % 360_000)
    for p, r in zip(free, rots)), message="writer check"))
b.save_copy("/tmp/cl-run/w/after.kicad_pcb")
b.undo()
after = Path("/tmp/cl-run/w/after.kicad_pcb").read_text(encoding="utf-8")
poses = file_poses(after)
mine = apply_poses(before, {p.uuid: poses[p.uuid] for p in free})
ra, rb = parse_board(after), parse_board(mine)
def geometry(static):
    # KiCad reorders footprint graphics on save: compare pads and courtyard vertices as sorted sets
    return {fp.fp_uuid: (sorted((p.number, p.at, p.angle, p.size) for p in fp.pads),
                         sorted(tuple(int(v) for v in pt) for poly in fp.courtyard_mount for pt in poly.pts))
            for fp in static.footprints}
def close(ga, gb):  # KiCad's own float round trip leaves up to a few nm on rotated courtyards
    for u in ga:
        (pa, ca), (pb, cb) = ga[u], gb[u]
        if pa != pb or len(ca) != len(cb):
            return False
        if any(abs(x - y) > 2 or abs(v - w) > 2 for (x, v), (y, w) in zip(ca, cb)):
            return False
    return True
out["static_equal"] = close(geometry(ra.static), geometry(rb.static)) and ra.static.origin == rb.static.origin
out["poses_equal"] = all(
    (int(ra.placement.x[i]), int(ra.placement.y[i]), int(ra.placement.rot[i]))
    == (int(rb.placement.x[i]), int(rb.placement.y[i]), int(rb.placement.rot[i]))
    for i in range(ra.placement.n))
fp_k = {u: p for u, p in file_poses(after).items()}
fp_m = {u: p for u, p in file_poses(mine).items()}
out["file_poses_equal"] = fp_k == fp_m
# texts of the moved footprints: angle tokens as KiCad wrote them
import re
def angles(text, uuid):
    i = text.index(f'(uuid "{uuid}")')
    start = text.rfind("(footprint ", 0, i)
    end = text.find("\\n\\t(footprint ", i)
    block = text[start:end if end > 0 else len(text)]
    return re.findall(r"\\(at [-0-9.]+ [-0-9.]+(?: ([-0-9.]+))?\\)", block)
out["angles_equal"] = all(angles(after, p.uuid) == angles(mine, p.uuid) for p in free)
out["angle_diffs"] = [(p.uuid, angles(after, p.uuid), angles(mine, p.uuid)) for p in free
                      if angles(after, p.uuid) != angles(mine, p.uuid)]
""",
    )
    assert out["static_equal"] and out["poses_equal"] and out["file_poses_equal"]
    assert out["angles_equal"], out["angle_diffs"]
