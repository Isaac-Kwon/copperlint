"""Exploratory IPC checks (two clients, rule area, selection, save_as + drc, layer/UI calls).
Run inside the box: /opt/kipy/bin/python /opt/ipc_spike_probe.py"""

import os
import statistics
import subprocess
import time

from kipy import KiCad
from kipy.board_types import *
from kipy.geometry import PolygonWithHoles, PolyLine, PolyLineNode, Vector2
from kipy.proto.board import board_types_pb2 as p


def T(name, f):
    t = time.perf_counter()
    try:
        r = f()
        print(name, "OK", round((time.perf_counter() - t) * 1000, 1), "ms", str(r)[:90].replace("\n", " "))
        return r
    except Exception as e:
        print(
            name,
            type(e).__name__,
            round((time.perf_counter() - t) * 1000, 1),
            "ms",
            str(e)[:140].replace("\n", " "),
        )


A = KiCad(timeout_ms=5000)
B = KiCad(timeout_ms=5000)
a = A.get_board()
b = B.get_board()
print("--3 two clients")
fa = a.get_footprints()
x1, x2 = fa[1], fa[2]
o1, o2 = x1.position.x, x2.position.x
T("B get_footprints", lambda: len(b.get_footprints()))
ca = T("A begin", a.begin_commit)
x1.position = Vector2.from_xy(o1 + 2000000, x1.position.y)
T("A update in commit", lambda: a.update_items(x1))
cb = T("B begin while A open", b.begin_commit)
x2.position = Vector2.from_xy(o2 + 3000000, x2.position.y)
T("B update (A commit open)", lambda: b.update_items(x2))
if cb:
    T("B push", lambda: b.push_commit(cb, "B"))
T("A push", lambda: a.push_commit(ca, "A"))
now = {f.id.value: f.position.x for f in a.get_footprints()}
print("x1 delta", now[x1.id.value] - o1, "x2 delta", now[x2.id.value] - o2)
x1.position = Vector2.from_xy(o1, x1.position.y)
x2.position = Vector2.from_xy(o2, x2.position.y)
a.update_items([x1, x2])
print("--5 rule area")
z = Zone()
z.type = ZoneType.ZT_RULE_AREA
z.layers = [BoardLayer.BL_F_Cu]
z.name = "probe_area"
pl = PolyLine()
for x, y in [(100, 60), (120, 60), (120, 80), (100, 80)]:
    pl.append(PolyLineNode.from_xy(from_mm(x) if False else int(x * 1e6), int(y * 1e6)))
pl.closed = True
z.outline = PolygonWithHoles()
z.outline.outline = pl
ra = z.rule_area_settings
ra.placement_enabled = True
ra.placement_source_type = p.PlacementRuleSourceType.PRST_SHEET_NAME
ra.placement_source = "/"
c = T("create rule area", lambda: a.create_items(z))
zs = [q for q in a.get_zones() if q.is_rule_area()]
print(
    "rule areas",
    len(zs),
    [
        (
            q.name,
            q.rule_area_settings.placement_enabled,
            q.rule_area_settings.placement_source_type,
            q.rule_area_settings.placement_source,
            q.id.value,
        )
        for q in zs
    ],
)
print("--6 selection")
a.clear_selection()
T("add_to_selection", lambda: a.add_to_selection([x1, x2]))
s = T("get_selection", lambda: [i.id.value for i in a.get_selection()])
print("sel match", set(s or []) == {x1.id.value, x2.id.value})
ts = []
for _ in range(40):
    t = time.perf_counter()
    a.get_selection()
    ts.append((time.perf_counter() - t) * 1000)
    time.sleep(0.25)
print("get_selection x40 @4Hz: mean", round(statistics.mean(ts), 2), "max", round(max(ts), 2), "ms")
T("remove_from_selection", lambda: a.remove_from_selection(x1))
print(len(a.get_selection()))
a.clear_selection()
a.remove_items(c)
print("rule areas left", len([q for q in a.get_zones() if q.is_rule_area()]))
print("--7 save_as + drc")
os.makedirs("/tmp/copy", exist_ok=True)
T("save_as", lambda: a.save_as("/tmp/copy/copy.kicad_pcb", overwrite=True, include_project=True))
print(os.listdir("/tmp/copy"))
t = time.perf_counter()
r = subprocess.run(
    ["kicad-cli", "pcb", "drc", "--format", "json", "-o", "/tmp/copy/drc.json", "/tmp/copy/copy.kicad_pcb"],
    capture_output=True,
    text=True,
)
print(
    "drc rc",
    r.returncode,
    round(time.perf_counter() - t, 2),
    "s",
    r.stdout[-150:].strip(),
    r.stderr[-150:].strip(),
)
print("--9 layers/UI")
T("get_enabled_layers", lambda: len(a.get_enabled_layers()))
T("get_active_layer", lambda: BoardLayer.Name(a.get_active_layer()))
T("set_active_layer Cmts", lambda: a.set_active_layer(BoardLayer.BL_Cmts_User))
T("active after", lambda: BoardLayer.Name(a.get_active_layer()))
T("get_visible_layers", lambda: len(a.get_visible_layers()))
T("get_layer_name", lambda: a.get_layer_name(BoardLayer.BL_Cmts_User))
print([n for n in dir(a) if "dock" in n or "panel" in n or "window" in n or "zoom" in n or "view" in n])
print([n for n in dir(A) if not n.startswith("_")])
