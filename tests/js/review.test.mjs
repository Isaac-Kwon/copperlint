import assert from "node:assert/strict";
import { test } from "node:test";
import { editChanges, filterCounts, priorityChanges } from "../../src/copperlint/dashboard/static/review.js";
import { reviewRows } from "../../src/copperlint/dashboard/static/toolsview.js";

const review = {
  entries: [
    { ref: "groups/A", kind: "groups", status: "proposed", editable: true },
    { ref: "groups/B", kind: "groups", status: "approved", approved_by: "policy:auto" },
    { ref: "groups/C", kind: "groups", status: "approved", approved_by: "A. Designer" },
    { ref: "board", kind: "board", status: "proposed" },
    { ref: "groups/D", kind: "groups", status: "rejected", reject: { by: "A. Designer", reason: "wrong" } },
  ],
};

test("the filters of the review", () => {
  assert.deepEqual(filterCounts(review), { proposed: 2, approved: 2, rejected: 1, policy: 1, all: 5 });
  assert.deepEqual(reviewRows(review, { show: "policy" }).map((r) => [r.ref, r.policy]), [["groups/B", "auto"]]);
  assert.deepEqual(reviewRows(review, { show: "rejected" }).map((r) => r.reject.reason), ["wrong"]);
  assert.deepEqual(reviewRows(review).map((r) => [r.ref, r.editable, r.rejectable]), [["groups/A", true, true], ["board", false, false]]);
});

test("an edit sends only the changed fields", () => {
  const fields = { components: ["C1", "C2"], lead: "U1", max_mm: 3 };
  const same = { components: '["C1","C2"]', lead: "U1", max_mm: "3" };
  assert.deepEqual(editChanges(fields, same), {});
  assert.deepEqual(editChanges(fields, { components: '["C1"]', lead: "", max_mm: "2.5" }), { components: ["C1"], lead: null, max_mm: 2.5 });
  assert.throws(() => editChanges(fields, { ...same, components: "[C1" }), /components/);
});

test("priority changes are the picks that differ", () => {
  const rules = [{ id: "A", value: "" }, { id: "B", value: "off" }, { id: "C", value: "P1" }];
  assert.deepEqual(priorityChanges(rules, { A: "", B: "", C: "P2" }), { B: null, C: "P2" });
});
