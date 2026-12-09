import assert from "node:assert/strict";
import { test } from "node:test";
import {
  EVENT_TYPES, asmAutoBody, asmCardView, asmEscalationFocus, asmProgressText, asmRows, asmStepText, asmTree, boxOnPicture, jobLine,
  newModel, pictureToBoard, reduce, reviewOf, reviewView, resultText, shapesOnPicture, slackOp, stepCluster,
} from "../../src/copperlint/dashboard/static/pure.js";

const rows = [
  { id: "cl-2", parent: "cl-1", kind: "leaf", domain: "pwr", order: 2, status: "staged", own: 3, total: 3, slack_mm: 0.5, seed_ref: "U2" },
  { id: "cl-1", parent: null, kind: "block", domain: "pwr", order: 1, status: "todo", own: 1, total: 5, slack_mm: null, seed_ref: "U1", local: { hard: 1, soft: 2.5 } },
  { id: "cl-3", parent: "cl-1", kind: "leaf", order: 1, status: "placed", own: 1, total: 1, slack_mm: null, label: "Input caps" },
  { id: "cl-4", parent: null, kind: "leaf", order: 2, status: "skipped", own: 2, total: 2, slack_mm: 0, seed_ref: "J1" },
];
const pages = [{ params: { slack_mm: 1 }, clusters: rows.slice(0, 2) }, { clusters: rows.slice(2) }];

test("the cluster tree nests as the plan, in order, with effective slack", () => {
  const tree = asmTree(pages, null);
  assert.deepEqual(tree.map((n) => n.id), ["cl-1", "cl-4"]);
  assert.deepEqual(tree[0].children.map((n) => n.id), ["cl-3", "cl-2"]);
  assert.equal(tree[0].children[0].depth, 1);
  assert.equal(tree[0].slackText, "default 1.0 mm");
  assert.equal(tree[0].slackDefault, true);
  assert.equal(tree[0].children[1].slackText, "0.5 mm");
  assert.equal(tree[1].slackText, "0.0 mm");
  assert.equal(tree[0].localText, "HARD 1, soft 2.5");
  assert.equal(tree[0].children[0].label, "Input caps");
  assert.equal(tree[0].label, "U1");
  assert.deepEqual(asmRows(tree).map((n) => n.id), ["cl-1", "cl-3", "cl-2", "cl-4"]);
  assert.deepEqual(asmRows(tree, new Set(["cl-1"])).map((n) => n.id), ["cl-1", "cl-4"]);
  assert.deepEqual(asmTree([], null), []);
});

test("progress text", () => {
  const t = asmProgressText({ counts: { todo: 2, staged: 1, placed: 0, skipped: 1 }, loose: 4, current: "stage:cl-1:1" });
  assert.equal(t, "todo 2, staged 1, placed 0, skipped 1, loose 4; next step stage:cl-1:1");
  assert.match(asmProgressText({ counts: {}, current: null }), /no step left/);
  assert.match(asmProgressText({ counts: {}, current: null, copper_held: { parts: 3, refs: ["C1"] } }), /no step left; 3 part\(s\) stay where their tracks hold them$/);
  assert.match(asmProgressText({ counts: {}, current: "st:cl-1:1", blocked: "copper", copper_held: { parts: 5, refs: ["C1"] } }), /; stopped: nothing left to move; 5 part\(s\) stay where their tracks hold them$/);
});

const floor = {
  status: "ready", step_id: "floor:cl-1:1", phase: "floor", n: 2, of: 5, attempt: 1, answers: ["choose", "retry", "split", "skip"], default: "choose", default_index: 1,
  cluster: { id: "cl-1", label: "Buck", kind: "block", parts: 4, members: [["U1", "TPS", "QFN"]], more: 3, ext_nets: ["VIN"], slack_mm: 1 },
  candidates: [{ i: 0, at_mm: [10.5, 20], rot_deg: 90, d: { hard: 0, soft: -1.5 }, new_hard: 0, out_of_slack: 0, near: "J1" }, { i: 1, at_mm: [11, 21], rot_deg: 0, d: { hard: 1, soft: 0 }, new_hard: 1, out_of_slack: 2, near: null }],
  needs_person: false, held_members: ["C9"], copper_held: ["C1", "U2"],
};

test("the step card: buttons only from answers, Place needs a candidate", () => {
  let v = asmCardView(floor);
  assert.deepEqual(v.buttons.map((b) => b.answer), ["choose", "retry", "split", "skip"]);
  const place = v.buttons[0];
  assert.equal(place.enabled, false);
  assert.equal(place.isDefault, true);
  v = asmCardView(floor, { chosen: 1 });
  assert.equal(v.buttons[0].enabled, true);
  assert.deepEqual(v.buttons[0].body, { answer: "choose", step_id: "floor:cl-1:1", index: 1 });
  assert.equal(v.candidates[0].at, "10.5, 20");
  assert.equal(v.candidates[0].rot, "90 deg");
  assert.equal(v.candidates[0].dSoft, "-1.5");
  assert.equal(v.candidates[1].dHard, "+1");
  assert.equal(v.candidates[1].near, "-");
  assert.equal(v.candidates[1].chosen, true);
  assert.equal(v.candidates[1].isDefault, true);
  assert.deepEqual(v.held, ["C9"]);
  assert.deepEqual(v.copper, ["C1", "U2"]);
  assert.deepEqual(asmCardView({ ...floor, copper_held: undefined }).copper, []);
  assert.equal(v.auto.max, 1000);
  assert.equal(v.needsPerson, false);
});

