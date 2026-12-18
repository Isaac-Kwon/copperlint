import assert from "node:assert/strict";
import { test } from "node:test";
import {
  askPersonOp, asmTree, floorGhosts, pictureDeltaMm, regionDragOp, regionFields, regionFieldsOp, regionIsRect, slackFromDrag, slackHalo,
} from "../../src/copperlint/dashboard/static/pure.js";

const meta = (mirror = false) => ({ frame: { view_box: [0, 0, 100, 80], origin_mm: [0, 0], mirror }, footprints: [] });
const rect = { kind: "region", id: "rg-1", domain: "analog", points_mm: [[10, 10], [30, 10], [30, 20], [10, 20]] };
const body = [[40, 40], [50, 40], [50, 46], [40, 46]];

test("floor ghosts: one per candidate, numbered, centred on at, the body's size", () => {
  const g = floorGhosts(meta(), body, [{ i: 0, at_mm: [20, 20], rot_deg: 90, new_hard: 0 }, { i: 1, at_mm: [60, 30], rot_deg: 0, new_hard: 2 }], 200, 1);
  assert.deepEqual(g.map((x) => x.i), [0, 1]);
  assert.equal(g[0].box.width, 20);
  assert.equal(g[0].box.height, 12);
  assert.equal(g[0].box.left, 30);
  assert.equal(g[0].box.top, 34);
  assert.equal(g[1].chosen, true);
  assert.equal(g[1].bad, true);
  assert.deepEqual(floorGhosts(meta(), null, [{ i: 0, at_mm: [1, 1] }], 100), []);
});

test("region move snaps to 0.1 mm and keeps the shape and domain", () => {
  const op = regionDragOp(rect, "move", 1.234, -0.26, "sha256:x");
  assert.equal(op.expected_plan_hash, "sha256:x");
  const r = op.ops[0];
  assert.equal(r.op, "set_region");
  assert.equal(r.region.domain, "analog");
  assert.deepEqual(r.region.polygon_mm[0], [11.2, 9.7]);
  assert.deepEqual(r.region.polygon_mm[2], [31.2, 19.7]);
  assert.deepEqual(regionDragOp(rect, "move", 0, 0, null), regionDragOp(rect, "move", 0.04, 0.04, null));
});

test("region corners reshape a rectangle and keep a minimum size", () => {
  const se = regionDragOp(rect, "se", 5.04, 2, null).ops[0].region.polygon_mm;
  assert.deepEqual(se, [[10, 10], [35, 10], [35, 22], [10, 22]]);
  const tiny = regionDragOp(rect, "nw", 50, 50, null).ops[0].region.polygon_mm;
  assert.deepEqual(tiny[0], [29.5, 19.5]);
  const tri = { id: "rg-2", points_mm: [[0, 0], [10, 0], [5, 8]] };
  assert.equal(regionIsRect(tri), false);
  assert.equal(regionDragOp(tri, "se", 1, 1, null), null);
  assert.deepEqual(regionDragOp(tri, "move", 1, 0, null).ops[0].region.polygon_mm[2], [6, 8]);
  assert.equal(regionDragOp({ ...rect, edge_band: true }, "move", 1, 1, null), null);
  assert.equal(regionDragOp(rect, "n", 1, 1, null), null);
});

test("region fields give the same op as a drag, and refuse what is not a number", () => {
  assert.deepEqual(regionFields(rect), { x: 10, y: 10, w: 20, h: 10 });
  const op = regionFieldsOp(rect, { x: "11", y: "10", w: "20", h: "10" }, "h");
  assert.deepEqual(op.ops[0].region.polygon_mm, regionDragOp(rect, "move", 1, 0, "h").ops[0].region.polygon_mm);
  assert.equal(regionFieldsOp(rect, { x: "", y: "1", w: "1", h: "1" }, "h"), null);
  assert.equal(regionFieldsOp(rect, { x: "a", y: "1", w: "1", h: "1" }, "h"), null);
  assert.equal(regionFields({ ...rect, edge_band: true }), null);
});

test("slack drag and halo: 0.1 mm steps, 0 to 50, deterministic", () => {
  assert.equal(slackFromDrag(1, 0.26), 1.3);
  assert.equal(slackFromDrag(1, -3), 0);
  assert.equal(slackFromDrag(49.9, 5), 50);
  assert.equal(slackFromDrag(1, 0.26), slackFromDrag(1, 0.26));
  const h = slackHalo(meta(), body, 2, 100);
  assert.deepEqual([h.left, h.top, h.width, h.height], [38, 38, 14, 10]);
});

test("pointer movement in pixels is board mm, mirrored picture flips x", () => {
  assert.deepEqual(pictureDeltaMm(meta(), 200, 20, 10), [10, 5]);
  assert.deepEqual(pictureDeltaMm(meta(true), 200, 20, 10), [-10, 5]);
});

test("ask_person op and the tree flag", () => {
  assert.deepEqual(askPersonOp("cl-1", true, "h"), { ops: [{ op: "set", cluster: "cl-1", fields: { ask_person: true } }], expected_plan_hash: "h" });
  assert.equal(askPersonOp("cl-1", false, null).ops[0].fields.ask_person, false);
  const tree = asmTree([{ clusters: [{ id: "a", ask_person: true }, { id: "b" }] }], {});
  assert.deepEqual(tree.map((n) => n.ask), [true, false]);
});
