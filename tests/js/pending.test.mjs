// The pure parts of the agent controls: the waiting commit, the limits form, the send preview and their events.
import assert from "node:assert/strict";
import { test } from "node:test";

import { createApi } from "../../src/copperlint/dashboard/static/api.js";
import { controlsState, limitValues, logLine, newModel, pendingView, reduce, sendPreview } from "../../src/copperlint/dashboard/static/pure.js";

const waiting = {
  txn: {
    id: 3, state: "pending", owner: "agent:a",
    pending: { txn: 3, owner: "agent:a", moved_refs: ["C1", "C2"], hard_before: 2, hard_now: 1, score_before: { soft_cost: 4 }, score_now: { soft_cost: 3.5 }, note: "closer to U1", moved_since_refs: ["C2"] },
  },
};

test("the card says who, what moved, the counts, the note and what you moved since", () => {
  const v = pendingView(waiting);
  assert.equal(v.txn, 3);
  assert.match(v.title, /agent:a/);
  const text = v.lines.join("\n");
  assert.match(text, /C1, C2/);
  assert.match(text, /HARD 2 to 1; soft 4.00 to 3.50/);
  assert.match(text, /closer to U1/);
  assert.match(text, /You moved C2 since/);
  assert.equal(pendingView({ txn: { ...waiting.txn, state: "open" } }), null);
  assert.equal(pendingView({ txn: null }), null);
});

test("a waiting commit cannot be committed or rolled back from the controls", () => {
  const c = controlsState({ mode: "live", connection: "connected", ...waiting });
  assert.equal(c.commit.enabled, false);
  assert.equal(c.rollback.enabled, false);
});

test("limit texts become settings, or nothing when one is wrong", () => {
  assert.deepEqual(limitValues({ max_steps: "5", stall_steps: "0" }), { "agents.limits.max_steps": 5, "agents.limits.stall_steps": 0 });
  for (const bad of ["", "-1", "1.5", "x"]) assert.equal(limitValues({ max_steps: bad }), null);
});

test("events: waiting, rejected, limit and note", () => {
  const model = newModel();
  model.active = "s1";
  model.infos.s1 = { txn: null, agents: { paused: false, escalated: false } };
  reduce(model, "txn", { session: "s1", id: 3, state: "pending", owner: "agent:a" });
  assert.equal(model.infos.s1.txn.state, "pending");
  const effects = reduce(model, "txn", { session: "s1", id: 3, state: "rolled_back", reason: "person_rejected" });
  assert.ok(effects.some((e) => e.startsWith("toast:Commit rejected")));
  reduce(model, "agents", { session: "s1", paused: false, escalated: false, limit: { actor: "agent:a", which: "max_steps", value: 2 } });
  assert.deepEqual(model.infos.s1.agents.limits_hit, { "agent:a": { which: "max_steps", value: 2 } });
  assert.match(model.log.at(-1).text, /agent:a reached the limit max_steps \(2\)/);
  reduce(model, "agents", { session: "s1", paused: false, escalated: false });
  assert.equal(model.infos.s1.agents.limits_hit, undefined);
  assert.match(logLine("step", { actor: "agent:a", message: "m", note: "why" }), /\(note: why\)$/);
  assert.doesNotMatch(logLine("step", { actor: "agent:a", message: "m" }), /note/);
});

test("the send preview and the confirmed send", async () => {
  assert.match(sendPreview({ endpoint: "http://h:1", body: { model: "m" } }).note, /http:\/\/h:1/);
  const bodies = [];
  const api = createApi({ fetchImpl: async (_p, init) => (bodies.push(JSON.parse(init.body)), { ok: true, status: 202, json: async () => ({}) }) });
  await api.chatSend("c1", "hi");
  await api.chatSend("c1", "hi", true);
  assert.deepEqual(bodies, [{ text: "hi" }, { text: "hi", confirm: true }]);
});
