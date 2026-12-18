import assert from "node:assert/strict";
import { test } from "node:test";
import { placementAllOps, placementEff, placementMode, placementOps } from "../../src/copperlint/dashboard/static/pure.js";

const g = (id, parent = null, placement = null) => ({ id, parent, placement });
const plan = [g("a"), g("a1", "a"), g("b"), g("b1", "b", "ai")];
const set = (cluster, placement) => ({ op: "set", cluster, fields: { placement } });

test("a group's own value is set, cleared with inherit, and left alone when it is the value already", () => {
  assert.deepEqual(placementOps(plan, "a", "person"), [set("a", "person")]);
  assert.deepEqual(placementOps(plan, "b1", ""), [set("b1", null)]);
  assert.deepEqual(placementOps(plan, "b1", "ai"), []);
  assert.deepEqual(placementOps(plan, "a1", ""), []);
  assert.deepEqual(placementOps(plan, "nope", "person"), []);
  assert.deepEqual(placementOps(plan, "a", "robot"), []);
});

test("the effective value is the own one, else the nearest ancestor's, else ai", () => {
  const p = [g("a", null, "person_inside"), g("a1", "a"), g("a2", "a1", "ai"), g("a3", "a2")];
  assert.equal(placementEff(p, "a1"), "person_inside");
  assert.equal(placementEff(p, "a3"), "ai");
  assert.equal(placementEff(plan, "a1"), "ai");
});

test("AI places all clears every own value; I place all sets the top groups and clears the rest", () => {
  const p = [g("a", null, "person"), g("a1", "a", "ai"), g("b"), g("b1", "b", "person_inside")];
  assert.deepEqual(placementAllOps(p, "ai"), [set("a", null), set("a1", null), set("b1", null)]);
  assert.deepEqual(placementAllOps(p, "person"), [set("a1", null), set("b", "person"), set("b1", null)]);
  assert.deepEqual(placementAllOps(p, "group"), []);
  assert.deepEqual(placementAllOps([g("a", null, "person")], "person"), []);
});

test("the whole-run choice is read back from the plan", () => {
  assert.equal(placementMode([]), "ai");
  assert.equal(placementMode(plan), "ai");
  assert.equal(placementMode([g("a", null, "ai"), g("a1", "a")]), "ai");
  assert.equal(placementMode([g("a", null, "person"), g("b", null, "person"), g("b1", "b")]), "person");
  assert.equal(placementMode([g("a", null, "person"), g("b")]), "group");
  assert.equal(placementMode([g("a", null, "person"), g("a1", "a", "ai")]), "group");
});
