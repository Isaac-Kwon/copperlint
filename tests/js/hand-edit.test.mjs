import assert from "node:assert/strict";
import { mock, test } from "node:test";
import { initHand, loadHandIndex, mountPane, renderHand } from "../../src/copperlint/dashboard/static/hand.js";
import {
  HAND_MAX_ACTIONS, handActions, handAlign, handBaseOf, handDistribute, handDraftParse, handGhosts, handNewDraft, handPoses,
  handPushStep, handRebase, handRedo, handRotate, handRowCol, handSnap, handStale, handUndo,
} from "../../src/copperlint/dashboard/static/pure.js";

// ---- pure ------------------------------------------------------------------------------------------------------

const rows = [
  { t: "m", ref: "U1", key: "k1", pose: [112, 57, 0], box_mm: [110, 55, 114, 59] },
  { t: "m", ref: "C1", key: "k2", pose: [117, 56, 90], box_mm: [116, 55, 118, 57] },
  { t: "m", ref: "R1", key: "k3", pose: [120, 56, 0], box_mm: [119, 55, 121, 57] },
];
const base = handBaseOf(rows);

test("the base is int nm and mdeg, once", () => {
  assert.deepEqual(base.k1, [112000000, 57000000, 0]);
  assert.deepEqual(base.k2, [117000000, 56000000, 90000]);
  assert.deepEqual(handBaseOf([{ t: "m", key: "a", pose: [0.1 + 0.2, 1, 270] }]).a, [300000, 1000000, -90000]);
});

test("one step per gesture; a new step clears undone; undo and redo", () => {
  let d = handNewDraft("g", base);
  d = handPushStep(d, "move", { k1: [113000000, 57000000, 0] });
  d = handPushStep(d, "move", { k2: [118000000, 56000000, 90000] });
  assert.equal(d.steps.length, 2);
  d = handUndo(d);
  assert.equal(d.steps.length, 1);
  assert.equal(d.undone.length, 1);
  d = handRedo(d);
  assert.equal(d.steps.length, 2);
  d = handUndo(handUndo(d));
  assert.equal(d.undone.length, 2);
  d = handPushStep(d, "move", { k3: [121000000, 56000000, 0] });
  assert.deepEqual([d.steps.length, d.undone.length], [1, 0]);
  assert.equal(handPushStep(d, "move", { k3: [121000000, 56000000, 0] }), d); // no change, no step
});

test("handActions: last pose per key, base-equal keys dropped, sorted, mm 6 dp and deg 3 dp, only move_to", () => {
  let d = handNewDraft("g", base);
  d = handPushStep(d, "a", { k3: [121000000, 56000000, 0], k1: [112500000, 57000000, 0] });
  d = handPushStep(d, "b", { k1: [112123457, 57000000, 1234] });
  d = handPushStep(d, "c", { k2: [118000000, 56000000, 90000] });
  d = handPushStep(d, "d", { k2: [117000000, 56000000, 90000] }); // back to the base
  const acts = handActions(d);
  assert.deepEqual(acts.map((a) => a.args.id), ["k1", "k3"]);
  assert.ok(acts.every((a) => a.tool === "move_to"));
  assert.deepEqual(acts[0].args, { id: "k1", x_mm: 112.123457, y_mm: 57, rot_deg: 1.234 });
  assert.deepEqual(handActions(handNewDraft("g", base)), []);
  assert.equal(HAND_MAX_ACTIONS, 400);
});

test("snap in nm, rotation about the picks' centre, absolute rotation in the pose", () => {
  assert.equal(handSnap(112345678, 100000), 112300000);
  assert.equal(handSnap(-49999, 100000), 0);
  assert.ok(Object.is(handSnap(-49999, 100000), 0));
  const one = handRotate([{ key: "k1", pose: [112000000, 57000000, 0], box: [110e6, 55e6, 114e6, 59e6] }], 90000);
  assert.deepEqual(one.k1, [112000000, 57000000, 90000]); // one part: about its origin
  const two = handRotate([
    { key: "a", pose: [0, 0, 0], box: [-1e6, -1e6, 1e6, 1e6] },
    { key: "b", pose: [4e6, 0, 0], box: [3e6, -1e6, 5e6, 1e6] },
  ], 90000, 100000);
  assert.deepEqual([two.a, two.b], [[2e6, 2e6, 90000], [2e6, -2e6, 90000]]); // a turn to the left on a y-down board
  const back = handRotate([{ key: "a", pose: [0, 0, 170000], box: [0, 0, 1, 1] }], 20000);
  assert.equal(back.a[2], -170000); // brought to (-180, 180]
});

const items = [
  { key: "b", pose: [10e6, 0, 0], box: [9e6, -1e6, 11e6, 1e6] },
  { key: "a", pose: [0, 3e6, 0], box: [-1e6, 2e6, 1e6, 4e6] },
  { key: "c", pose: [30e6, 1e6, 0], box: [28e6, 0, 32e6, 2e6] },
];

