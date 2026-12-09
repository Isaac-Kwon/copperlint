// The person's answer to a step the assembly keeps for a person: the chat card's buttons, the run buttons and the
// Assembly tab. Every answer goes to the window-only step route, named by the card's step id and plan hash.
import assert from "node:assert/strict";
import { test } from "node:test";
import { createApi } from "../../src/copperlint/dashboard/static/api.js";
import { asmCardView, chatRunButtons, chatStepView, personAnswerError, personAnswers, personDefault } from "../../src/copperlint/dashboard/static/pure.js";

const menu = [
  { i: 0, text: "Accept the staged parts (default)", answer: "accept", index: null },
  { i: 1, text: "Retry with another seed", answer: "retry", index: null },
  { i: 2, text: "Split the cluster", answer: "split", index: null },
  { i: 3, text: "Skip it", answer: "skip", index: null },
];
const waiting = { role: "step", kind: "needs_person", step_id: "stage:cl-3:2", plan_hash: "sha256:abc", menu, default: 0, text: "Step needs you." };

test("a waiting step's chat card offers every option as the person's answer, bound to the card", () => {
  const b = personAnswers(waiting);
  assert.deepEqual(b.map((x) => x.body.answer), ["accept", "retry", "split", "skip"]);
  for (const x of b) assert.deepEqual(Object.keys(x.body).sort(), ["answer", "expected_plan_hash", "step_id"]);
  assert.deepEqual(b[0].body, { answer: "accept", step_id: "stage:cl-3:2", expected_plan_hash: "sha256:abc" });
  assert.equal(b[0].isDefault, true);
  assert.equal(b[0].label, "Accept the staged parts (copperlint's pick)");
  assert.equal(b[3].label, "Skip it");
  assert.deepEqual(personDefault(waiting), b[0].body);
});

test("a floor card's candidates carry their index; options the route cannot take are left out", () => {
  const floor = {
    ...waiting, step_id: "floor:cl-3:1", default: 1,
    menu: [
      { i: 0, text: "Place at candidate 0", answer: "choose", index: 0 },
      { i: 1, text: "Place at candidate 2", answer: "choose", index: 2 },
      { i: 2, text: "No index", answer: "choose", index: null },
      { i: 3, text: "Something new", answer: "auto", index: null },
      { i: 4, text: "Merge", answer: "merge_into", index: null },
    ],
  };
  const b = personAnswers(floor);
  assert.deepEqual(b.map((x) => x.body), [
    { answer: "choose", step_id: "floor:cl-3:1", index: 0, expected_plan_hash: "sha256:abc" },
    { answer: "choose", step_id: "floor:cl-3:1", index: 2, expected_plan_hash: "sha256:abc" },
  ]);
  assert.deepEqual(personDefault(floor), { answer: "choose", step_id: "floor:cl-3:1", index: 2, expected_plan_hash: "sha256:abc" });
});

test("only a waiting step's card has answer buttons", () => {
  assert.deepEqual(personAnswers({ ...waiting, kind: "step", choice: 0 }), []);
  assert.deepEqual(personAnswers({ ...waiting, step_id: "" }), []);
  assert.deepEqual(personAnswers(null), []);
  assert.equal(personDefault({ ...waiting, default: -1 }), null);
  assert.deepEqual(personAnswers({ ...waiting, plan_hash: null })[0].body, { answer: "accept", step_id: "stage:cl-3:2" });
});

test("the card text shows one default marker", () => {
  const v = chatStepView(waiting);
  assert.equal(v.menu[0].text, "Accept the staged parts");
  assert.equal(v.menu[0].isDefault, true);
});

test("an out-of-date card says to answer again; other errors do not", () => {
  const stale = personAnswerError({ code: "stale_step", message: "step x is not current. The card you answered is out of date; answer again on the current step." });
  assert.equal(stale.stale, true);
  assert.match(stale.text, /answer again/);
  assert.match(stale.text, /Press Resume/);
  for (const code of ["stale_plan", "stale_state"]) assert.equal(personAnswerError({ code, message: "m" }).stale, true);
  const other = personAnswerError({ code: "forbidden", message: "only the copperlint window may do this" });
  assert.equal(other.stale, false);
  assert.doesNotMatch(other.text, /Resume/);
});

test("the run's decide buttons answer a waiting step as the person, elsewhere the run decides", () => {
  const at = chatRunButtons({ role: "assembler", status: "idle", run: { state: "waiting_person" } });
  assert.deepEqual(at.filter((b) => b.person).map((b) => b.action), ["decide", "decide_rest"]);
  assert.match(at.find((b) => b.action === "decide").title, /your answer/);
  const paused = chatRunButtons({ role: "assembler", status: "idle", run: { state: "paused" } });
  assert.equal(paused.find((b) => b.action === "decide_rest").person, false);
  assert.deepEqual(chatRunButtons({ role: "assembler", status: "running", run: { state: "waiting_person" } }).filter((b) => b.person), []);
});

const card = {
  status: "ready", step_id: "stage:cl-3:2", phase: "stage", n: 2, of: 5, attempt: 3, answers: ["accept", "retry", "split", "merge_into", "skip"], default: "accept",
  plan_hash: "sha256:abc", needs_person: true, cluster: { id: "cl-3", label: "Buck", kind: "block", parts: 4, members: [], ext_nets: [] },
};

test("the Assembly tab binds every answer to the card and offers copperlint's pick on a waiting step", () => {
  const v = asmCardView(card);
  for (const b of v.buttons.filter((x) => x.enabled)) assert.equal(b.body.expected_plan_hash, "sha256:abc");
  assert.equal(v.auto, null); // copperlint's own run stops at this step: no "decide N steps" here
  assert.deepEqual(v.personPick.body, { answer: "accept", step_id: "stage:cl-3:2", expected_plan_hash: "sha256:abc" });
  assert.match(v.personPick.label, /copperlint's pick: Accept/);
  assert.match(v.needsPersonText, /take copperlint's pick/);
  const floor = { ...card, phase: "floor", answers: ["choose", "retry", "split", "skip"], default: "choose", default_index: 2, candidates: [] };
  assert.deepEqual(asmCardView(floor).personPick.body, { answer: "choose", step_id: "stage:cl-3:2", index: 2, expected_plan_hash: "sha256:abc" });
  assert.equal(asmCardView({ ...floor, default_index: undefined }).personPick, null);
  const plain = asmCardView({ ...card, needs_person: false });
  assert.equal(plain.personPick, null);
  assert.equal(plain.auto.max, 1000);
});

test("the answer goes to the window's step route with the CSRF value and no bearer token", async () => {
  const calls = [];
  const api = createApi({ fetchImpl: async (path, init) => (calls.push({ path, init }), { ok: true, status: 200, json: async () => ({ result: "committed" }) }), getCsrf: () => "CSRF9" });
  const body = personDefault(waiting);
  await api.assemblyStep("s2", body);
  const [c] = calls;
  assert.equal(c.path, "/api/v1/sessions/s2/assembly/step");
  assert.equal(c.init.method, "POST");
  assert.equal(c.init.credentials, "same-origin");
  assert.equal(c.init.headers["X-Copperlint-CSRF"], "CSRF9");
  assert.equal(c.init.headers.Authorization, undefined);
  assert.deepEqual(JSON.parse(c.init.body), body);
});
