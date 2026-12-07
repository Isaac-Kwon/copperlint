"""Probe: can a footprint side change (flip) be made undoable together with a move? Run in the box.

    /opt/kipy/bin/python flip_undo.py

Each scenario starts from the board's original state, performs API calls, then calls the KiCad undo action
repeatedly and records the pose / layer after every undo until the original state is back. Prints JSON:
per scenario the state after the calls and after each undo, plus the number of undo steps needed.
"""

import json
import time

from kipy import KiCad
from kipy.board_types import BoardLayer
from kipy.geometry import Vector2
from kipy.util.units import from_mm, to_mm

LAYER_NAMES = {BoardLayer.BL_F_Cu: "F.Cu", BoardLayer.BL_B_Cu: "B.Cu"}


def state(board, uid):
    for f in board.get_footprints():
        if f.id.value == uid:
            return (
                LAYER_NAMES.get(f.layer, str(f.layer)),
                round(to_mm(f.position.x), 3),
                round(to_mm(f.position.y), 3),
                round(f.orientation.degrees, 2),
            )
    return None


def fp_of(board, uid):
    return next(f for f in board.get_footprints() if f.id.value == uid)


def move(board, uid, dx_mm):
    f = fp_of(board, uid)
    f.position = Vector2.from_xy(f.position.x + from_mm(dx_mm), f.position.y)
    board.update_items([f])


def run_scenario(k, board, uid, name, body):
    base = state(board, uid)
    rec = {"base": base, "steps": []}
    try:
        body(k, board, uid)
        rec["error"] = None
    except Exception as e:  # noqa: BLE001
        rec["error"] = f"{type(e).__name__}: {e}"
    time.sleep(0.3)
    rec["after_calls"] = state(board, uid)
    for i in range(1, 6):
        if state(board, uid) == base:
            break
        k.run_action("common.Interactive.undo")
        time.sleep(0.4)
        rec["steps"].append({"after_undo": i, "state": state(board, uid)})
    rec["undo_steps_to_original"] = len(rec["steps"]) if state(board, uid) == base else None
    rec["restored"] = state(board, uid) == base
    return name, rec


def main():
    k = KiCad(timeout_ms=20000)
    board = k.get_board()
    cand = [f for f in board.get_footprints() if f.layer == BoardLayer.BL_F_Cu and not f.locked]
    target = next(f for f in cand if f.reference_field.text.value.startswith("R"))
    uid = target.id.value
    out = {"ref": target.reference_field.text.value, "scenarios": {}}

    def s1(k, b, u):
        c = b.begin_commit()
        b.flip_items([fp_of(b, u)])
        b.push_commit(c, "flip only")

    def s2(k, b, u):
        c = b.begin_commit()
        move(b, u, 2)
        b.flip_items([fp_of(b, u)])
        b.push_commit(c, "move then flip")

    def s2b(k, b, u):
        c = b.begin_commit()
        b.flip_items([fp_of(b, u)])
        move(b, u, 2)
        b.push_commit(c, "flip then move")

    def s3(k, b, u):
        b.flip_items([fp_of(b, u)])

    def s4(k, b, u):
        c = b.begin_commit()
        move(b, u, 2)
        b.push_commit(c, "move")
        b.flip_items([fp_of(b, u)])

    def s5(k, b, u):
        b.clear_selection()
        b.add_to_selection([fp_of(b, u)])
        k.run_action("pcbnew.InteractiveEdit.flip")
        time.sleep(0.5)
        b.clear_selection()

    def s6(k, b, u):
        c = b.begin_commit()
        move(b, u, 2)
        b.push_commit(c, "move")
        s5(k, b, u)

    def s7(k, b, u):
        c = b.begin_commit()
        move(b, u, 2)
        b.clear_selection()
        b.add_to_selection([fp_of(b, u)])
        k.run_action("pcbnew.InteractiveEdit.flip")
        time.sleep(0.5)
        b.push_commit(c, "move + gui flip inside commit")

    def s8(k, b, u):
        c = b.begin_commit()
        b.flip_items_by_id([target.id])
        b.push_commit(c, "flip by id")

    for name, body in [
        ("S1 commit{flip}", s1),
        ("S2 commit{update(move), flip}", s2),
        ("S2b commit{flip, update(move)}", s2b),
        ("S3 flip without commit", s3),
        ("S4 commit{move}; flip without commit", s4),
        ("S5 select + run_action pcbnew.InteractiveEdit.flip", s5),
        ("S6 commit{move}; select + run_action flip", s6),
        ("S7 commit{move + run_action flip}", s7),
        ("S8 commit{flip_items_by_id}", s8),
    ]:
        n, rec = run_scenario(k, board, uid, name, body)
        out["scenarios"][n] = rec
        # make sure we are back at the original pose / side for the next scenario
        for _ in range(4):
            if rec["restored"]:
                break
            k.run_action("common.Interactive.undo")
            time.sleep(0.4)
            rec["restored"] = state(board, uid) == rec["base"]
        if not rec["restored"]:  # hard reset so the next scenario starts from the original board
            rec["needed_manual_reset"] = True
            cur = fp_of(board, uid)
            if LAYER_NAMES.get(cur.layer) != rec["base"][0]:
                board.flip_items([cur])
            cur = fp_of(board, uid)
            cur.position = Vector2.from_xy(from_mm(rec["base"][1]), from_mm(rec["base"][2]))
            board.update_items([cur])
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