test("align, distribute, row and column are deterministic and on the grid", () => {
  const g = 100000;
  const left = handAlign(items, "left", g);
  assert.equal(left.b[0] - 1e6, -1e6); // box lefts all at -1 mm: origin x = -1 mm + 1 mm
  assert.equal(left.c[0] - 2e6, -1e6);
  assert.equal(left.a, undefined); // already there
  assert.deepEqual(handAlign([...items].reverse(), "top", g), handAlign(items, "top", g));
  const dist = handDistribute(items, "h", g);
  assert.deepEqual(Object.keys(dist), ["b"]); // the outer two stay
  assert.equal(dist.b[0] % g, 0);
  const row = handRowCol(items, "row", g, 250000);
  for (const p of Object.values(row)) assert.ok(p[0] % g === 0 && p[1] % g === 0);
  assert.deepEqual(handRowCol([...items].reverse(), "row", g, 250000), row);
  // the gap between neighbouring boxes is kept (rounding only grows it)
  const at = (it) => (row[it.key] ?? it.pose);
  const sorted = ["a", "b", "c"].map((k) => items.find((i) => i.key === k));
  for (let i = 1; i < sorted.length; i++) {
    const prev = sorted[i - 1];
    const cur = sorted[i];
    const prevRight = prev.box[2] + (at(prev)[0] - prev.pose[0]);
    const curLeft = cur.box[0] + (at(cur)[0] - cur.pose[0]);
    assert.ok(curLeft - prevRight >= 250000, `${curLeft - prevRight}`);
  }
  assert.deepEqual(handRowCol([...items].reverse(), "col", g, 0), handRowCol(items, "col", g, 0));
  // ties are broken by key
  const tie = [
    { key: "z", pose: [0, 0, 0], box: [0, 0, 1e6, 1e6] },
    { key: "y", pose: [0, 0, 0], box: [0, 0, 1e6, 1e6] },
  ];
  assert.deepEqual(handRowCol(tie, "row", 0, 0), handRowCol([...tie].reverse(), "row", 0, 0));
  assert.deepEqual(Object.keys(handRowCol(tie, "row", 0, 0)), ["z"]);
});

test("stale: a moved key is listed, the others stay; keys that left are dropped; a quiet draft is rebased", () => {
  let d = handNewDraft("g", base, { state: "s0" });
  d = handPushStep(d, "m", { k1: [113e6, 57e6, 0], k2: [118e6, 56e6, 90000], k3: [121e6, 56e6, 0] });
  const moved = rows.map((r) => (r.key === "k2" ? { ...r, pose: [117.5, 56, 90] } : r));
  const st = handStale(d, moved);
  assert.deepEqual(st.changed.map((c) => c.key), ["k2"]);
  assert.deepEqual(st.same, ["k1", "k3"]);
  assert.equal(st.quiet, false);
  const mine = handRebase(d, st.base, st.left, { state: "s1" });
  assert.deepEqual(handActions(mine).map((a) => a.args.id), ["k1", "k2", "k3"]);
  const theirs = handRebase(d, st.base, ["k2"], { state: "s1" });
  assert.deepEqual(handActions(theirs).map((a) => a.args.id), ["k1", "k3"]);
  assert.equal(theirs.base_state_hash, "s1");
  const gone = handStale(d, rows.filter((r) => r.key !== "k3"));
  assert.deepEqual(gone.left, ["k3"]);
  assert.equal(handStale(d, rows).quiet, true);
  assert.deepEqual(handDraftParse(JSON.stringify({ ...d, v: 2 })), { draft: null, dropped: true });
  assert.equal(handDraftParse(null).draft, null);
  assert.equal(handDraftParse(JSON.stringify(d)).draft.cluster, "g");
});

test("ghosts: the board's pose plus the move, by ref", () => {
  const result = { preview: { moves: [
    { ref: "U1", from_mm: [112, 57], to_mm: [115.5, 58], rot_from: 0, rot_to: 90 },
    { ref: "X9", from_mm: [0, 0], to_mm: [1, 1], rot_from: 0, rot_to: 0 },
  ] } };
  const g = handGhosts(result, rows, base);
  assert.deepEqual(g.map((x) => [x.key, x.pose]), [["k1", [115.5e6, 58e6, 90000]]]);
  // U1 moved on the board after the job started (its centre is no longer at from_mm): no ghost
  const moved = rows.map((r) => (r.key === "k1" ? { ...r, box_mm: [110.5, 55, 114.5, 59] } : r));
  assert.deepEqual(handGhosts(result, moved, handBaseOf(moved)), []);
});

// ---- the pane --------------------------------------------------------------------------------------------------

class Fake {
  constructor(tag) {
    Object.assign(this, { tagName: tag.toUpperCase(), attrs: {}, kids: [], style: {}, listeners: {}, parentNode: null, textContent: "", className: "" });
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  append(...kids) { for (const k of kids) { if (k instanceof Fake) k.parentNode = this; this.kids.push(k); } }
  replaceChildren(...kids) { this.kids = []; this.append(...kids); }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  remove() { this.removed = true; if (this.parentNode) this.parentNode.kids = this.parentNode.kids.filter((k) => k !== this); }
  focus() { this.focused = true; }
  find(pred) { return pred(this) ? this : this.kids.map((k) => (k instanceof Fake ? k.find(pred) : null)).find(Boolean) ?? null; }
  count(pred) { return (pred(this) ? 1 : 0) + this.kids.reduce((n, k) => n + (k instanceof Fake ? k.count(pred) : 0), 0); }
  text() { return this.textContent + this.kids.map((k) => (k instanceof Fake ? k.text() : String(k))).join(" "); }
}
const byId = (root, id) => root.find((n) => n.attrs?.id === id);
const byKey = (root, key) => root.find((n) => n.attrs?.["data-key"] === key && n.attrs?.class?.startsWith("hand-part"));
globalThis.document = { createElement: (tag) => new Fake(tag), activeElement: null };

const META = {
  frame: { origin_mm: [100, 50], mirror: false, view_box: [0, 0, 40, 20] },
  footprints: [
    { ref: "U1", id: "k1", bbox_mm: [110, 55, 114, 59] }, { ref: "C1", id: "k2", bbox_mm: [116, 55, 118, 57] },
    { ref: "R1", id: "k3", bbox_mm: [119, 55, 121, 57] }, { ref: "L1", id: "k4", bbox_mm: [123, 55, 125, 57] },
  ],
};
const memberRows = (over = {}) => [
  { t: "m", ref: "U1", key: "k1", pose: [112, 57, 0], side: 0, box_mm: [110, 55, 114, 59], ...over.k1 },
  { t: "m", ref: "C1", key: "k2", pose: [117, 56, 0], side: 0, box_mm: [116, 55, 118, 57], held: true, ...over.k2 },
  { t: "m", ref: "R1", key: "k3", pose: [120, 56, 0], side: 0, box_mm: [119, 55, 121, 57], ...over.k3 },
  { t: "m", ref: "L1", key: "k4", pose: [124, 56, 0], side: 0, box_mm: [123, 55, 125, 57], locked: true, ...over.k4 },
  { t: "m", ref: "P1", key: "k5", pose: [200, 200, 0], side: 0, box_mm: [199, 199, 201, 201], ...over.k5 },
];
const detailOf = (over = {}) => ({
  cluster: "g", eff: "person", state: "open", state_hash: "sha256:aaa", plan_hash: "sha256:ppp", local: { hard: 0, soft: 1 },
  findings: [], counts: { members: 5, on_board: 4, held: 1, locked: 1 }, rows: memberRows(), ...over,
});
class ApiError extends Error {
  constructor(code, message = code, details = {}) {
    super(message);
    Object.assign(this, { code, details });
  }
}
const fakeStorage = () => {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), map: m };
};
const flush = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); };
const DRAFT = "copperlint-hand-draft:s1";

