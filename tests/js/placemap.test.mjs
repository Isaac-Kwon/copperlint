import assert from "node:assert/strict";
import { test } from "node:test";
import { MAP_PALETTE, mapCellBox, mapCellCentre, mapCells, mapColour, mapDecodeRows, mapLegend, mapStale, mapUnavailable, mapValid } from "../../src/copperlint/dashboard/static/pure.js";

test("palette is the nine ColorBrewer steps, index 4 unfilled", () => {
  assert.equal(MAP_PALETTE.length, 9);
  assert.deepEqual([...MAP_PALETTE], ["#2166ac", "#4393c3", "#92c5de", "#d1e5f0", "", "#fee0b6", "#fdb863", "#e08214", "#b35806"]);
});

test("mapColour bands, symmetry and the no-change cases", () => {
  assert.equal(mapColour(0, 100), 4);
  assert.equal(mapColour(50, 0), 4);
  assert.equal(mapColour(1, 64), 5);
  assert.equal(mapColour(4, 64), 6);
  assert.equal(mapColour(16, 64), 7);
  assert.equal(mapColour(17, 64), 8);
  assert.equal(mapColour(1000, 64), 8);
  for (const ds of [1, 3, 9, 40, 500]) assert.equal(mapColour(-ds, 64), 8 - mapColour(ds, 64));
});

test("row characters decode to state and colour", () => {
  const d = mapDecodeRows(["0a", "xX", "+. "]);
  assert.equal(d.nx, 3);
  assert.deepEqual(d.state, [2, 3, 1, 2, 3, 1, 2, 0, 1]);
  assert.deepEqual(d.colour.slice(0, 2), [0, 0]);
  assert.deepEqual(d.up, [false, false, false, true, true, false, false, false, false]);
  assert.equal(d.down[6], true);
});

const view = { nx: 2, ny: 1, i0: -1, j0: 3, pitch_nm: 500000, state: [3, 2], colour: [0, 5], dc: [0, 0], dm: [0, 0], ds: [-5, 2], dh: [0, 0], hard_down: [], here: null, clip: 5, exact: [[0, [["PROX", -5]]]], not_repriced: ["B", "A"], state_hash: "h", draft_hash: "" };

test("cell box is on the picture grid, in mm, with no rounding of the centre", () => {
  assert.deepEqual(mapCellBox(view, 0, 0), [-0.75, 1.25, -0.25, 1.75]);
  assert.deepEqual(mapCellCentre(view, 1, 0), [0, 1500000]);
  assert.equal(mapValid(view), true);
  assert.equal(mapCells(view)[0].why[0][0], "PROX");
});

test("legend counts, sorted copper note and stale detection", () => {
  const l = mapLegend(view);
  assert.deepEqual(l.counts, { exact: 1, predicted: 1, hard: 0, none: 0, off: 0 });
  assert.deepEqual(l.notRepriced, ["A", "B"]);
  assert.equal(l.clipText, "0.000005");
  assert.equal(mapStale(view, "h", ""), false);
  assert.equal(mapStale(view, "g", ""), true);
  assert.equal(mapStale(view, "h", "d"), true);
});

test("404 and 501 mean the daemon has no map", () => {
  assert.equal(mapUnavailable(404), true);
  assert.equal(mapUnavailable(501), true);
  assert.equal(mapUnavailable(409), false);
});
