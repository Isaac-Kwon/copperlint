"""Live bridge tests in the KiCad box: the real ``KipyBackend`` + ``Bridge`` + ``Session`` against KiCad.

The package source is copied into the container and run with the box's kipy interpreter (the IPC socket
is container-local). Each test restores the board through KiCad's own undo.
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest

pytestmark = pytest.mark.live

SRC = os.path.join(os.path.dirname(__file__), "..", "..", "src", "copperlint")

PRELUDE = """
import json, subprocess, threading, time
from copperlint.bridge.kicad_ipc.kipy_adapter import connect_kicad
from copperlint.bridge.kicad_ipc.port import *
from copperlint.session.transaction import Session, SessionLog
out = {}
def unlocked(bridge):
    return [p for p in bridge.placements() if not p.locked]
def by_id(bridge):
    return {p.uuid: p for p in bridge.placements()}
"""


@pytest.fixture(scope="module")
def box(kicad_box):  # type: ignore[no-untyped-def]
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    kicad_box.exec("sh", "-c", "rm -rf /tmp/cl && mkdir -p /tmp/cl")
    subprocess.run(
        ["docker", "cp", os.path.abspath(SRC), f"{kicad_box.name}:/tmp/cl/copperlint"],
        check=True,
        capture_output=True,
        env=env,
    )
    return kicad_box


def run(box, body: str, timeout: int = 120) -> dict:  # type: ignore[no-untyped-def]
    code = PRELUDE + body + "\nprint(json.dumps(out))\n"
    rc, stdout, stderr = box.exec(
        "env", "PYTHONPATH=/tmp/cl", "/opt/kipy/bin/python", "-c", code, timeout=timeout
    )
    assert rc == 0, stdout + stderr
    result = json.loads(stdout.strip().splitlines()[-1])
    print(json.dumps(result, indent=1))
    return result


def test_move_commit_is_one_undo_entry(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
bridge = connect_kicad()
out['state'] = bridge.connection_state().value
p, q = unlocked(bridge)[:2]
session = Session(bridge, SessionLog('/tmp/live-move.jsonl'), lambda s: 0)
tx = session.begin('live move')
r = tx.step(Step(transforms=(
    FootprintTransform(p.uuid, x=p.x + 1_000_000, rot=p.rot + 90_000),
    FootprintTransform(q.uuid, y=q.y - 2_000_000)), message='copperlint live move'))
out['moved'] = sorted(r.moved) == sorted([p.uuid, q.uuid])
outcome = tx.commit()
out['committed'] = outcome.committed
now = by_id(bridge)
out['dx'] = now[p.uuid].x - p.x
out['drot'] = (now[p.uuid].rot - p.rot) % 360000
out['dy_q'] = now[q.uuid].y - q.y
out['undo_ok'] = bridge.undo()
now = by_id(bridge)
out['undo_restores_both'] = now[p.uuid] == p and now[q.uuid] == q
bridge.redo()
out['redo_x'] = by_id(bridge)[p.uuid].x - p.x
bridge.undo()
out['restored'] = by_id(bridge)[p.uuid] == p and by_id(bridge)[q.uuid] == q
other = Side.BOTTOM if q.side == Side.TOP else Side.TOP
try:
    bridge.apply_step(Step(transforms=(FootprintTransform(q.uuid, side=other),)))
    out['flip'] = 'applied'
except Refused as e:
    out['flip'] = e.reason
out['q_unflipped'] = by_id(bridge)[q.uuid] == q
out['log'] = [e['event'] for e in SessionLog.read('/tmp/live-move.jsonl')]
""",
    )
    assert out["state"] == "connected"
    assert out["moved"] and out["committed"]
    assert out["dx"] == 1_000_000 and out["drot"] == 90_000 and out["dy_q"] == -2_000_000
    assert out["undo_ok"] and out["undo_restores_both"]
    assert out["redo_x"] == 1_000_000 and out["restored"]
    assert out["flip"] == "flip_unsupported" and out["q_unflipped"]
    assert out["log"][:4] == ["open", "begin", "step", "commit"]