function setup(over = {}) {
  const box = new Fake("div");
  const calls = [];
  const toasts = [];
  const storage = over.storage ?? fakeStorage();
  const state = { detail: over.detail ?? detailOf(), sid: "s1", mode: "live" };
  const reply = (name, fn) => async (...a) => {
    calls.push({ name, body: a[1] ?? a[0] });
    return fn(...a);
  };
  const api = {
    assembly: reply("assembly", async () => state.detail),
    boardMeta: async () => META,
    assemblyShapes: async () => ({ shapes: [] }),
    boardSvgUrl: () => "board.svg",
    handPreview: reply("handPreview", async () => ({ delta: { hard: 0, soft_cost: -0.5 }, violations: { new: [] }, would_raise_hard: false })),
    handApply: reply("handApply", async () => ({ applied: true })),
    handDone: reply("handDone", async () => ({ done: true, hold: ["k1", "k2"], release: [] })),
    handState: reply("handState", async () => ({})),
    handSuggest: reply("handSuggest", async () => ({ job: "j1" })),
    job: reply("job", async () => ({ status: "done", result: { start_state_hash: state.detail.state_hash, preview: { moves: [
      { ref: "U1", from_mm: [112, 57], to_mm: [114, 57], rot_from: 0, rot_to: 0 },
      { ref: "R1", from_mm: [120, 56], to_mm: [120, 58], rot_from: 0, rot_to: 90 },
    ], delta: { hard: 0, soft_cost: -1 } } } })),
    cancelJob: reply("cancelJob", async () => ({})),
    select: reply("select", async () => ({})),
    assemblyOverlays: reply("assemblyOverlays", async () => ({})),
    placeApply: reply("placeApply", async () => ({})),
    ...over.api,
  };
  const win = { listeners: new Set(), addEventListener(t, f) { this.listeners.add(f); }, removeEventListener(t, f) { this.listeners.delete(f); } };
  const pane = mountPane(box, {
    idPrefix: "t", api, sid: () => state.sid, info: () => ({ mode: state.mode, board: { outline_bbox_mm: [100, 50, 140, 70] } }),
    toast: (text, bad) => toasts.push([text, !!bad]), onPickPart() {}, groupOf: () => null, storage, win,
    groupRow: (cid) => ({ id: cid, label: `Label ${cid}` }), ...over.opts,
  });
  const canvas = byId(box, "t-canvas");
  const key = (k, extra = {}) => canvas.listeners.keydown({ key: k, preventDefault() { this.pd = true; }, stopPropagation() { this.sp = true; }, ...extra });
  const press = (k, extra = {}) => {
    const e = { key: k, pd: false, sp: false, preventDefault() { this.pd = true; }, stopPropagation() { this.sp = true; }, ...extra };
    canvas.listeners.keydown(e);
    return e;
  };
  const click = (id) => byId(box, id).listeners.click();
  const part = (k) => byKey(box, k);
  const names = () => calls.map((c) => c.name);
  const drag = (k, from, to, extra = {}) => {
    canvas.listeners.pointerdown({ target: part(k), clientX: from[0], clientY: from[1], button: 0, ...extra });
    const steps = 12;
    for (let i = 1; i <= steps; i++) canvas.listeners.pointermove({ clientX: from[0] + ((to[0] - from[0]) * i) / steps, clientY: from[1] + ((to[1] - from[1]) * i) / steps, ...extra });
    return () => canvas.listeners.pointerup({ clientX: to[0], clientY: to[1], ...extra });
  };
  const draft = () => JSON.parse(storage.getItem(DRAFT) ?? "null");
  return { box, pane, api, calls, toasts, storage, state, win, canvas, press, click, part, names, drag, draft };
}
const openGroup = async (h) => {
  await h.pane.open("g");
  await flush();
};
const poseOf = (h, k) => {
  const d = h.draft();
  return d ? handPoses(d)[k] : null;
};

