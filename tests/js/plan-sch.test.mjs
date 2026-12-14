import assert from "node:assert/strict";
import { test } from "node:test";
import { planFollows, planHintShown, planSheetSelects, planSelectionText, reduce } from "../../src/copperlint/dashboard/static/pure.js";

const rows = [
  { t: "c", id: "amp", own: 3, total: 3 },
  { t: "p", key: "/a/r1", ref: "R201", in: "amp", sheet: "aaaa" },
  { t: "p", key: "/b/r1", ref: "R301", in: "amp", sheet: "bbbb" },
  { t: "p", key: "/a/c1", ref: "C201", in: "amp", sheet: "aaaa" },
  { t: "p", key: "fp:h1", ref: "H1", in: "amp" },
];

test("follow applies KiCad's picks and ignores copperlint's own", () => {
  const on = { on: true, live: true };
  assert.equal(planFollows({ origin: "kicad" }, on), true);
  assert.equal(planFollows({ origin: "ui" }, on), false);
  assert.equal(planFollows({ origin: "kicad" }, { on: false, live: true }), false);
  assert.equal(planFollows({ origin: "kicad" }, { on: true, live: false }), false);
});

test("one sheet selects at once, a reused sheet gives one entry per instance", () => {
  assert.deepEqual(planSheetSelects(rows, ["/a/r1", "/a/c1"]), []);
  assert.deepEqual(planSheetSelects(rows, ["/a/r1", "fp:h1"]), []);
  assert.deepEqual(planSheetSelects(rows, ["/a/r1", "/b/r1", "/a/c1", "fp:h1"]), [
    { sheet: "aaaa", ids: ["/a/r1", "/a/c1"] },
    { sheet: "bbbb", ids: ["/b/r1"] },
  ]);
});

test("the hint stays while no open schematic is known", () => {
  assert.equal(planHintShown({ live: true, open: null, dismissed: true }), true);
  assert.equal(planHintShown({ live: true, open: false, dismissed: true }), true);
  assert.equal(planHintShown({ live: true, open: true, dismissed: false }), true);
  assert.equal(planHintShown({ live: true, open: true, dismissed: true }), false);
  assert.equal(planHintShown({ live: false, open: null, dismissed: false }), false);
});

test("a connection event carries whether a schematic is open", () => {
  const model = { active: "s1", infos: { s1: { kicad: { schematic_open: null } } }, log: [] };
  reduce(model, "connection", { session: "s1", state: "connected", schematic_open: true });
  assert.equal(model.infos.s1.kicad.schematic_open, true);
  reduce(model, "connection", { session: "s1", state: "connected" });
  assert.equal(model.infos.s1.kicad.schematic_open, true);
});

test("the bar says when KiCad's pick was taken", () => {
  assert.equal(planSelectionText({ source: "kicad", parts: 2, at: "09:00:00" }), "Selected in KiCad: 2 parts, at 09:00:00");
});
