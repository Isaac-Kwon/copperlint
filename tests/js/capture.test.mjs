import assert from "node:assert/strict";
import { test } from "node:test";
import { setLanguage } from "../../src/copperlint/dashboard/static/i18n.js";
import { answerText, answerToast, canUndo, undoRefusal, undoToast, changeText, rowButtons, ruleRows } from "../../src/copperlint/dashboard/static/capture.js";

const row = { id: "a:3:v1", rule: "PROX-DECAP", kind: "worse", before: { measured: 1, cost: 0.4 }, after: { measured: 2, cost: 1.3 }, answer: null };

test("a row shows its change and offers three answers", () => {
  assert.equal(changeText(row), "0.4 -> 1.3");
  assert.equal(changeText({ before: null, after: { magnitude_mm: 0.25 } }), "none -> 0.25");
  assert.deepEqual(rowButtons(row), ["rule_wrong", "special", "later"]);
  assert.equal(answerText(row), null);
});

test("a kept answer closes the row; later and refusals can be answered again", () => {
  const kept = { ...row, answer: { answer: "special", entries: ["keep_C1"] } };
  assert.deepEqual(rowButtons(kept), []);
  assert.equal(answerText(kept), "Special case -> keep_C1");
  assert.deepEqual(rowButtons({ ...row, answer: { answer: "later" } }), ["rule_wrong", "special"]);
  const refused = { ...row, answer: { answer: "rule_wrong", refused: "intent_refused", message: "no key" } };
  assert.deepEqual(rowButtons(refused), ["rule_wrong", "special", "later"]);
  assert.equal(answerText(refused), "Rule wrong here: no key");
});

test("toast names the entry; refusals show the server text; HARD points to the allowance", () => {
  assert.match(answerToast({ entries: ["waive_1"] }).text, /waive_1/);
  assert.deepEqual(answerToast({ refused: "x", message: "gone" }), { bad: true, text: "gone" });
  assert.equal(answerToast({ refused: "hard", allowable: true }).bad, false);
  assert.match(answerToast({ refused: "hard", allowable: false }).text, /no allowance/);
  assert.match(answerToast({ answer: "later" }).text, /nothing was changed/);
});

test("per-rule rows keep the server order and fill zeros", () => {
  assert.deepEqual(ruleRows({ B: { near: 2, against: 1 }, A: {} }).map((r) => [r.rule, r.near, r.against, r.open]), [["B", 2, 1, 0], ["A", 0, 0, 0]]);
  assert.deepEqual(ruleRows(null), []);
});

test("Korean texts exist", () => {
  setLanguage("ko");
  try {
    assert.equal(answerToast({ entries: ["e1"] }).text, "e1을(를) 계획 파일에 저장했습니다.");
    assert.equal(changeText({ before: null, after: null }), "없음 -> 없음");
  } finally {
    setLanguage("en");
  }
});

test("Undo shows on a kept answer with entries, until undone", () => {
  const kept = { ...row, answer: { answer: "special", entries: ["keep_C1"] } };
  assert.equal(canUndo(kept), true);
  assert.equal(canUndo({ ...kept, undone: { by: "A" } }), false);
  assert.equal(canUndo({ ...kept, answer: { answer: "later" } }), false);
  assert.equal(canUndo({ ...kept, answer: { answer: "special", entries: [], refused: "x" } }), false);
  const back = { ...row, answer: null, undone: { by: "A", entries: ["keep_C1"] } };
  assert.equal(canUndo(back), false);
  assert.deepEqual(rowButtons(back), ["rule_wrong", "special", "later"]);
});

test("undo toast names what was removed; refusals read plainly", () => {
  assert.match(undoToast({ removed: ["keep_C1", "keep_C2"], gone: [] }).text, /keep_C1, keep_C2/);
  assert.match(undoToast({ removed: [], gone: ["keep_C1"] }).text, /already gone/);
  assert.match(undoRefusal({ code: "entry_changed", details: { ref: "keep_C1" } }), /keep_C1 was changed/);
  assert.match(undoRefusal({ code: "replaced_entry" }), /older approved entry/);
  assert.match(undoRefusal({ code: "nothing_to_undo" }), /Nothing to undo/);
  assert.equal(undoRefusal({ code: "other" }), null);
});