test("AC1/2: a drag is one step however many moves, snapped to the grid; Alt does not snap; Esc during a drag pushes none", async () => {
  const h = setup();
  await openGroup(h);
  const up = h.drag("k1", [200, 200], [260, 233]);
  assert.equal(h.draft(), null); // nothing yet: the step comes at the end
  up();
  const d = h.draft();
  assert.equal(d.steps.length, 1);
  const p = handPoses(d).k1;
  assert.ok(p[0] > base.k1[0] && p[0] % 100000 === 0 && p[1] % 100000 === 0, String(p));
  // the picked group part follows, locked parts do not
  const again = h.drag("k1", [260, 233], [300, 233]);
  again();
  assert.equal(h.draft().steps.length, 2);
  // Alt: no snap
  const free = h.drag("k3", [400, 150], [431, 150], { altKey: true });
  free();
  assert.notEqual(poseOf(h, "k3")[0] % 100000, 0);
  // Esc during a drag
  const n = h.draft().steps.length;
  h.drag("k3", [431, 150], [500, 190]);
  h.press("Escape");
  h.canvas.listeners.pointerup({ clientX: 500, clientY: 190 });
  assert.equal(h.draft().steps.length, n);
  // a new step clears undone
  h.press("z", { ctrlKey: true });
  assert.equal(h.draft().undone.length, 1);
  h.press("ArrowRight");
  assert.equal(h.draft().undone.length, 0);
});

test("AC2: arrows nudge one grid step, Shift ten; R / Shift+R turn 90 deg; P-rot sets the angle", async () => {
  const h = setup();
  await openGroup(h);
  h.part("k1").listeners.click();
  const x0 = base.k1[0];
  const e = h.press("ArrowRight");
  assert.ok(e.pd && e.sp);
  assert.equal(poseOf(h, "k1")[0], x0 + 100000);
  h.press("ArrowDown", { shiftKey: true });
  assert.equal(poseOf(h, "k1")[1], base.k1[1] + 1000000);
  h.press("r");
  assert.equal(poseOf(h, "k1")[2], 90000);
  h.press("R", { shiftKey: true });
  h.press("R", { shiftKey: true });
  assert.equal(poseOf(h, "k1")[2], -90000);
  const rot = byId(h.box, "t-rot");
  rot.value = "45.5";
  rot.listeners.change();
  assert.equal(poseOf(h, "k1")[2], 45500);
  assert.equal(h.draft().steps.length, 6);
  // two parts turn about the centre of their boxes
  h.part("k3").listeners.click({ shiftKey: true });
  const before = poseOf(h, "k3");
  h.press("r");
  const after = poseOf(h, "k3");
  assert.notDeepEqual(after.slice(0, 2), before.slice(0, 2));
  assert.equal(after[2], 90000);
});

test("AC2: the grid is chosen in P-grid and remembered", async () => {
  const h = setup();
  await openGroup(h);
  const grid = byId(h.box, "t-grid");
  grid.value = "500000";
  grid.listeners.change();
  assert.equal(h.storage.getItem("copperlint-hand-grid"), "500000");
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  assert.equal(poseOf(h, "k1")[0], base.k1[0] + 500000);
  const again = setup({ storage: h.storage });
  await openGroup(again);
  again.part("k1").listeners.click();
  again.press("ArrowRight");
  assert.equal(handPoses(JSON.parse(h.storage.getItem(DRAFT))).k1[0], base.k1[0] + 1000000);
});

test("AC6: locked parts never move, held ones do; F explains and pushes no step", async () => {
  const h = setup();
  await openGroup(h);
  h.part("k4").listeners.click();
  h.press("ArrowRight");
  assert.equal(h.draft(), null);
  assert.match(byId(h.box, "t-msg").textContent, /locked in KiCad/);
  h.drag("k4", [10, 10], [90, 90])();
  assert.equal(h.draft(), null);
  h.part("k2").listeners.click();
  h.press("ArrowLeft");
  assert.equal(poseOf(h, "k2")[0], 117e6 - 100000);
  const steps = h.draft().steps.length;
  const e = h.press("F", { shiftKey: true });
  assert.ok(e.pd);
  assert.match(byId(h.box, "t-msg").textContent, /Flip the part in KiCad/);
  assert.equal(h.draft().steps.length, steps);
  // both picked: the locked one is skipped, the other moves
  h.part("k4").listeners.click({ shiftKey: true });
  h.press("ArrowUp");
  assert.equal(handPoses(h.draft()).k4[1], 56e6); // unchanged
});

test("AC4: align, spread, row and column buttons push one step on the picks", async () => {
  const h = setup();
  await openGroup(h);
  h.part("k1").listeners.click();
  h.part("k2").listeners.click({ shiftKey: true });
  h.part("k3").listeners.click({ shiftKey: true });
  h.click("t-align-bottom");
  assert.equal(h.draft().steps.length, 1);
  h.click("t-dist-h");
  h.click("t-row");
  h.click("t-col");
  const d = h.draft();
  assert.ok(d.steps.length >= 3);
  for (const s of d.steps) for (const p of Object.values(s.moves)) assert.ok(p[0] % 100000 === 0 && p[1] % 100000 === 0, JSON.stringify(p));
});

test("AC5: undo / redo keys, the draft survives a reload and is kept per session", async () => {
  const h = setup();
  await openGroup(h);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  h.press("ArrowRight");
  h.press("z", { ctrlKey: true });
  assert.equal(h.draft().steps.length, 1);
  h.press("y", { ctrlKey: true });
  assert.equal(h.draft().steps.length, 2);
  h.press("z", { ctrlKey: true });
  h.press("Z", { ctrlKey: true, shiftKey: true });
  assert.equal(h.draft().steps.length, 2);
  assert.equal(h.pane.hasDraft(), true);
  // a reload: a new pane on the same storage
  const next = setup({ storage: h.storage, detail: detailOf({ state_hash: "sha256:aaa" }) });
  assert.equal(next.pane.hasDraft(), true);
  await openGroup(next);
  assert.equal(poseOf(next, "k1")[0], base.k1[0] + 200000);
  assert.match(byId(next.box, "t-count").textContent, /2 changes not applied/);
  // another session sees none
  next.state.sid = "s2";
  assert.equal(next.pane.hasDraft(), false);
  // a draft of another version is dropped with a toast
  const old = fakeStorage();
  old.setItem(DRAFT, JSON.stringify({ v: 9, cluster: "g", base: {}, steps: [], undone: [] }));
  const third = setup({ storage: old });
  assert.equal(third.pane.hasDraft(), false);
  assert.equal(old.getItem(DRAFT), null);
  assert.equal(third.toasts.length, 1);
});

