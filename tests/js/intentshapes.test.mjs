import assert from "node:assert/strict";
import { test } from "node:test";
import { intentKinds, intentOnPicture } from "../../src/copperlint/dashboard/static/pure.js";

const meta = { frame: { mirror: false, origin_mm: [100, 50], view_box: [0, 0, 100, 50] } };
const shapes = [
  { kind: "anchor", entry: "anchors/J1", closed: false, points_mm: [[100, 50], [110, 50]] },
  { kind: "group", entry: "groups/CORE", closed: true, points_mm: [[100, 50], [110, 50], [110, 60]] },
];

test("intent kinds come in toggle order", () => {
  assert.deepEqual(intentKinds([...shapes].reverse()), ["group", "anchor"]);
  assert.deepEqual(intentKinds(undefined), []);
});

test("intent shapes map to the picture, lines stay open and hidden kinds are left out", () => {
  assert.deepEqual(intentOnPicture(meta, shapes, 200).map((s) => s.d), [
    "M0.00 0.00L20.00 0.00",
    "M0.00 0.00L20.00 0.00L20.00 20.00Z",
  ]);
  assert.deepEqual(intentOnPicture(meta, shapes, 200, new Set(["anchor"])).map((s) => s.entry), ["groups/CORE"]);
});