def test_hard_rise_rolls_back_with_one_compensating_commit(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
bridge = connect_kicad()
bridge.set_overlay_layer('Cmts.User')
p = unlocked(bridge)[2]
start = by_id(bridge)
hard = lambda s: int(any(x.uuid == p.uuid and x.x != p.x for x in s.poses))
session = Session(bridge, SessionLog('/tmp/live-rollback.jsonl'), hard)
tx = session.begin('makes things worse')
tx.step(Step(transforms=(FootprintTransform(p.uuid, x=p.x + 3_000_000),),
             create=(OverlaySegment((p.x, p.y), (p.x + 3_000_000, p.y)),)))
outcome = tx.commit()
out['committed'] = outcome.committed
out['hard'] = [outcome.hard_before, outcome.hard_after]
out['exact'] = outcome.rollback.exact
out['back'] = by_id(bridge) == start
out['overlays_left'] = len(bridge.created_items())
bridge.undo()  # undoing the compensating commit brings the bad move back: it was a real KiCad commit
out['undo_of_rollback_x'] = by_id(bridge)[p.uuid].x - p.x
bridge.redo()
out['final_back'] = by_id(bridge) == start
""",
    )
    assert not out["committed"] and out["hard"] == [0, 1]
    assert out["exact"] and out["back"] and out["overlays_left"] == 0
    assert out["undo_of_rollback_x"] == 3_000_000 and out["final_back"]


def test_locked_footprint_is_never_moved(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
bridge = connect_kicad()
p = unlocked(bridge)[0]
r = bridge.apply_step(Step(transforms=(FootprintTransform(p.uuid, lock=True),), message='lock'))
out['locked'] = by_id(bridge)[p.uuid].locked
for t in (FootprintTransform(p.uuid, x=p.x + 1), FootprintTransform(p.uuid, lock=False),
          FootprintTransform(p.uuid, side=Side.BOTTOM if p.side == Side.TOP else Side.TOP)):
    try:
        bridge.apply_step(Step(transforms=(t,)))
        out.setdefault('refusals', []).append('applied')
    except Refused as e:
        out.setdefault('refusals', []).append(e.reason)
cur = by_id(bridge)[p.uuid]
out['unchanged'] = (cur.x, cur.y, cur.rot, cur.side, cur.locked) == (p.x, p.y, p.rot, p.side, True)
bridge.undo()
out['unlocked_by_undo'] = by_id(bridge)[p.uuid] == p
""",
    )
    assert out["locked"]
    assert out["refusals"] == ["locked", "locked", "locked"]
    assert out["unchanged"] and out["unlocked_by_undo"]