test("AC7/8: nothing is written before Apply; the quiet preview comes 300 ms after the last gesture, one in flight", async () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const h = setup();
    await openGroup(h);
    h.part("k1").listeners.click();
    h.press("ArrowRight");
    h.press("ArrowRight");
    mock.timers.tick(299);
    assert.equal(h.names().filter((n) => n === "handPreview").length, 0);
    h.press("ArrowRight"); // supersedes: the timer starts again
    mock.timers.tick(299);
    assert.equal(h.names().filter((n) => n === "handPreview").length, 0);
    mock.timers.tick(1);
    await flush();
    assert.equal(h.names().filter((n) => n === "handPreview").length, 1);
    assert.match(byId(h.box, "t-pv").text(), /Preview: HARD 0, SOFT -0.5/);
    // a gesture while a request is in flight: the late reply is ignored, one new request follows
    let release;
    h.api.handPreview = async () => {
      h.calls.push({ name: "handPreview" });
      await new Promise((r) => { release = r; });
      return { delta: { hard: 9, soft_cost: 0 }, violations: { new: [] } };
    };
    h.press("ArrowRight");
    mock.timers.tick(300);
    await flush();
    const inFlight = h.names().filter((n) => n === "handPreview").length;
    h.press("ArrowRight");
    mock.timers.tick(300);
    await flush();
    assert.equal(h.names().filter((n) => n === "handPreview").length, inFlight); // still one in flight
    h.api.handPreview = async () => {
      h.calls.push({ name: "handPreview" });
      return { delta: { hard: 0, soft_cost: 3 }, violations: { new: [] } };
    };
    release();
    await flush();
    assert.equal(h.names().filter((n) => n === "handPreview").length, inFlight + 1);
    assert.doesNotMatch(byId(h.box, "t-pv").text(), /HARD \+9/);
    // P-preview forces one
    h.click("t-preview");
    await flush();
    assert.equal(h.names().filter((n) => n === "handPreview").length, inFlight + 2);
    // no write so far
    assert.equal(h.names().includes("handApply"), false);
    assert.equal(h.names().includes("placeApply"), false);
  } finally {
    mock.timers.reset();
  }
});

test("AC7/9: Apply is the only write; success clears the draft, toasts and reloads", async () => {
  const h = setup();
  await openGroup(h);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  h.press("ArrowRight");
  h.click("t-discard");
  assert.equal(h.draft(), null);
  h.press("ArrowRight");
  h.press("ArrowRight");
  const reads = h.names().filter((n) => n === "assembly").length;
  const e = h.press("Enter", { ctrlKey: true });
  assert.ok(e.pd);
  await flush();
  const apply = h.calls.filter((c) => c.name === "handApply");
  assert.equal(apply.length, 1);
  assert.equal(apply[0].body.cluster, "g");
  assert.deepEqual(apply[0].body.actions, [{ tool: "move_to", args: { id: "k1", x_mm: 112.2, y_mm: 57, rot_deg: 0 } }]);
  assert.equal(apply[0].body.expected_state_hash, "sha256:aaa");
  assert.equal(h.draft(), null);
  assert.equal(h.pane.hasDraft(), false);
  assert.deepEqual(h.toasts.at(-1), ["Applied 1 moves (one KiCad undo step)", false]);
  assert.ok(h.names().filter((n) => n === "assembly").length > reads);
  assert.equal(h.names().includes("placeApply"), false);
  assert.equal(h.win.listeners.size, 0); // beforeunload is off again
});

test("AC9: would_raise_hard lists the findings and marks them; kicad_busy offers a retry; hand_scope offers Discard", async () => {
  let mode = "raise";
  const h = setup({ api: { handApply: async () => {
    if (mode === "raise") throw new ApiError("would_raise_hard", "refused", { hard_before: 0, hard_after: 2, new_hard: [{ id: "v1", rule: "R-EDGE", refs: ["U1"] }] });
    if (mode === "busy") throw new ApiError("kicad_busy", "busy");
    if (mode === "scope") throw new ApiError("hand_scope", "G is already done");
    return { applied: true };
  } } });
  await openGroup(h);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  await h.click("t-apply");
  await flush();
  assert.match(byId(h.box, "t-msg").textContent, /raise HARD from 0 to 2: R-EDGE U1/);
  assert.ok(byKey(h.box, "k1").attrs.class.includes("bad"));
  assert.equal(h.pane.hasDraft(), true);
  mode = "busy";
  await h.click("t-apply");
  await flush();
  assert.ok(byId(h.box, "t-retry"));
  mode = "ok";
  await byId(h.box, "t-retry").listeners.click();
  await flush();
  assert.equal(h.pane.hasDraft(), false);
  mode = "scope";
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  await h.click("t-apply");
  await flush();
  assert.match(byId(h.box, "t-msg").textContent, /G is already done/);
  assert.equal(h.pane.hasDraft(), true); // kept
  byId(h.box, "t-scope-discard").listeners.click();
  assert.equal(h.pane.hasDraft(), false);
});