test("the step card: merge needs a target, states without a step, needs_person", () => {
  const stage = { ...floor, phase: "stage", answers: ["accept", "retry", "split", "merge_into", "skip"], default: "accept", candidates: [], local: { hard: 0, soft: 1.234, by_rule: { "PROX-DECAP": 2 } } };
  let v = asmCardView(stage);
  assert.equal(v.buttons.find((b) => b.answer === "merge_into").enabled, false);
  v = asmCardView(stage, { into: "cl-9" });
  assert.deepEqual(v.buttons.find((b) => b.answer === "merge_into").body, { answer: "merge_into", step_id: "floor:cl-1:1", into: "cl-9" });
  assert.deepEqual(v.local.byRule, [{ rule: "PROX-DECAP", n: 2 }]);
  assert.equal(asmCardView(null), null);
  assert.deepEqual(asmCardView({ status: "done", answers: ["accept"] }).buttons, []);
  assert.match(asmCardView({ status: "preparing", job: "job-4" }).text, /job-4/);
  assert.match(asmCardView({ status: "blocked", blocked: "held" }).text, /held/);
  assert.match(asmCardView({ status: "blocked", blocked: "odd" }).text, /odd/);
  const note = "5 parts stay where their tracks hold them; remove those tracks in KiCad to let them move";
  assert.equal(asmCardView({ status: "blocked", blocked: "copper", note }).text, `Tracks hold every part copperlint could move, so the run stopped. ${note}.`);
  const np = asmCardView({ ...floor, needs_person: true });
  assert.equal(np.needsPerson, true);
  assert.match(np.needsPersonText, /cl-1/);
  assert.equal(stepCluster("floor:cl-1:2"), "cl-1");
  assert.equal(stepCluster("fill:loose:1"), "");
  assert.equal(stepCluster("x"), "");
});

test("auto body is clamped", () => {
  assert.deepEqual(asmAutoBody("10"), { answer: "auto", max_steps: 10, wait_s: 2 });
  assert.equal(asmAutoBody(0).max_steps, 1);
  assert.equal(asmAutoBody(5000).max_steps, 1000);
  assert.equal(asmAutoBody("x").max_steps, 10);
});

test("review view: name needed, offer once per plan hash, badges", () => {
  const none = { plan_hash: "sha256:aaaa", review: { state: "none" } };
  let v = reviewView(none, "", "");
  assert.equal(v.offer, true);
  assert.equal(v.mark.enabled, false);
  assert.equal(v.skip.enabled, false);
  assert.equal(v.badge, "Not reviewed");
  v = reviewView(none, " Ann ", "");
  assert.equal(v.mark.enabled, true);
  assert.equal(reviewView(none, "Ann", "sha256:aaaa").offer, false);
  assert.equal(reviewView({ ...none, plan_hash: "sha256:bbbb" }, "Ann", "sha256:aaaa").offer, true);
  v = reviewView({ plan_hash: "h", review: { state: "reviewed", by: "Ann", at: "2026-12-08T10:00Z" } }, "", "");
  assert.equal(v.offer, false);
  assert.equal(v.badge, "Reviewed by Ann at 2026-12-08T10:00Z");
  v = reviewView({ plan_hash: "h", review: { state: "skipped", by: "agent:mcp1" } }, "", "");
  assert.equal(v.badge, "Review skipped by agent:mcp1");
  assert.equal(v.level, "warn");
  assert.equal(reviewView(null), null);
});

test("slack op: set with the plan hash, clamped, null for default", () => {
  assert.deepEqual(slackOp("cl-1", "0.7", "sha256:x"), { ops: [{ op: "set", cluster: "cl-1", fields: { slack_mm: 0.7 } }], expected_plan_hash: "sha256:x" });
  assert.equal(slackOp("cl-1", 99, "h").ops[0].fields.slack_mm, 50);
  assert.equal(slackOp("cl-1", -3, "h").ops[0].fields.slack_mm, 0);
  assert.equal(slackOp("cl-1", null, "h").ops[0].fields.slack_mm, null);
  assert.equal(slackOp("cl-1", "default", "h").ops[0].fields.slack_mm, null);
  assert.equal(slackOp("cl-1", "", "h").ops[0].fields.slack_mm, null);
  assert.equal(slackOp("cl-1", 1.23456, "h").ops[0].fields.slack_mm, 1.235);
  assert.deepEqual(slackOp("cl-1", 0.4, "h", "C3").ops[0].fields, { member_slack_mm: { C3: 0.4 } });
  assert.equal("expected_plan_hash" in slackOp("cl-1", 1, ""), false);
});

