import assert from "node:assert/strict";
import { test } from "node:test";
import { handColumns, handDelta, handPartNets, handTarget, handViewModel, mountPane } from "../../src/copperlint/dashboard/static/hand.js";
import {
  fpToBoard, handBin, handDimSet, handExtArrows, handRatsnest, handSelected, handTreeOrder, handZoomBox, handZoomStage,
} from "../../src/copperlint/dashboard/static/pure.js";

const meta = {
  frame: { origin_mm: [100, 50], mirror: false, view_box: [0, 0, 40, 20] },
  footprints: [
    { ref: "U1", id: "k1", bbox_mm: [110, 55, 114, 59] },
    { ref: "C1", id: "k2", bbox_mm: [116, 55, 118, 57] },
    { ref: "R9", id: "k9", bbox_mm: [130, 60, 132, 62] },
  ],
};

test("the Hand tab tree puts top groups holding an open hand group first, keeping each group's rows", () => {
  const rows = [
    { t: "c", id: "a", parent: null }, { t: "p", key: "p1", in: "a" },
    { t: "c", id: "b", parent: null }, { t: "c", id: "b1", parent: "b" }, { t: "p", key: "p2", in: "b1" },
    { t: "c", id: "c", parent: null },
    { t: "p", key: "loose" },
  ];
  const ids = (r) => r.map((x) => x.id ?? x.key);
  assert.deepEqual(ids(handTreeOrder(rows, [])), ["a", "p1", "b", "b1", "p2", "c", "loose"]);
  const index = [{ id: "b1", state: "open" }, { id: "c", state: "done" }];
  assert.deepEqual(ids(handTreeOrder(rows, index)), ["b", "b1", "p2", "a", "p1", "c", "loose"]);
  assert.deepEqual(ids(handTreeOrder(rows, [{ id: "c", state: "started" }, { id: "b1", state: "open" }])), ["b", "b1", "p2", "c", "a", "p1", "loose"]);
});

test("zoom box: region, else members, else staged body, padded 10 %; the whole board when nothing is known", () => {
  const detail = { rows: [{ t: "m", box_mm: [110, 55, 114, 59] }, { t: "m", box_mm: [116, 55, 118, 57] }] };
  assert.deepEqual(handZoomBox(detail, meta).map((v) => Math.round(v * 100) / 100), [109, 54, 119, 60]);
  assert.deepEqual(handZoomBox({ ...detail, region_box_mm: [100, 50, 120, 60] }, meta), [98, 49, 122, 61]);
  const body = [{ kind: "body", points_mm: [[0, 0], [10, 0], [10, 10]] }];
  assert.deepEqual(handZoomBox({ rows: [] }, meta, body), [-1, -1, 11, 11]);
  assert.deepEqual(handZoomBox({ rows: [] }, meta), [100, 50, 140, 70]);
  const st = handZoomStage(meta, [100, 50, 120, 60], { w: 400, h: 400 });
  assert.equal(st.width, 800); // 20 mm of the 40 mm picture fill 400 px
  assert.equal(st.left, 0);
  assert.equal(st.top, 0 + 100 * 0 + (400 - 200) / 2);
});

test("dimming: parts outside the group that meet the view", () => {
  assert.deepEqual(handDimSet(meta, new Set(["k1"]), [100, 50, 120, 60]).map((f) => f.ref), ["C1"]);
  assert.deepEqual(handDimSet(meta, ["k1"]).map((f) => f.ref), ["C1", "R9"]);
});

test("ratsnest: spanning tree per net, ties by ref and pad, rails skipped", () => {
  const nets = [
    { t: "n", net: "VCC", rail: true },
    { t: "n", net: "A", inner: [["U1", "2", 0, 0], ["C1", "1", 3, 0], ["R1", "1", 1, 0]] },
    { t: "n", net: "B", inner: [["U1", "3", 0, 0], ["C2", "1", 1, 0], ["C3", "1", -1, 0]] },
    { t: "n", net: "SOLO", inner: [["U1", "4", 0, 0]] },
  ];
  const lines = handRatsnest(nets).map((l) => `${l.net} ${l.from}-${l.to}`);
  assert.equal(lines.length, 4);
  // Net A: start C1 (first by ref); nearest is R1 (2) over U1 (3); then U1 joins R1 (1).
  assert.deepEqual(lines.slice(0, 2), ["A C1.1-R1.1", "A R1.1-U1.2"]);
  // Net B: start C2; C2-U1 and C2-C3 both at 1 and 2: U1 is nearer (1); then the tie C3-U1 (1)
  assert.deepEqual(lines.slice(2), ["B C2.1-U1.3", "B U1.3-C3.1"]);
  assert.deepEqual(handRatsnest(nets), handRatsnest(nets));
  const moved = handRatsnest([nets[1]], new Map([["R1", [10, 0]]])).map((l) => `${l.from}-${l.to}`);
  assert.deepEqual(moved, ["C1.1-U1.2", "C1.1-R1.1"]);
});