test("AC10: a stale draft lists the part moved on the board; Keep mine is the default; others stay silently", async () => {
  const storage = fakeStorage();
  let d = handNewDraft("g", handBaseOf(memberRows()), { state: "sha256:old", plan: "sha256:ppp" });
  d = handPushStep(d, "m", { k1: [113e6, 57e6, 0], k2: [118e6, 56e6, 0], k3: [121e6, 56e6, 0] });
  storage.setItem(DRAFT, JSON.stringify(d));
  const moved = detailOf({ state_hash: "sha256:new", rows: memberRows({ k2: { pose: [117.5, 56, 0] } }) });
  const h = setup({ storage, detail: moved });
  await openGroup(h);
  const dlg = byId(h.box, "t-stale-dlg");
  assert.ok(dlg);
  assert.match(dlg.text(), /C1/);
  assert.doesNotMatch(dlg.text(), /U1|R1/);
  assert.ok(byId(h.box, "t-stale-mine").focused); // the default
  byId(h.box, "t-stale-mine").listeners.click();
  await flush();
  const kept = h.draft();
  assert.equal(kept.base_state_hash, "sha256:new");
  assert.deepEqual(handActions(kept).map((a) => a.args.id), ["k1", "k2", "k3"]);
  assert.equal(byId(h.box, "t-stale-dlg"), null);
  // Take the board's: the key leaves the draft
  const st2 = fakeStorage();
  st2.setItem(DRAFT, JSON.stringify(d));
  const g = setup({ storage: st2, detail: moved });
  await openGroup(g);
  byId(g.box, "t-stale-board").listeners.click();
  await flush();
  assert.deepEqual(handActions(JSON.parse(st2.getItem(DRAFT))).map((a) => a.args.id), ["k1", "k3"]);
  // a key that left the group is dropped and listed
  const st3 = fakeStorage();
  st3.setItem(DRAFT, JSON.stringify(d));
  const left = setup({ storage: st3, detail: detailOf({ state_hash: "sha256:new", rows: memberRows().filter((r) => r.key !== "k3") }) });
  await openGroup(left);
  assert.match(byId(left.box, "t-stale-dlg").text(), /k3/);
  byId(left.box, "t-stale-mine").listeners.click();
  await flush();
  assert.deepEqual(handActions(JSON.parse(st3.getItem(DRAFT))).map((a) => a.args.id), ["k1", "k2"]);
});

test("AC10: when no key changed the draft is rebased and the apply retried once, never a second time", async () => {
  let n = 0;
  const h = setup({ api: { handApply: async () => {
    n++;
    throw new ApiError("stale_state", "changed");
  } } });
  await openGroup(h);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  h.state.detail = detailOf({ state_hash: "sha256:bbb" });
  await h.click("t-apply");
  await flush();
  assert.equal(n, 2); // once, and once more silently
  assert.equal(byId(h.box, "t-stale-dlg"), null);
  assert.equal(h.draft().base_state_hash, "sha256:bbb");
  assert.ok(h.toasts.some(([text]) => /checked again/.test(text)));
  assert.equal(h.pane.hasDraft(), true);
});

test("AC11/12: Suggest, Tidy and stage start a job; ghosts enter the draft only through Use", async () => {
  const h = setup();
  await openGroup(h);
  byId(h.box, "t-seed").value = "7";
  byId(h.box, "t-mine").checked = true;
  await h.click("t-suggest");
  await flush();
  const start = h.calls.find((c) => c.name === "handSuggest").body;
  assert.deepEqual([start.mode, start.seed, start.may_move_mine, start.cluster], ["arrange", 7, true, "g"]);
  assert.equal(h.pane.hasDraft(), false); // nothing in the draft
  assert.ok(byId(h.box, "t-use-U1") && byId(h.box, "t-use-R1"));
  assert.equal(h.box.count((n) => n.attrs?.class === "hand-ghost"), 2);
  assert.match(byId(h.box, "t-sug").text(), /Score change: HARD 0, SOFT -1/);
  byId(h.box, "t-use-U1").listeners.click();
  byId(h.box, "t-use-R1").listeners.click();
  const d = h.draft();
  assert.equal(d.steps.length, 2);
  assert.deepEqual(handActions(d).map((a) => [a.args.id, a.args.x_mm, a.args.y_mm, a.args.rot_deg]), [["k1", 114, 57, 0], ["k3", 120, 58, 90]]);
  assert.equal(h.names().includes("handApply"), false);
  // Use all: one step
  h.click("t-discard");
  await h.click("t-tidy");
  await flush();
  assert.equal(h.calls.filter((c) => c.name === "handSuggest").at(-1).body.mode, "tidy");
  byId(h.box, "t-use-all").listeners.click();
  assert.equal(h.draft().steps.length, 1);
  assert.equal(handActions(h.draft()).length, 2);
  h.click("t-discard");
  await h.click("t-stage");
  await flush();
  assert.equal(h.calls.filter((c) => c.name === "handSuggest").at(-1).body.mode, "stage");
  assert.equal(h.pane.hasDraft(), false);
});

test("AC11: Cancel calls the job cancel route; a result from another base goes through the stale check first", async () => {
  let status = "running";
  const h = setup({ api: { job: async () => ({ status }) } });
  await openGroup(h);
  await h.click("t-suggest");
  await flush();
  assert.ok(!byId(h.box, "t-suggest-cancel").hidden);
  await h.click("t-suggest-cancel");
  await flush();
  assert.deepEqual(h.calls.find((c) => c.name === "cancelJob").body, "j1");
  status = "done";
  // a draft on an old base: a result with another base hash opens the stale check before the ghosts
  const storage = fakeStorage();
  let d = handNewDraft("g", handBaseOf(memberRows()), { state: "sha256:aaa", plan: "sha256:ppp" });
  d = handPushStep(d, "m", { k1: [113e6, 57e6, 0] });
  storage.setItem(DRAFT, JSON.stringify(d));
  const g = setup({ storage, api: { job: async () => ({ status: "done", result: { start_state_hash: "sha256:zzz", preview: { moves: [{ ref: "R1", from_mm: [120, 56], to_mm: [121, 56], rot_from: 0, rot_to: 0 }] } } }) } });
  await openGroup(g);
  g.state.detail = detailOf({ state_hash: "sha256:aaa", rows: memberRows({ k1: { pose: [112.5, 57, 0] } }) });
  await g.click("t-suggest");
  await flush();
  assert.ok(byId(g.box, "t-stale-dlg"));
  byId(g.box, "t-stale-mine").listeners.click();
  await flush();
  assert.ok(byId(g.box, "t-use-R1"));
});

