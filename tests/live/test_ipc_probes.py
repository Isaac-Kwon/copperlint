"""Live checks of KiCad 10.0.8 IPC behaviour the daemon relies on, run in the KiCad box.

Each test copies a probe script from ``bench/spikes/ipc`` into the container and runs it with the box's kipy
interpreter. Tests leave the board as they found it (they undo what they change).
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any

import pytest

pytestmark = pytest.mark.live

PROBES = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "bench", "spikes", "ipc"))
PY = "/opt/kipy/bin/python"


@pytest.fixture(scope="module")
def box(kicad_box):  # type: ignore[no-untyped-def]
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    kicad_box.exec("sh", "-c", "rm -rf /tmp/probes && mkdir -p /tmp/probes")
    subprocess.run(
        ["docker", "cp", PROBES + os.sep + ".", f"{kicad_box.name}:/tmp/probes"],
        check=True,
        capture_output=True,
        env=env,
    )
    return kicad_box


def run_probe(box, script: str, *args: str, env: dict[str, str] | None = None, timeout: int = 240) -> Any:  # type: ignore[no-untyped-def]
    cmd = ["env", *(f"{k}={v}" for k, v in (env or {}).items()), PY, f"/tmp/probes/{script}", *args]
    rc, out, err = box.exec(*cmd, timeout=timeout)
    assert rc == 0, out + err
    return json.loads(out)


def test_zoom_to_selection_changes_the_view(box) -> None:  # type: ignore[no-untyped-def]
    res = run_probe(box, "lp1_zoom.py")["tests"]
    fit = res["run_action common.Control.zoomFitSelection"]
    assert "RAS_OK" in fit["result"] and fit["pixels_changed"] > 10_000
    assert "RAS_OK" in res["run_action common.Control.centerSelection"]["result"]
    assert res["run_action common.Control.zoomFitScreen"]["pixels_changed"] == 0
    assert "RAS_INVALID" in res["run_action pcbnew.Control.zoomFitSelection"]["result"]
    assert "RAS_INVALID" in res["run_action common.Control.nonexistentAction"]["result"]
    # the cross-probe commands exist in the protocol but KiCad 10.0.8 has no handler for them
    assert "no handler" in res["FocusOnItem(ref)"]["error"]
    assert "no handler" in res["SyncSelection(ref, explicit)"]["error"]
    # no dialog opened by any candidate
    assert all(len(t["windows"]) == 1 for t in res.values())


def test_token_is_not_required_but_a_wrong_one_is_rejected(box) -> None:  # type: ignore[no-untyped-def]
    res = run_probe(box, "lp2_token.py")
    assert res[0]["ok"] and res[0]["footprints"] > 0
    assert "kicad_token did not match" in res[1]["error"]


def test_reads_of_items_are_busy_during_an_interactive_move(box) -> None:  # type: ignore[no-untyped-def]
    res = run_probe(box, "lp4_drag.py")
    during = res["during_move_hotkey"]
    assert "busy" in during["get_footprints"]["error"]
    assert during["get_selection"]["n"] == 1 and during["get_as_string"]["chars"] > 100_000
    assert during["ping"]["error"] is None
    assert "busy" in res["during_mouse_drag"]["get_footprints"]["error"]
    assert res["after_escape"]["get_footprints"]["pos_mm"] == res["start_mm"]
    poses = run_probe(box, "lp4_drag.py", env={"LP4_POSES": "1"})
    # selection and board text show the in-flight pose, not the pre-drop one
    assert poses["selection_pos_mm"][0] != list(poses["original_mm"])
    assert [float(v) for v in poses["board_string_at"]] == poses["selection_pos_mm"][0]


def test_change_signals_and_poll_cost(box) -> None:  # type: ignore[no-untyped-def]
    res = run_probe(box, "poll_cost.py")
    sig = res["change_signals"]
    assert sig["selection_only_changes"] == []
    assert set(sig["move_1mm_changes"]) == {"poses", "bbox", "text"}
    assert "poses" in sig["rotate_180_changes"] and "text" in sig["rotate_180_changes"]
    # footprints come back in a different order after an undo: signatures must not depend on order
    assert sig["undo_restores"] == [] and sig["after_second_undo_changed"] == []
    t = res["timings"]
    assert t["get_item_bounding_box(all fp)"]["median_ms"] < t["get_footprints"]["median_ms"]


def test_flip_cannot_share_one_undo_step_with_a_move(box) -> None:  # type: ignore[no-untyped-def]
    sc = run_probe(box, "flip_undo.py")["scenarios"]
    # flip then update inside one commit: two undo entries (the flip is not part of the commit)
    assert sc["S2b commit{flip, update(move)}"]["undo_steps_to_original"] == 2
    # update then flip inside one commit: the flip is lost at push and undo never restores the side
    bad = sc["S2 commit{update(move), flip}"]
    assert bad["after_calls"][0] == bad["base"][0] and not bad["restored"]
    # a standalone flip (API or the editor's own action) is exactly one undo entry
    assert sc["S3 flip without commit"]["undo_steps_to_original"] == 1
    assert sc["S5 select + run_action pcbnew.InteractiveEdit.flip"]["undo_steps_to_original"] == 1
    # a commit then a flip: two entries
    assert sc["S4 commit{move}; flip without commit"]["undo_steps_to_original"] == 2
    assert sc["S6 commit{move}; select + run_action flip"]["undo_steps_to_original"] == 2


def _dismiss_wizard(box) -> None:  # type: ignore[no-untyped-def]
    env = "DISPLAY=:99"
    deadline = time.time() + 60
    while time.time() < deadline:
        rc, out, _ = box.exec("env", env, "xdotool", "search", "--name", "KiCad Setup")
        if rc == 0 and out.split():
            wid = out.split()[0]
            box.exec("env", env, "xdotool", "windowfocus", wid)
            box.exec("env", env, "xdotool", "key", "Escape")
            for _ in range(20):
                rc, out, _ = box.exec("env", env, "xdotool", "search", "--name", "Confirmation")
                if out.split():
                    box.exec("env", env, "xdotool", "windowfocus", "--sync", out.split()[0])
                    box.exec("env", env, "xdotool", "key", "Return")
                    return
                time.sleep(0.5)
        time.sleep(0.5)


def test_second_instance_gets_a_pid_suffixed_socket(box) -> None:  # type: ignore[no-untyped-def]
    box.exec("sh", "-c", "mkdir -p /tmp/work2 && cp -r /tmp/work/. /tmp/work2/ && rm -f /tmp/work2/*.lck")
    box.exec(
        "sh", "-c", "(DISPLAY=:99 nohup pcbnew /tmp/work2/pic_programmer.kicad_pcb >/tmp/pcbnew2.log 2>&1 &)"
    )
    _dismiss_wizard(box)
    found: list[dict[str, Any]] = []
    for _ in range(40):
        rc, out, _ = box.exec(PY, "/tmp/probes/lp2_discover_linux.py")
        found = json.loads(out) if rc == 0 else []
        if len(found) >= 2 and all("version" in f for f in found):
            break
        time.sleep(1)
    by_socket = {f["socket"]: f for f in found}
    for f in found:  # stop the extra editor again so later tests drive the first one
        if f["pid_in_name"]:
            box.exec("kill", str(f["pid_in_name"]))
            box.exec("rm", "-f", f["socket"])
    assert "/tmp/kicad/api.sock" in by_socket
    suffixed = [s for s in by_socket if s != "/tmp/kicad/api.sock"]
    assert len(suffixed) == 1 and suffixed[0].startswith("/tmp/kicad/api-") and suffixed[0].endswith(".sock")
    assert by_socket[suffixed[0]]["pid_in_name"] and by_socket[suffixed[0]]["project"] == "/tmp/work2"
    assert by_socket["/tmp/kicad/api.sock"]["project"] == "/tmp/work"
    assert all("kicad_token did not match" in f["wrong_token"] for f in found)
    # the first instance keeps answering the default (token-less) client
    assert run_probe(box, "lp2_token.py")[0]["ok"]
