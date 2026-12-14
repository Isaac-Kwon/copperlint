import assert from "node:assert/strict";
import test from "node:test";
import {
  boxOnPicture, clampView, conditionOf, findingsByRef, fitSize, fitView, hitTest, labelPlan, panBy, panToBoxes,
  partInfo, partKind, pointOnPicture, shapesOnPicture, viewHit, visibleParts, worseTier, zoomAt, ZOOM_MAX,
} from "../../src/copperlint/dashboard/static/pure.js";

const meta = (mirror = false) => ({
  frame: { mirror, view_box: [0, 0, 100, 50] },
  footprints: [
    { ref: "U1", bbox_mm: [10, 10, 20, 20], value: "STM32", pkg: "LQFP", side: "top", locked: true },
    { ref: "C1", bbox_mm: [30, 10, 32, 12] },
    { ref: "C2", bbox_mm: [80, 40, 82, 42] },
  ],
});
const vp = { w: 500, h: 400 };

test("fit contains the board, centred", () => {
  const m = meta();
  const size = fitSize(m, vp, 0);
  assert.equal(size.w, 500);
  assert.equal(size.h, 250);
  assert.deepEqual(fitView(size, vp), { z: 1, tx: 0, ty: 75 });
});

test("zoom keeps the point under the cursor and respects the limits", () => {
  const m = meta();
  const size = fitSize(m, vp, 0);
  const v0 = fitView(size, vp);
  const px = 120;
  const py = 150;
  const before = viewHit(m, v0, size, px, py).map((f) => f.ref);
  const v1 = zoomAt(v0, 4, px, py, size, vp);
  assert.equal(v1.z, 4);
  assert.deepEqual(viewHit(m, v1, size, px, py).map((f) => f.ref), before);
  assert.equal(zoomAt(v1, 1000, px, py, size, vp).z, ZOOM_MAX);
  assert.equal(zoomAt(v1, 0.0001, px, py, size, vp).z, 1);
});

test("hit testing follows zoom and pan, also mirrored", () => {
  for (const mirror of [false, true]) {
    const m = meta(mirror);
    const size = fitSize(m, vp, 0);
    let view = zoomAt(fitView(size, vp), 8, 100, 200, size, vp);
    view = panBy(view, -37, 11, size, vp);
    const width = size.w * view.z;
    for (const f of m.footprints) {
      const b = boxOnPicture(m, f.bbox_mm, width);
      const px = b.left + b.width / 2 + view.tx;
      const py = b.top + b.height / 2 + view.ty;
      assert.ok(viewHit(m, view, size, px, py).some((h) => h.ref === f.ref), f.ref);
      assert.deepEqual(viewHit(m, view, size, px, py), hitTest(m, px - view.tx, py - view.ty, width));
    }
  }
});

test("clamp: no gap at the edges, centred when smaller", () => {
  const m = meta();
  const size = fitSize(m, vp, 0);
  const far = clampView({ z: 4, tx: 900, ty: -9000 }, size, vp);
  assert.equal(far.tx, 0);
  assert.equal(far.ty, vp.h - size.h * 4);
  assert.deepEqual(clampView({ z: 1, tx: 99, ty: 99 }, size, vp), fitView(size, vp));
});

test("visible parts are culled by the viewport", () => {
  const m = meta();
  const size = fitSize(m, vp, 0);
  const view = zoomAt(fitView(size, vp), 8, 0, 75, size, vp);
  const refs = visibleParts(m, view, size, vp, 0).map((p) => p.fp.ref);
  assert.ok(refs.includes("U1"));
  assert.ok(!refs.includes("C2"));
  assert.equal(visibleParts(m, fitView(size, vp), size, vp, 0).length, 3);
});

test("pan to a finding: unchanged when visible, centred when it fits, fit when it cannot", () => {
  const m = meta();
  const size = fitSize(m, vp, 0);
  const view = zoomAt(fitView(size, vp), 4, 0, 75, size, vp);
  assert.equal(panToBoxes(m, view, size, vp, [m.footprints[0].bbox_mm]), view);
  const moved = panToBoxes(m, view, size, vp, [m.footprints[2].bbox_mm]);
  assert.equal(moved.z, 4);
  const w = size.w * moved.z;
  const b = boxOnPicture(m, m.footprints[2].bbox_mm, w);
  assert.ok(b.left + moved.tx >= 0 && b.left + b.width + moved.tx <= vp.w);
  assert.ok(b.top + moved.ty >= 0 && b.top + b.height + moved.ty <= vp.h);
  const far = panToBoxes(m, view, size, vp, [m.footprints[0].bbox_mm, m.footprints[2].bbox_mm]);
  assert.deepEqual(far, fitView(size, vp));
});

test("worst tier per ref and counts", () => {
  assert.equal(worseTier("SOFT", "HARD"), "HARD");
  assert.equal(worseTier("HARD", "SOFT"), "HARD");
  const map = findingsByRef([
    { id: "a", tier: "SOFT", rule: "X-1", refs: ["U1", "C1"] },
    { id: "b", tier: "HARD", rule: "Y-2", refs: ["U1"] },
    { id: "c", tier: "SOFT", rule: "X-1", refs: ["U1", "U1"] },
  ]);
  assert.deepEqual(map.get("U1"), { tier: "HARD", hard: 1, soft: 2, other: 0, rules: ["X-1", "Y-2"], ids: ["a", "b", "c"] });
  assert.equal(map.get("C1").tier, "SOFT");
  assert.equal(map.get("R9"), undefined);
});