test("AC13: Done is blocked by a draft; hand_hard opens the dialog; hand_incomplete lists refs; success says what is held", async () => {
  let mode = "hard";
  const h = setup({ api: { handDone: async (_s, body) => {
    h.calls.push({ name: "handDone", body });
    if (mode === "hard" && !body.anyway) throw new ApiError("hand_hard", "hard", { findings: [{ rule: "R-EDGE", refs: ["U1"] }] });
    if (mode === "incomplete") throw new ApiError("hand_incomplete", "off", { refs: ["P1"] });
    return { done: true, hold: ["k1", "k2"], release: ["k3"] };
  } } });
  await openGroup(h);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  await h.click("t-done");
  assert.equal(h.names().includes("handDone"), false);
  assert.match(byId(h.box, "t-msg").textContent, /Apply or discard/);
  h.click("t-discard");
  h.click("t-done");
  await flush();
  const dlg = byId(h.box, "t-done-dlg");
  assert.match(dlg.text(), /R-EDGE U1/);
  assert.match(dlg.text(), /keeps these findings in the report/);
  byId(h.box, "t-done-keep").listeners.click();
  await flush();
  assert.equal(h.calls.filter((c) => c.name === "handDone").length, 1);
  h.click("t-done");
  await flush();
  byId(h.box, "t-done-anyway").listeners.click();
  await flush();
  const sent = h.calls.filter((c) => c.name === "handDone");
  assert.deepEqual(sent.map((c) => c.body.anyway), [false, false, true]);
  assert.match(h.toasts.at(-1)[0], /2 parts are now held, 1 holds released/);
  mode = "incomplete";
  await h.click("t-done");
  await flush();
  assert.match(byId(h.box, "t-msg").textContent, /Not every part is placed: P1/);
  assert.equal(byId(h.box, "t-done-dlg"), null);
});

test("AC14: opening another group with a draft asks Apply / Discard / Stay; leaving keeps it and the page asks before unload", async () => {
  const h = setup();
  await openGroup(h);
  assert.equal(h.win.listeners.size, 0);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  assert.equal(h.win.listeners.size, 1); // armed only while a draft exists
  const p = h.pane.open("g2");
  await flush();
  assert.ok(byId(h.box, "t-switch-dlg"));
  byId(h.box, "t-switch-stay").listeners.click();
  await p;
  assert.equal(h.pane.current(), "g");
  assert.equal(h.pane.hasDraft(), true);
  const q = h.pane.open("g2");
  await flush();
  byId(h.box, "t-switch-discard").listeners.click();
  await q;
  assert.equal(h.pane.current(), "g2");
  assert.equal(h.draft(), null);
  assert.equal(h.win.listeners.size, 0);
  // Apply first
  const a = setup();
  await openGroup(a);
  a.part("k1").listeners.click();
  a.press("ArrowRight");
  const r = a.pane.open("g2");
  await flush();
  byId(a.box, "t-switch-apply").listeners.click();
  await r;
  assert.ok(a.names().includes("handApply"));
  assert.equal(a.pane.current(), "g2");
  // no draft: no dialog
  const none = setup();
  await openGroup(none);
  await none.pane.open("g2");
  assert.equal(byId(none.box, "t-switch-dlg"), null);
});

test("AC14: the mark on the tab follows the draft (onDraft)", async () => {
  let n = 0;
  const h = setup({ opts: { onDraft: () => n++ } });
  await openGroup(h);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  assert.ok(n >= 1);
  h.click("t-discard");
  assert.ok(n >= 2);
  assert.equal(h.pane.hasDraft(), false);
});

test("AC15: Edit in KiCad, the slot overlay, Take over, Reopen and Let the AI", async () => {
  const h = setup();
  await openGroup(h);
  await h.click("t-kicad");
  assert.deepEqual(h.calls.find((c) => c.name === "select").body, { cluster: "g", zoom: true });
  await h.click("t-overlay");
  assert.deepEqual(h.calls.find((c) => c.name === "assemblyOverlays").body, { show: true, focus: "g" });
  h.click("t-ai");
  await flush();
  const dlg = byId(h.box, "t-ai-dlg");
  assert.match(dlg.text(), /Your holds on 1 parts stay/);
  byId(h.box, "t-ai-no").listeners.click();
  await flush();
  assert.equal(h.names().includes("handState"), false);
  h.click("t-ai");
  await flush();
  byId(h.box, "t-ai-yes").listeners.click();
  await flush();
  assert.deepEqual(h.calls.find((c) => c.name === "handState").body, { cluster: "g", to: "ai" });
  // an AI group: Take over; a done group: Reopen
  const t = setup({ detail: detailOf({ eff: "ai", state: undefined }) });
  await openGroup(t);
  assert.ok(!byId(t.box, "t-takeover").hidden);
  await t.click("t-takeover");
  await flush();
  assert.deepEqual(t.calls.find((c) => c.name === "handState").body, { cluster: "g", to: "open" });
  const d = setup({ detail: detailOf({ state: "done" }) });
  await openGroup(d);
  assert.ok(!byId(d.box, "t-reopen").hidden);
  await d.click("t-reopen");
  await flush();
  assert.deepEqual(d.calls.find((c) => c.name === "handState").body, { cluster: "g", to: "open" });
  // nothing moves on an AI group or a done group
  t.part("k1").listeners.click();
  t.press("ArrowRight");
  assert.equal(t.pane.hasDraft(), false);
});