test("shapes map to the picture like boxOnPicture (round trip with pictureToBoard)", () => {
  for (const mirror of [false, true]) {
    const meta = { frame: { view_box: [10, 20, 100, 60], mirror } };
    const pts = [[20, 30], [60, 30], [60, 50], [20, 50]];
    const [s] = shapesOnPicture(meta, [{ kind: "body", id: "cl-1", points_mm: pts }], 500);
    assert.equal(s.cluster, "cl-1");
    assert.equal(s.points.length, 4);
    s.points.forEach(([px, py], k) => {
      const [x, y] = pictureToBoard(meta, px, py, 500);
      assert.ok(Math.abs(x - pts[k][0]) < 1e-9 && Math.abs(y - pts[k][1]) < 1e-9);
    });
    const box = boxOnPicture(meta, [20, 30, 60, 50], 500);
    const xs = s.points.map((p) => p[0]);
    assert.ok(Math.abs(Math.min(...xs) - box.left) < 1e-9);
    assert.ok(Math.abs(Math.max(...xs) - Math.min(...xs) - box.width) < 1e-9);
  }
  assert.deepEqual(shapesOnPicture({ frame: { view_box: [0, 0, 1, 1], mirror: false } }, [{ kind: "slot", points_mm: [[0, 0]] }], 10), []);
});

test("the assembly event and job lines", () => {
  assert.ok(EVENT_TYPES.includes("assembly"));
  const m = newModel();
  m.infos.s1 = { session: "s1" };
  m.active = "s1";
  const fx = reduce(m, "assembly", { session: "s1", plan_hash: "h", current: "stage:cl-1:1", counts: { todo: 2 }, needs_person: true });
  assert.deepEqual(fx, ["assembly"]);
  assert.equal(m.infos.s1.assembly.needs_person, true);
  assert.deepEqual(reduce(m, "job", { session: "s1", job: "job-5", kind: "assembly", status: "done" }), ["assembly"]);
  const line = jobLine({ job: "job-5", kind: "assembly", status: "running", progress: { steps: 3, n: 4, of: 8 } });
  assert.equal(line.cancel, true);
  assert.match(line.text, /^Assembly job-5 running: 3 steps done, step 4 of 8/);
  assert.equal(line.fraction, 0.5);
  assert.equal(jobLine({ job: "j", kind: "drc", status: "running" }).cancel, false);
  assert.equal(jobLine({ job: "j", kind: "assembly", status: "done" }), null);
});

test("an escalation draws once per step, only with an overlay layer", () => {
  const d = { plan_hash: "h", current: "floor:cl-7:2", needs_person: true };
  assert.deepEqual(asmEscalationFocus(d, ""), { key: "h|floor:cl-7:2", focus: "cl-7" });
  assert.equal(asmEscalationFocus(d, "h|floor:cl-7:2"), null);
  assert.equal(asmEscalationFocus({ ...d, needs_person: false }, ""), null);
  // the fill step has no cluster: nothing to show
  assert.equal(asmEscalationFocus({ ...d, current: "fill:loose:1" }, ""), null);
  assert.equal(stepCluster("fill:loose:1"), "");
  assert.equal(stepCluster("stage:cl-7:2"), "cl-7");
});

test("the review is read the same from a string and from an object", () => {
  assert.deepEqual(reviewOf("reviewed"), { state: "reviewed" });
  assert.deepEqual(reviewOf({ state: "skipped", by: "Ann", at: "t" }), { state: "skipped", by: "Ann", at: "t" });
  assert.equal(reviewOf(undefined).state, "none");
  assert.equal(reviewOf({}).state, "none");
  assert.equal(reviewView({ plan_hash: "h", review: "reviewed" }).state, "reviewed");
  assert.equal(reviewView({ plan_hash: "h", review: "skipped" }).badge, "Review skipped");
  assert.equal(reviewView({ plan_hash: "h", review: "none" }).offer, true);
  assert.equal(reviewView({ plan_hash: "h", review: { state: "none", by: null, at: null } }).badge, "Not reviewed");
  assert.equal(resultText("asmReview", { review: "reviewed" }), "Marked as reviewed");
  assert.equal(resultText("asmReview", { review: { state: "reviewed" } }), "Marked as reviewed");
  assert.equal(resultText("asmReview", { review: { state: "skipped" } }), "Review skipped");
});

test("step result texts", () => {
  assert.match(asmStepText({ answer: "auto", result: "running", job: "job-9" }), /job-9/);
  assert.equal(asmStepText({ answer: "auto", result: "skipped", auto: { steps: 3, committed: 2, rolled_back: 1, skipped: 0 } }), "Copperlint decided 3 step(s): 2 committed, 1 rolled back, 0 skipped");
  assert.match(asmStepText({ result: "rolled_back", step_id: "stage:cl-1:1" }), /rolled back/);
  assert.match(asmStepText({ result: "committed", step_id: "s", moved: 3 }), /3 part/);
});