test("outside arrows: nearest pair, labelled, clipped to the view", () => {
  const nets = [
    { net: "SIG", inner: [["U1", "1", 0, 0], ["U1", "2", 5, 0]], ext: [{ ref: "U3", pad: "7", x_mm: 8, y_mm: 0 }] },
    { net: "VCC", rail: true },
    { net: "FAR", inner: [["U1", "3", 0, 0]], ext: [{ ref: "J1", pad: "1", x_mm: 100, y_mm: 0 }] },
  ];
  const [far, sig] = handExtArrows(nets, [-10, -10, 20, 10]);
  assert.equal(sig.label, "-> U3");
  assert.deepEqual(sig.from, [5, 0]);
  assert.deepEqual(sig.to, [8, 0]);
  assert.equal(sig.clipped, false);
  assert.equal(far.net, "FAR");
  assert.equal(far.clipped, true);
  assert.deepEqual(far.to, [20, 0]);
  assert.deepEqual(far.target, [100, 0]);
});

test("footprint-local points on the board, bottom side flips y", () => {
  const near = (a, b) => assert.ok(Math.abs(a[0] - b[0]) < 1e-9 && Math.abs(a[1] - b[1]) < 1e-9, `${a} != ${b}`);
  near(fpToBoard([10, 20, 0], 0, 1, 2), [11, 22]);
  near(fpToBoard([10, 20, 90], 0, 1, 0), [10, 19]);
  near(fpToBoard([10, 20, 0], 1, 1, 2), [11, 18]);
  near(fpToBoard([10, 20, 90], 1, 1, 2), [8, 19]);
});

test("the bin lists parts whose centre is off the outline; KiCad selection picks members", () => {
  const members = [{ ref: "A", key: "k1", box_mm: [1, 1, 3, 3] }, { ref: "B", key: "k2", box_mm: [50, 50, 52, 52] }, { ref: "C", key: "k3", pose: [-5, 0, 0] }];
  assert.deepEqual(handBin(members, [0, 0, 10, 10]).map((m) => m.ref), ["B", "C"]);
  assert.deepEqual(handBin(members, null), []);
  assert.deepEqual(handSelected(members, ["k2", "zz"]), ["k2"]);
  assert.deepEqual(handSelected([{ ref: "A", key: "k1" }], [], ["A"]), []);
});

const detail = {
  cluster: "g", eff: "person", state: "open", local: { hard: 1, soft: 2 }, findings: [{ id: "f", rule: "R", refs: ["U1"] }], counts: { members: 2 },
  rows: [
    { t: "m", ref: "U1", key: "k1", pose: [112, 57, 0], side: 0, box_mm: [110, 55, 114, 59] },
    { t: "m", ref: "C1", key: "k2", pose: [117, 56, 0], side: 0, box_mm: [116, 55, 118, 57] },
    { t: "n", i: 0, net: "A", inner: [["U1", "2", 113, 57], ["C1", "1", 116.5, 56]], ext: [{ ref: "R9", pad: "1", x_mm: 131, y_mm: 61 }] },
    { t: "n", i: 1, net: "GND", rail: true },
  ],
};

test("view model: stage zoomed on the group, dimming, ratsnest and arrows, marks", () => {
  const vm = handViewModel(detail, meta, [], { vp: { w: 400, h: 300 }, mode: "group", scale: 1, picked: new Set(["k2"]), kicad: new Set(["k1"]), outline: [100, 50, 140, 70] });
  assert.equal(vm.members.length, 2);
  assert.equal(vm.members[0].bad, true);
  assert.equal(vm.members[1].picked, true);
  assert.equal(vm.members[0].kicad, true);
  assert.deepEqual(vm.dim.map((f) => f.ref), []); // R9 is outside the zoomed view
  assert.equal(vm.ratsnest.length, 1);
  assert.equal(vm.arrows.length, 1);
  assert.equal(vm.arrows[0].clipped, true);
  assert.deepEqual(vm.bin, []);
  const whole = handViewModel(detail, meta, [], { vp: { w: 400, h: 300 }, mode: "board", scale: 1, outline: [100, 50, 140, 70] });
  assert.deepEqual(whole.dim.map((f) => f.ref), ["R9"]);
  assert.ok(whole.stage.width < vm.stage.width);
  assert.equal(handViewModel(null, meta, [], {}), null);
});

test("side panel data: nets of a part, score delta", () => {
  assert.deepEqual(handPartNets(detail, "U1"), [{ net: "A", rail: false, pads: ["2"], others: ["C1", "R9"] }]);
  assert.deepEqual(handDelta({ hard: 2, soft: 1 }, { hard: 1, soft: 1.5 }), { hard: -1, soft: 0.5 });
  assert.equal(handDelta(null, { hard: 0, soft: 0 }), null);
});

test("opening a row: a group inside a hand group opens its root, a part opens its group", () => {
  const index = new Map([["leaf", { id: "leaf", root: "top" }], ["top", { id: "top", state: "open" }]]);
  assert.deepEqual(handTarget(index, { t: "c", id: "leaf" }), { cid: "top", part: null });
  assert.deepEqual(handTarget(index, { t: "p", key: "k1", in: "leaf" }), { cid: "top", part: "k1" });
  assert.deepEqual(handTarget(index, { t: "c", id: "other" }), { cid: "other", part: null });
  assert.equal(handTarget(index, { t: "p", key: "x" }), null);
});