test("AC16: the canvas is a keyboard application; [ and ] step through the parts; Enter in the bin places the part", async () => {
  const h = setup();
  await openGroup(h);
  assert.equal(h.canvas.attrs.tabindex, "0");
  assert.equal(h.canvas.attrs.role, "application");
  assert.equal(h.canvas.attrs["aria-label"], "Group Label g: placement editor");
  const desc = byId(h.box, h.canvas.attrs["aria-describedby"]);
  assert.match(desc.textContent, /Ctrl\+Enter applies/);
  h.part("k1").listeners.click();
  for (const k of ["r", "ArrowLeft", "z", "Escape"]) {
    const e = h.press(k, k === "z" ? { ctrlKey: true } : {});
    assert.ok(e.pd && e.sp, k);
  }
  h.part("k1").listeners.click();
  h.press("]");
  assert.ok(byKey(h.box, "k2").attrs.class.includes("picked"));
  h.press("[");
  h.press("[");
  assert.ok(byKey(h.box, "k3").attrs.class.includes("picked")); // natural ref order C1 L1 P1 R1 U1, wrapping
  // the bin lists P1 (off the board); Enter places it at the view centre, snapped
  const item = h.box.find((n) => n.className === "hand-bin-item" && n.attrs["data-key"] === "k5");
  assert.ok(item);
  const steps = h.draft().steps.length;
  const e = { key: "Enter", preventDefault() {}, stopPropagation() { this.sp = true; } };
  item.listeners.keydown(e);
  assert.ok(e.sp);
  const p = poseOf(h, "k5");
  assert.ok(p[0] % 100000 === 0 && p[1] % 100000 === 0, String(p));
  assert.equal(h.draft().steps.length, steps + 1);
});

test("AC7: gestures, a preview, Suggest, Use and Discard write nothing; only Apply does", async () => {
  const h = setup();
  await openGroup(h);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  h.press("r");
  await h.click("t-preview");
  await flush();
  await h.click("t-suggest");
  await flush();
  byId(h.box, "t-use-all").listeners.click();
  h.click("t-discard");
  await flush();
  const writes = ["handApply", "handDone", "handState", "placeApply", "select", "assemblyOverlays"];
  assert.deepEqual(h.names().filter((n) => writes.includes(n)), []);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  h.press("Enter", { ctrlKey: true });
  await flush();
  assert.deepEqual(h.names().filter((n) => writes.includes(n)), ["handApply"]);
});

test("AC3: more than 400 actions are refused here with a message", async () => {
  const storage = fakeStorage();
  const baseMap = {};
  const moves = {};
  for (let i = 0; i < 401; i++) {
    baseMap[`p${String(i).padStart(3, "0")}`] = [i * 1e6, 0, 0];
    moves[`p${String(i).padStart(3, "0")}`] = [i * 1e6 + 1e6, 0, 0];
  }
  const d = { ...handNewDraft("g", baseMap, { state: "sha256:aaa", plan: "sha256:ppp" }), steps: [{ label: "m", moves }] };
  storage.setItem(DRAFT, JSON.stringify(d));
  const h = setup({ storage });
  await openGroup(h);
  await h.click("t-apply");
  assert.equal(h.names().includes("handApply"), false);
  assert.match(byId(h.box, "t-msg").textContent, /401 parts; at most 400/);
});

test("the read-only pane (Plan tab) has no bar and does not edit", async () => {
  const h = setup({ opts: { readOnly: true } });
  await openGroup(h);
  assert.equal(byId(h.box, "t-bar"), null);
  h.part("k1").listeners.click();
  h.press("ArrowRight");
  assert.equal(h.pane.hasDraft(), false);
  assert.equal(h.canvas.attrs.role, "group");
});

// ---- the Hand tab index (the first read) -------------------------------------------------------------------------

test("the Hand tab: a read for another session no longer swallows the read asked for meanwhile", async () => {
  const els = new Map();
  const get = (id) => {
    if (!els.has(id)) els.set(id, Object.assign(new Fake("div"), { hidden: false }));
    return els.get(id);
  };
  const saved = globalThis.document;
  globalThis.document = { createElement: (tag) => new Fake(tag), getElementById: get, activeElement: null };
  try {
    let sid = "a";
    const gates = {};
    const api = {
      assembly: (s) => new Promise((resolve, reject) => {
        gates[s] = { resolve: () => resolve({ kind: "hand", rows: [{ id: `row-${s}`, state: "open" }], open: [], waiting: false }), reject };
      }),
      boardMeta: async () => META, assemblyShapes: async () => ({ shapes: [] }), boardSvgUrl: () => "x",
    };
    const tree = { update() {}, setPicks() {}, focus() {} };
    initHand({
      api, sid: () => sid, info: () => ({ mode: "live" }), toast() {}, setTab() {}, checkText: (c) => c,
      tree: { mountTree: () => tree, fetchTree: async () => ({ rows: [], head: null }) },
    });
    get("p-hand").hidden = false;
    renderHand(); // session a: its read is slow
    assert.equal(get("hand-loading").hidden, false); // not read yet: not "no plan"
    assert.equal(get("hand-none").hidden, true);
    sid = "b";
    renderHand(); // the session changed while a's read is out
    gates.a.resolve();
    await flush();
    assert.ok(gates.b, "the read of the new session was asked for after the old one ended");
    gates.b.resolve();
    await flush();
    assert.equal(get("hand-body").hidden, false);
    assert.equal(get("hand-none").hidden, true);
    assert.equal(get("hand-loading").hidden, true);
    // no plan: said once the read has ended
    sid = "c";
    renderHand();
    gates.c.reject(Object.assign(new Error("no plan"), { code: "no_plan" }));
    await flush();
    assert.equal(get("hand-none").hidden, false);
    assert.match(get("hand-none").textContent, /no assembly plan yet/);
    await loadHandIndex();
  } finally {
    globalThis.document = saved;
  }
});