def test_overlays_on_an_enabled_user_layer_and_clear(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
from kipy.util.board_layer import canonical_name
bridge = connect_kicad()
enabled = bridge.enabled_layers()
out['cmts_enabled'] = 'Cmts.User' in enabled
for name in ('User.1', 'F.Cu', 'Edge.Cuts'):
    try:
        bridge.set_overlay_layer(name)
        out[name] = 'accepted'
    except Refused as e:
        out[name] = e.reason
out['user1_still_disabled'] = 'User.1' not in bridge.enabled_layers()
bridge.set_overlay_layer('Cmts.User')
board = bridge._backend._b()
shapes0, zones0 = len(board.get_shapes()), len(board.get_zones())
ps = bridge.placements()
cx = sorted(p.x for p in ps)[len(ps) // 2]
cy = sorted(p.y for p in ps)[len(ps) // 2]
mm = 1_000_000
sq = ((cx, cy), (cx + 5 * mm, cy), (cx + 5 * mm, cy + 5 * mm), (cx, cy + 5 * mm))
r = bridge.apply_step(Step(create=(
    OverlaySegment((cx, cy), (cx + 10 * mm, cy + 10 * mm), 200_000),
    OverlayPolygon(sq, 100_000, False),
    OverlayCircle((cx, cy), 3 * mm),
    RuleAreaSpec('copperlint:live-test', ('F.Cu',), sq, keepout_vias=True)), message='overlay test'))
ids = {c.uuid for c in r.created}
out['created'] = sorted([c.kind, list(c.layers), c.name] for c in r.created)
out['one_commit'] = r.committed
on_cmts = [s for s in board.get_shapes() if s.id.value in ids and canonical_name(s.layer) == 'Cmts.User']
out['shapes_on_cmts'] = len(on_cmts)
zones = [z for z in board.get_zones() if z.id.value in ids]
out['rule_area'] = [[z.name, z.is_rule_area(), z.rule_area_settings.keepout_vias] for z in zones]
foreign = [s.id.value for s in board.get_shapes() if s.id.value not in ids]
try:
    bridge.apply_step(Step(delete=tuple(foreign[:1])))
    out['foreign_delete'] = 'applied'
except Refused as e:
    out['foreign_delete'] = e.reason
c = bridge.clear_overlays()
out['cleared'] = sorted(c.deleted) == sorted(ids)
out['back_to_start'] = (len(board.get_shapes()), len(board.get_zones())) == (shapes0, zones0)
out['foreign_kept'] = all(any(s.id.value == f for s in board.get_shapes()) for f in foreign)
""",
    )
    assert out["cmts_enabled"]
    assert out["User.1"] == "layer_not_enabled" and out["user1_still_disabled"]
    assert out["F.Cu"] == "layer_not_allowed" and out["Edge.Cuts"] == "layer_not_allowed"
    assert out["one_commit"] and out["shapes_on_cmts"] == 3
    assert out["created"] == sorted(
        [["overlay", ["Cmts.User"], ""]] * 3 + [["rule_area", ["F.Cu"], "copperlint:live-test"]]
    )
    assert out["rule_area"] == [["copperlint:live-test", True, True]]
    assert out["foreign_delete"] == "not_created_by_copperlint"
    assert out["cleared"] and out["back_to_start"] and out["foreign_kept"]


def test_busy_during_a_modal_dialog_is_retried(box) -> None:  # type: ignore[no-untyped-def]
    out = run(
        box,
        """
def xdo(*args):
    return subprocess.run(['xdotool', *args], capture_output=True, text=True).stdout.strip()
def dialog():
    return xdo('search', '--name', 'Footprint Properties').split()
events1, events2 = [], []
bridge = connect_kicad(timeout_ms=5000, retry=RetryPolicy(0.05, 2.0, 0.5, 2.0), on_busy=events1.append)
p = unlocked(bridge)[0]
bridge.select([p.uuid])
xdo('mousemove', '700', '400', 'key', 'e')
for _ in range(50):
    if dialog():
        break
    time.sleep(0.2)
out['dialog_open'] = bool(dialog())
t0 = time.time()
try:
    bridge.apply_step(Step(transforms=(FootprintTransform(p.uuid, x=p.x + 500_000),)))
    out['first'] = 'applied'
except BusyTimeout:
    out['first'] = 'busy_timeout'
out['first_seconds'] = round(time.time() - t0, 2)
out['state'] = bridge.connection_state().value
out['text_while_busy'] = bridge.board_text().startswith('(kicad_pcb')
out['events1'] = [e.busy for e in events1]

def close():
    time.sleep(1.5)
    for wid in dialog():
        xdo('windowfocus', '--sync', wid)
        xdo('key', 'Escape')
threading.Thread(target=close, daemon=True).start()
bridge2 = connect_kicad(timeout_ms=5000, retry=RetryPolicy(0.05, 2.0, 0.5, 20.0), on_busy=events2.append)
r = bridge2.apply_step(Step(transforms=(FootprintTransform(p.uuid, x=p.x + 500_000),), message='after modal'))
out['second_committed'] = r.committed
out['events2'] = [e.busy for e in events2]
out['dialog_closed'] = not dialog()
out['moved'] = by_id(bridge2)[p.uuid].x - p.x
bridge2.undo()
out['restored'] = by_id(bridge2)[p.uuid] == p
""",
        timeout=180,
    )
    assert out["dialog_open"], out
    assert out["first"] == "busy_timeout" and out["first_seconds"] < 5
    assert out["state"] == "busy" and out["text_while_busy"]
    assert out["events1"] == [True]
    assert out["second_committed"] and out["events2"] == [True, False] and out["dialog_closed"]
    assert out["moved"] == 500_000 and out["restored"]
