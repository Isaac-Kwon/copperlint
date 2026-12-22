import assert from "node:assert/strict";
import { test } from "node:test";
import { varBoxes, varHeatTiles, varKeyAction, varRefusal, varSort, varStale, varStep, varViewBox } from "../../src/copperlint/dashboard/static/pure.js";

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
  assert.deepEqual(varViewBox(b, null, 0).slice(2), [12, 12]);
});

test("heat tiles by level; stale; refusal", () => {
  const route = { rudy: { tile_mm: 2, grid: [2, 1], origin_mm: [1, 1], util_permille: [400, 1200] } };
  assert.deepEqual(varHeatTiles(route), [{ x: 3, y: 1, w: 2, level: 3, util: 1200 }]);
  assert.equal(varStale({ body: { stale: false, base: { state_hash: "x" } } }, "y"), true);
  const r = varRefusal({ code: "would_raise_hard", details: { hard_before: 1, hard_after: 3, new_hard: ["R-1"] } });
  assert.equal(r.hardAfter, 3);
  assert.deepEqual(r.found, ["R-1"]);
});
