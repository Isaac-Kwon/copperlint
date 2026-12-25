import assert from "node:assert/strict";
import { test } from "node:test";
import { varCell, varFailedJob, varRouteLine, varBoxes, varHeatTiles, varKeyAction, varRefusal, varSort, varStale, varStep, varViewBox } from "../../src/copperlint/dashboard/static/pure.js";

const rows = [
  { id: "c", rank: 3, label: "C", hard: 0, route: null },
  { id: "a", rank: 1, label: "A", hard: 2, route: { completion: 0.9, vias: 4, open: 1 } },
  { id: "b", rank: 2, label: "B", hard: 0, route: { completion: 1, vias: 2, open: 0 } },
];

test("sort puts empty cells last and ties on rank", () => {
  assert.deepEqual(varSort(rows, "completion", -1).map((r) => r.id), ["b", "a", "c"]);
  assert.deepEqual(varSort(rows, "hard", 1).map((r) => r.id), ["b", "c", "a"]);
  assert.deepEqual(varSort(rows).map((r) => r.id), ["a", "b", "c"]);
});

test("keys: plain keys only, digits jump, Enter previews", () => {
  assert.deepEqual(varKeyAction({ key: "j" }), { act: "step", by: 1 });
  assert.deepEqual(varKeyAction({ key: "3" }), { act: "jump", at: 2 });
  assert.equal(varKeyAction({ key: "c", ctrlKey: true }), null);
  assert.equal(varKeyAction({ key: "t" }, true), null);
  assert.equal(varKeyAction({ key: "Enter" }).act, "preview");
  assert.equal(varKeyAction({ key: "q" }), null);
  assert.equal(varStep(-1, 3, 1), 1);
  assert.equal(varStep(2, 3, 1), 2);
});

test("boxes centre a moved part on its pose and a quarter turn swaps its sides", () => {
  const fps = [{ id: "u1", ref: "U1", bbox_mm: [0, 0, 4, 2] }, { id: "r1", ref: "R1", bbox_mm: [10, 10, 11, 11] }];
  const b = varBoxes(fps, [{ id: "u1", pose: [20, 20, 90] }]);
  assert.deepEqual(b[0].box, [19, 18, 21, 22]);
  assert.equal(b[0].moved, true);
  assert.equal(b[1].moved, false);
  assert.deepEqual(varViewBox(b, null, 0).slice(2), [11, 12]); // x 10..21, y 10..22
});

test("heat tiles by level; stale; refusal", () => {
  const route = { rudy: { tile_mm: 2, grid: [2, 1], origin_mm: [1, 1], util_permille: [400, 1200] } };
  assert.deepEqual(varHeatTiles(route), [{ x: 3, y: 1, w: 2, level: 3, util: 1200 }]);
  assert.equal(varStale({ body: { stale: false, base: { state_hash: "x" } } }, "y"), true);
  const r = varRefusal({ code: "would_raise_hard", details: { hard_before: 1, hard_after: 3, new_hard: ["R-1"] } });
  assert.equal(r.hardAfter, 3);
  assert.deepEqual(r.found, ["R-1"]);
});

const forcedItem = (net, connections, magnitude_nm = 1500000) => ({ net, rule: "TIMING-LEN", finding: `TIMING-LEN:${net}`, magnitude_nm, rise_nm: magnitude_nm, connections, refs: [] });

test("route line: force-closed from the full document and from the row", () => {
  const items = [forcedItem("CLK", 2), forcedItem("CLK", 2, 0), forcedItem(null, 0)];
  const full = varRouteLine({ route: { force_closed: 7 } }, { full: { completion: 1, vias: [], open: [], force_closed: items, force_closed_more: 4 } });
  assert.equal(full.forced, 3 + 4); // entries, not connections: three kept and four more
  assert.deepEqual(full.forcedItems, items);
  assert.equal(full.forcedMore, 4);
  const row = varRouteLine({ route: { completion: 1, vias: 0, open: 0, force_closed: 3 } }, null);
  assert.deepEqual([row.forced, row.forcedItems], [3, []]);
  assert.equal(varRouteLine({}, { coarse: { open: 2 } }).forced, 0);
  assert.equal(varRouteLine({ route: { force_closed: 2 } }, { full: { completion: 1, vias: [], open: [], force_closed: [] } }).forced, 2);
});

test("a failed candidate has no numbers and sorts after the finished ones", () => {
  const failed = { id: "f", rank: 1, label: "F", status: "failed", hard: 0, soft: 0, moved: 0, coarse_open: 0, error: "stopped" };
  const ok = { id: "o", rank: 2, label: "O", status: "ready", hard: 3, soft: 1, moved: 2, coarse_open: 1 };
  assert.equal(varCell(failed, "hard"), null);
  assert.equal(varCell(failed, "label"), "F");
  assert.equal(varCell(ok, "hard"), 3);
  assert.deepEqual(varSort([failed, ok], "hard", 1).map((r) => r.id), ["o", "f"]);
});

test("a failed job and a route note say why", () => {
  assert.equal(varFailedJob({ body: {} }), null);
  const f = varFailedJob({ body: { failed_job: { what: "route", code: "route_failed", message: "refused", details: { reason: "no path", parts: { held: ["R1"] } } } } });
  assert.deepEqual(f, { what: "route", code: "route_failed", message: "refused", reason: "no path", parts: ["R1"] });
  assert.deepEqual(varFailedJob({ body: { failed_job: { code: "copper_held", message: "m", details: { kept: [{ cluster: "c1", reason: "copper" }] } } } }).parts, ["c1"]);
  assert.equal(varRouteLine({}, { coarse: { open: 2 }, full: null, full_note: "KiCad was busy" }).note, "KiCad was busy");
  assert.equal(varRouteLine({}, { coarse: { open: 2 } }).note, "");
});