test("part kinds from the reference", () => {
  const k = Object.fromEntries(["U3", "C12", "R1", "L2", "FB1", "D4", "LED1", "Q1", "Y1", "J1", "TP1", "SW1"].map((r) => [r, partKind(r)]));
  assert.deepEqual(k, { U3: "ic", C12: "cap", R1: "res", L2: "ind", FB1: "ind", D4: "diode", LED1: "diode", Q1: "transistor", Y1: "xtal", J1: "conn", TP1: "other", SW1: "other" });
});

test("labels are dropped when they do not fit and shortened when tight", () => {
  assert.equal(labelPlan({ width: 10, height: 6 }, "U1", "x"), null);
  const big = labelPlan({ width: 80, height: 60 }, "U1", "STM32F405RGT6-long-value");
  assert.equal(big.ref, "U1");
  assert.ok(big.value && big.value.length <= 80 / (big.vfs * 0.6));
  assert.equal(labelPlan({ width: 80, height: 12 }, "U1", "STM32").value, null);
  assert.equal(labelPlan({ width: 80, height: 60 }, "U1", "").value, null);
});

test("tooltip content uses only the meta and the findings", () => {
  const m = meta();
  const map = findingsByRef([{ id: "a", tier: "HARD", rule: "R1", refs: ["U1"] }, { id: "b", tier: "SOFT", rule: "R2", refs: ["U1"] }, { id: "c", tier: "SOFT", rule: "R3", refs: ["U1"] }, { id: "d", tier: "SOFT", rule: "R4", refs: ["U1"] }]);
  const info = partInfo(m.footprints[0], map.get("U1"));
  assert.deepEqual({ ...info }, { ref: "U1", kind: "ic", value: "STM32", pkg: "LQFP", side: "top", locked: true, hard: 1, soft: 3, other: 0, rules: ["R1", "R2", "R3"], moreRules: 1 });
  const none = partInfo(m.footprints[1], undefined);
  assert.equal(none.hard + none.soft, 0);
  assert.deepEqual(none.rules, []);
});

test("conditions: gap line, overlap box, ring, point, parts", () => {
  const m = meta();
  const gap = conditionOf({ tier: "HARD", rule: "A", refs: ["U1", "C1"], unit: "mm", measured: 10, limit: 15, magnitude_mm: 5 }, m);
  assert.equal(gap.kind, "gap");
  assert.deepEqual(gap.from, [20, 11]);
  assert.deepEqual(gap.to, [30, 11]);
  assert.equal(gap.need, 5);
  const ov = conditionOf({ tier: "HARD", rule: "B", refs: ["U1", "C1"], unit: "mm", measured: 0, limit: 1 }, { ...m, footprints: [{ ref: "U1", bbox_mm: [0, 0, 10, 10] }, { ref: "C1", bbox_mm: [8, 8, 12, 12] }] });
  assert.equal(ov.kind, "overlap");
  assert.deepEqual(ov.box, [8, 8, 10, 10]);
  assert.equal(conditionOf({ tier: "SOFT", rule: "C", refs: ["U1"], unit: "mm", measured: 1, limit: 2, at_mm: [5, 5], cost: 1 }, m).kind, "ring");
  assert.equal(conditionOf({ tier: "SOFT", rule: "D", refs: ["U1"], unit: "deg", measured: 1, limit: 2, at_mm: [5, 5] }, m).kind, "point");
  assert.equal(conditionOf({ tier: "SOFT", rule: "E", refs: ["U1"], unit: "count" }, m).kind, "parts");
  assert.equal(conditionOf(null, m), null);
});

test("points map like boxes", () => {
  for (const mirror of [false, true]) {
    const m = meta(mirror);
    const b = boxOnPicture(m, [10, 10, 10, 10], 300);
    const p = pointOnPicture(m, [10, 10], 300);
    assert.ok(Math.abs(p[0] - b.left) < 1e-9 && Math.abs(p[1] - b.top) < 1e-9);
  }
});

test("boxes, points, hits and shapes in KiCad coordinates land on a picture drawn relative to the board origin", () => {
  // As the daemon sends it: the picture's view box is board-local, the boxes are KiCad coordinates.
  for (const mirror of [false, true]) {
    const m = {
      frame: { origin_mm: [130, 120], mirror, view_box: [-30, -20, 60, 40] },
      footprints: [{ ref: "U2", bbox_mm: [100, 100, 110, 110] }],
    };
    const b = boxOnPicture(m, m.footprints[0].bbox_mm, 600);
    assert.deepEqual(b, { left: mirror ? 500 : 0, top: 0, width: 100, height: 100 });
    assert.deepEqual(pointOnPicture(m, [105, 105], 600), [mirror ? 550 : 50, 50]);
    assert.deepEqual(hitTest(m, mirror ? 550 : 50, 50, 600).map((f) => f.ref), ["U2"]);
    const size = fitSize(m, { w: 600, h: 400 }, 0);
    const parts = visibleParts(m, fitView(size, { w: 600, h: 400 }), size, { w: 600, h: 400 });
    assert.deepEqual(parts.map((p) => p.fp.ref), ["U2"]);
    const [shape] = shapesOnPicture(m, [{ kind: "slot", points_mm: [[100, 100], [110, 100], [110, 110]] }], 600);
    assert.deepEqual(shape.points[0], [mirror ? 600 : 0, 0]);
  }
});

test("a package class copperlint does not know is left out of the part's details", () => {
  assert.equal(partInfo({ ref: "J1", pkg: "unknown" }, null).pkg, "");
  assert.equal(partInfo({ ref: "U1", pkg: "LQFP" }, null).pkg, "LQFP");
});
