import assert from "node:assert/strict";
import { test } from "node:test";
import { createPlanDraft, DRAFT_MAX_OPS } from "../../src/copperlint/dashboard/static/plandraft.js";
import {
  planDissolveOps, planEditOps, planMergeOps, planMoveOps, planNewGroupOps, planNewId, planOrderOps, planTreeDiff,
  planUnassignOps, planUnmarkOps, reduce,
} from "../../src/copperlint/dashboard/static/pure.js";

const group = (id, extra = {}) => ({ t: "c", id, parent: null, kind: "block", order: 10, ...extra });
const part = (key, inside = null, extra = {}) => ({ t: "p", key, ref: key.slice(1).toUpperCase(), in: inside, ...extra });
const rows = [
  group("a"), part("/c1", "a"), group("a1", { parent: "a" }), part("/c2", "a1"),
  group("b", { order: 20 }), part("/c3", "b"), part("/r1"), part("/r2", null, { ok: "test point" }),
];
const move = (members, to) => ({ op: "move_members", members, to });

test("a new group takes loose parts, moves grouped ones out first and adopts picked groups", () => {
  assert.deepEqual(planNewGroupOps(rows, { id: "g-x", label: "X", domain: "power", parent: "b" }, { clusters: ["a1"], parts: ["/r1", "/c1", "/c2"] }), [
    move(["/c1"], null),
    { op: "add", id: "g-x", parent: "b", kind: "block", members: ["/r1", "/c1"], children: ["a1"] },
    { op: "set", cluster: "g-x", fields: { label: "X", domain: "power" } },
  ]);
  assert.deepEqual(planNewGroupOps(rows, { id: "g-y" }, { clusters: [], parts: [] }), []);
  assert.equal(planNewId(rows, "Power In"), "g-power-in");
  assert.equal(planNewId([...rows, group("g-c1")], "", "C1"), "g-c1-2");
});

test("member lists are sent sixty at a time", () => {
  const many = Array.from({ length: 130 }, (_, i) => part(`/p${i}`));
  const picks = { clusters: [], parts: many.map((r) => r.key) };
  const made = planNewGroupOps(many, { id: "g" }, picks);
  assert.deepEqual(made.map((o) => [o.op, o.members.length]), [["add", 60], ["move_members", 60], ["move_members", 10]]);
  assert.deepEqual(planMoveOps([group("z"), ...many], picks, "z").map((o) => o.members.length), [60, 60, 10]);
});

test("moves leave out what is already there or travels with a picked group", () => {
  const picks = { clusters: ["a", "a1"], parts: ["/c2", "/c3", "/r1"] };
  assert.deepEqual(planMoveOps(rows, picks, "b"), [{ op: "set_parent", cluster: "a", parent: "b" }, move(["/r1"], "b")]);
  assert.deepEqual(planMoveOps(rows, { clusters: ["a1"], parts: ["/c3", "/r1"] }, null), [
    { op: "set_parent", cluster: "a1", parent: null }, move(["/c3"], null),
  ]);
});

test("rename, merge, dissolve and order", () => {
  assert.deepEqual(planEditOps(group("a"), { label: "", kind: "block", domain: null, region: null, slack_mm: null, note: "" }), []);
  assert.deepEqual(planEditOps(group("a"), { label: "In", kind: "power", slack_mm: 0 }), [{ op: "set", cluster: "a", fields: { label: "In", kind: "power", slack_mm: 0 } }]);
  assert.deepEqual(planMergeOps("a", "b"), [{ op: "merge_into", cluster: "a", into: "b" }]);
  assert.deepEqual(planDissolveOps("a", "loose"), [{ op: "remove", cluster: "a", members_to: "loose" }]);
  const order = (cluster, value) => ({ op: "set", cluster, fields: { order: value } });
  assert.deepEqual(planOrderOps(rows, "b", -1), [order("b", 10), order("a", 20)]);
  assert.deepEqual(planOrderOps(rows, "a", -1), []);
  const equal = [group("x", { order: 0 }), group("y", { order: 0 }), group("z", { order: 30 })];
  assert.deepEqual(planOrderOps(equal, "y", -1), [order("y", 10), order("x", 20)]);
});

test("leaving parts out on purpose is two ops for grouped parts", () => {
  assert.deepEqual(planUnassignOps(rows, ["/c1", "/r1"], "spare"), [
    move(["/c1"], null), { op: "set_unassigned", members: ["/c1", "/r1"], ok: true, reason: "spare" },
  ]);
  assert.deepEqual(planUnmarkOps(rows, ["/r1", "/r2"]), [{ op: "set_unassigned", members: ["/r2"], ok: false }]);
});

test("the tree diff looks at a group's own fields and members", () => {
  const moved = rows.map((r) => (r.key === "/c3" ? { ...r, in: "a1" } : r.id === "a" ? { ...r, total: 9, check: ["lone"] } : r));
  assert.deepEqual([...planTreeDiff(rows, moved)].sort(), ["a1", "b"]);
});