test("tree columns: group rows only, read from the index", () => {
  const index = new Map([["g", { id: "g", eff: "person", state: "started", on_board: 2, total: 3, hard: 0 }], ["k", { id: "k", eff: "person", root: "g", on_board: 1, total: 1, hard: 2 }]]);
  const cols = handColumns(() => index);
  assert.deepEqual(cols.map((c) => c.id), ["placement", "placed", "hard", "hand"]);
  const cell = (id, row) => cols.find((c) => c.id === id).cell(row);
  assert.equal(cell("placed", { t: "c", id: "g" }), "2/3");
  assert.equal(cell("hand", { t: "c", id: "g" }), "in progress");
  assert.equal(cell("hand", { t: "c", id: "k" }), "in g");
  assert.equal(cell("placed", { t: "p", key: "x" }), null);
  assert.equal(cell("placed", { t: "c", id: "none" }), null);
});

// A stand-in for the few DOM calls the pane makes.
class Fake {
  constructor(tag) {
    Object.assign(this, { tagName: tag.toUpperCase(), attrs: {}, kids: [], style: {}, listeners: {}, parentNode: null, textContent: "", className: "" });
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  append(...kids) { for (const k of kids) { if (k instanceof Fake) k.parentNode = this; this.kids.push(k); } }
  replaceChildren(...kids) { this.kids = []; this.append(...kids); }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  remove() { this.removed = true; }
  focus() { this.focused = true; }
  find(pred) { return pred(this) ? this : this.kids.map((k) => (k instanceof Fake ? k.find(pred) : null)).find(Boolean) ?? null; }
  count(pred) { return (pred(this) ? 1 : 0) + this.kids.reduce((n, k) => n + (k instanceof Fake ? k.count(pred) : 0), 0); }
}
globalThis.document = { createElement: (tag) => new Fake(tag), activeElement: null };

test("mountPane: opens a group, draws parts, picks a part and calls back, follows the KiCad selection", async () => {
  const box = new Fake("div");
  const picked = [];
  const calls = [];
  const api = {
    assembly: async (_s, kind, { cluster }) => { calls.push(`${kind}:${cluster}`); return detail; },
    boardMeta: async () => meta,
    assemblyShapes: async () => ({ shapes: [] }),
    boardSvgUrl: () => "board.svg",
  };
  const pane = mountPane(box, {
    idPrefix: "t", api, sid: () => "s1", info: () => ({ board: { outline_bbox_mm: [100, 50, 140, 70] } }), toast() {},
    onPickPart: (k) => picked.push(k), groupOf: (k) => (k === "other" ? "g2" : null), readOnly: true,
  });
  assert.equal(pane.current(), null);
  assert.equal(pane.hasDraft(), false);
  pane.open("g");
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(calls, ["hand:g"]);
  const parts = (n) => n.attrs?.class?.startsWith("hand-part");
  assert.equal(box.count(parts), 2);
  const u1 = box.find((n) => n.attrs?.["data-key"] === "k1");
  u1.listeners.click();
  assert.deepEqual(picked, ["k1"]);
  assert.equal(box.find((n) => n.attrs?.["data-key"] === "k1").attrs.class.includes("picked"), true);
  assert.match(box.find((n) => n.attrs?.id === "t-score").textContent, /HARD 1, SOFT 2/);
  pane.pickPart("k2");
  assert.equal(picked.length, 1); // a pick from outside does not call back
  pane.kicadSelection({ ids: ["other"] });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(pane.current(), "g2");
  pane.destroy();
});

test("mountPane: open() settles after the group is read; the background follows a changed member set", async () => {
  const box = new Fake("div");
  const urls = [];
  let rows = detail.rows;
  const api = {
    assembly: async () => ({ ...detail, rows }),
    boardMeta: async () => meta,
    assemblyShapes: async () => ({ shapes: [] }),
    boardSvgUrl: (_s, o) => { urls.push(o); return "board.svg"; },
  };
  const pane = mountPane(box, {
    idPrefix: "t2", api, sid: () => "s1", info: () => ({ board: { outline_bbox_mm: [100, 50, 140, 70] } }), toast() {},
    onPickPart() {}, groupOf: () => null, readOnly: true,
  });
  await pane.open("g");
  assert.notEqual(pane.detail(), null); // ready: no wait needed
  assert.equal(urls.length, 1);
  await pane.open("g");
  assert.equal(urls.length, 1);
  pane.refresh();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(urls.length, 1); // same members, same state: the picture stays
  rows = rows.filter((r) => r.key !== "k2"); // the plan moved a part out; the board did not change
  await new Promise((r) => setTimeout(r, 520));
  pane.refresh();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(urls.length, 2); // a new member set asks for a new background
  pane.destroy();
});