/** A stand-in daemon: `set` ops change labels; an op on a missing group fails; a wrong doc hash is stale. */
function server() {
  const s = { doc: 0, rows: [group("a"), group("b")], review: { state: "none" }, sent: [] };
  const tree = (list, hash) => ({ head: { doc_hash: `d${s.doc}`, plan_hash: hash, review: s.review }, rows: list });
  const fail = (code, details = {}) => Object.assign(new Error(code), { code, details });
  s.readTree = async () => tree(s.rows, `p${s.doc}`);
  s.send = async (body) => {
    s.sent.push(body);
    if (body.expected_doc_hash !== `d${s.doc}`) throw fail("stale_plan");
    let list = s.rows;
    const results = body.ops.map((op) => {
      if (!list.some((r) => r.id === op.cluster)) return { ok: false, error: { message: `no cluster ${op.cluster}` } };
      list = list.map((r) => (r.id === op.cluster ? { ...r, ...op.fields } : r));
      return { ok: true };
    });
    if (results.some((r) => !r.ok)) throw fail("unknown_cluster", { results });
    if (!body.dry_run) {
      s.doc += 1;
      s.rows = list;
    }
    return { tree: tree(list, `p${s.doc}+${body.ops.length}`), plan_hash_after: `p${s.doc}+${body.ops.length}` };
  };
  return s;
}
const rename = (cluster, label) => () => ({ label: `rename ${cluster}`, ops: [{ op: "set", cluster, fields: { label } }] });
const memory = () => {
  let kept = null;
  return { load: () => (kept ? JSON.parse(kept) : null), save: (d) => { kept = d ? JSON.stringify(d) : null; } };
};
const labels = (draft) => draft.view().rows.map((r) => r.label ?? "");

test("steps are dry runs, undo and redo replay them, Save writes once", async () => {
  const s = server();
  s.review = { state: "reviewed", by: "Kim" };
  const draft = createPlanDraft({ send: s.send, readTree: s.readTree });
  await draft.refresh();
  await draft.gesture(rename("a", "A"));
  await draft.gesture(rename("b", "B"));
  assert.deepEqual(labels(draft), ["A", "B"]);
  assert.equal(draft.opCount(), 2);
  assert.equal(draft.reviewLost(), "Kim");
  await draft.undo();
  assert.deepEqual(labels(draft), ["A", ""]);
  await draft.redo();
  assert.deepEqual(labels(draft), ["A", "B"]);
  assert.ok(s.sent.every((b) => b.dry_run === true));
  assert.deepEqual(await draft.save(), { n: 2 });
  const last = s.sent.at(-1);
  assert.equal(last.dry_run, undefined);
  assert.deepEqual([last.expected_doc_hash, last.auto_seed, last.check, last.view, last.ops.length], ["d0", true, true, "tree", 2]);
  assert.equal(draft.dirty(), false);
  assert.equal(draft.reviewLost(), null);
});

test("undoing every step shows the stored tree without a request", async () => {
  const s = server();
  const draft = createPlanDraft({ send: s.send, readTree: s.readTree });
  await draft.refresh();
  await draft.gesture(rename("a", "A"));
  const count = s.sent.length;
  await draft.undo();
  assert.equal(s.sent.length, count);
  assert.deepEqual(labels(draft), ["", ""]);
});

test("a failing gesture is not added and the draft survives a reload", async () => {
  const s = server();
  const store = memory();
  const draft = createPlanDraft({ send: s.send, readTree: s.readTree, store });
  await draft.refresh();
  await draft.gesture(rename("a", "A"));
  const res = await draft.gesture(rename("gone", "G"));
  assert.equal(res.error, "no cluster gone");
  assert.equal(draft.opCount(), 1);
  const long = () => ({ label: "long", ops: Array(DRAFT_MAX_OPS).fill({ op: "set", cluster: "a", fields: {} }) });
  assert.equal((await draft.gesture(long)).code, "draft_full");

  const again = createPlanDraft({ send: s.send, readTree: s.readTree, store });
  assert.equal(again.stored(), true);
  await again.refresh();
  assert.deepEqual(labels(again), ["A", ""]);
  await again.discard();
  assert.equal(store.load(), null);
});

test("a changed plan: Save is refused, the steps are classified, only what the person drops goes", async () => {
  const s = server();
  s.rows = [group("a"), group("b"), group("c")];
  let asked = null;
  const draft = createPlanDraft({
    send: s.send,
    readTree: s.readTree,
    resolve: async (items) => {
      asked = items;
      return { drop: new Set() };
    },
  });
  await draft.refresh();
  await draft.gesture(rename("a", "A"));
  await draft.gesture(rename("b", "B"));
  await draft.gesture(rename("c", "C"));
  s.doc += 1; // someone else renames b and removes c
  s.rows = [group("a"), group("b", { label: "theirs" })];

  assert.deepEqual(await draft.save(), { stale: true });
  assert.deepEqual(asked.map((x) => [x.index, !!x.error, x.changed]), [[1, false, true], [2, true, true]]);
  assert.equal(s.rows[1].label, "theirs"); // nothing written
  assert.equal(draft.opCount(), 3); // the kept conflict stays
  assert.equal(draft.held().length, 1);
  assert.deepEqual(labels(draft), ["A", "B"]);
  assert.equal((await draft.save()).code, "draft_held");

  await draft.drop(new Set([2]));
  assert.equal(draft.held().length, 0);
  assert.deepEqual(await draft.save(), { n: 2 });
});

test("a gesture on a stale draft rebases and runs again; dropped steps are gone", async () => {
  const s = server();
  const draft = createPlanDraft({ send: s.send, readTree: s.readTree, resolve: async (items) => ({ drop: new Set(items.map((x) => x.index)) }) });
  await draft.refresh();
  await draft.gesture(rename("a", "A"));
  s.doc += 1;
  s.rows = [group("a", { label: "theirs" }), group("b")];
  assert.deepEqual(await draft.gesture(rename("b", "B")), {});
  assert.deepEqual(labels(draft), ["theirs", "B"]);
  assert.equal(draft.opCount(), 1);
});

test("a hold change reloads the views without touching the run summary", () => {
  const info = { assembly: { plan_hash: "h" } };
  const model = { active: "s1", infos: { s1: info } };
  assert.deepEqual(reduce(model, "assembly", { session: "s1", holds: true }, ""), ["assembly"]);
  assert.deepEqual(info.assembly, { plan_hash: "h" });
});
