import assert from "node:assert/strict";
import { test } from "node:test";
import { checkText, fetchTree, mountTree } from "../../src/copperlint/dashboard/static/plan.js";
import {
  planAncestors, planCounts, planGroupParts, planPick, planPool, planSelectionText, planTreeRows,
} from "../../src/copperlint/dashboard/static/pure.js";

const rows = [
  { t: "c", id: "pwr", parent: null, label: "Power", own: 1, total: 3 },
  { t: "p", key: "/s/u1", ref: "U1", in: "pwr", value: "LDO", sheet: "aaaa" },
  { t: "c", id: "in", parent: "pwr", label: "Input", own: 2, total: 2, check: ["lone", "misplaced:2"] },
  { t: "p", key: "/s/c1", ref: "C1", in: "in", value: "10u", sheet: "aaaa" },
  { t: "p", key: "/s/c2", ref: "C2", in: "in", value: "100n", sheet: "aaaa" },
  { t: "c", id: "io", parent: null, label: "IO", own: 0, total: 0 },
  { t: "p", key: "/r1", ref: "R1", value: "1k", fp: "R_0402", sheet: "root" },
  { t: "p", key: "/s/c3", ref: "C3", value: "100n", fp: "C_0402", sheet: "aaaa", ok: "test point" },
  { t: "p", key: "fp:h1", ref: "H1", value: "Hole", fp: "MountingHole" },
];
const sheets = [{ sheet: "root", name: "Root" }, { sheet: "aaaa", name: "Supply" }];
const ids = (list) => list.map((r) => r.rid ?? r.key ?? r.id);

test("tree rows keep the response order and carry their place", () => {
  const all = planTreeRows(rows);
  assert.deepEqual(ids(all), ["pwr", "/s/u1", "in", "/s/c1", "/s/c2", "io"]);
  assert.deepEqual(all.map((r) => [r.level, r.setsize, r.posinset]), [[1, 2, 1], [2, 2, 1], [2, 2, 2], [3, 2, 1], [3, 2, 2], [1, 2, 2]]);
  assert.deepEqual(ids(planTreeRows(rows, { collapsed: new Set(["in"]) })), ["pwr", "/s/u1", "in", "io"]);
  assert.deepEqual(ids(planTreeRows(rows, { showParts: false })), ["pwr", "in", "io"]);
  assert.deepEqual(ids(planTreeRows(rows, { filter: (r) => r.ref === "C2" })), ["pwr", "in", "/s/c2"]);
  assert.deepEqual(planGroupParts(rows, "pwr"), ["/s/u1", "/s/c1", "/s/c2"]);
  assert.deepEqual([...planAncestors(rows, new Set(["/s/c1"]))].sort(), ["in", "pwr"]);
});

test("the pool groups loose parts, board-only parts last", () => {
  const view = (by, text) => planPool(rows, sheets, { by, text }).map((r) => (r.t === "h" ? `#${r.label}:${r.n}` : r.ref));
  assert.deepEqual(view("sheet"), ["#Root:1", "R1", "#Supply:1", "C3", "#Only on the board:1", "H1"]);
  assert.deepEqual(view("kind"), ["#Capacitors:1", "C3", "#Resistors:1", "R1", "#Only on the board:1", "H1"]);
  assert.deepEqual(view("value"), ["#1k:1", "R1", "#100n:1", "C3", "#Only on the board:1", "H1"]);
  assert.deepEqual(view("package"), ["#C_0402:1", "C3", "#R_0402:1", "R1", "#Only on the board:1", "H1"]);
  assert.deepEqual(view("sheet", "test point"), ["#Supply:1", "C3"]);
  assert.equal(planPool(rows, sheets).find((r) => r.ref === "C3").ok, "test point");
});

test("picks: plain, ctrl and shift", () => {
  const visible = ["a", "b", "c", "d"];
  let s = planPick(new Set(), "b", {}, visible, null);
  assert.deepEqual([...s.picks], ["b"]);
  assert.deepEqual([...planPick(s.picks, "b", {}, visible, s.anchor).picks], []);
  assert.deepEqual([...planPick(s.picks, "d", { shift: true }, visible, s.anchor).picks], ["b", "c", "d"]);
  s = planPick(s.picks, "d", { ctrl: true }, visible, s.anchor);
  assert.deepEqual([...s.picks], ["b", "d"]);
  assert.equal(s.anchor, "d");
});

test("bar, counts and check texts", () => {
  assert.equal(planSelectionText({ source: "here", parts: 7, groups: 1 }), "Picked here: 7 parts, 1 group");
  assert.equal(planSelectionText({ source: "kicad", parts: 6, at: "14:02:31" }), "Selected in KiCad: 6 parts, at 14:02:31");
  assert.equal(planSelectionText({ source: "here" }), "Nothing picked");
  assert.match(planCounts({ counts: { clusters: 3, parts: 9, loose: 3 } }), /^Groups: 3\. Parts: 9/);
  assert.equal(checkText("misplaced:2"), "parts that fit another group (2)");
});

test("fetchTree reads every page and restarts once on an expired cursor", async () => {
  let expired = false;
  const api = {
    async assembly(_id, kind, { cursor }) {
      assert.equal(kind, "tree");
      if (!cursor) return { kind, plan_hash: "h", rows: [rows[0]], page: { next_cursor: "n" } };
      if (!expired) {
        expired = true;
        throw Object.assign(new Error("expired"), { code: "cursor_expired" });
      }
      return { kind, rows: [rows[1]], page: { next_cursor: null } };
    },
  };
  const doc = await fetchTree(api, "s1");
  assert.equal(doc.head.plan_hash, "h");
  assert.deepEqual(doc.rows, [rows[0], rows[1]]);
});

// A stand-in for the few DOM calls the tree makes.
class Fake {
  constructor(tag) {
    Object.assign(this, { tagName: tag.toUpperCase(), attrs: {}, kids: [], style: {}, listeners: {}, parentNode: null, textContent: "" });
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  append(...kids) {
    for (const k of kids) {
      if (k instanceof Fake) k.parentNode = this;
      this.kids.push(k);
    }
  }
  replaceChildren(...kids) { this.kids = []; this.append(...kids); }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  removeEventListener(type) { delete this.listeners[type]; }
  contains(n) { return n === this || this.kids.some((k) => k instanceof Fake && k.contains(n)); }
  focus() { globalThis.document.activeElement = this; }
  text() { return this.textContent + this.kids.map((k) => (k instanceof Fake ? ` ${k.text()}` : k)).join(""); }
}
globalThis.document = { createElement: (tag) => new Fake(tag), activeElement: null };

test("mountTree: order, extra column, row click, filter, keys", () => {
  const box = new Fake("div");
  const clicks = [];
  const activated = [];
  let picks = null;
  let filtering = false;
  const tree = mountTree(box, {
    idPrefix: "x", label: "X", rows: () => rows, collapsed: new Set(), showParts: true, pickable: true,
    columns: [{ id: "n", header: "N", cell: (row) => `col-${row.id}` }],
    filter: (row) => !filtering || row.ref === "C2",
    onRowClick: (row) => clicks.push(row.rid),
    onRowActivate: (row) => activated.push(row.rid),
    onPick: (p) => { picks = p; },
  });
  const node = (id) => box.kids.find((n) => n.attrs.id === id);
  assert.deepEqual(box.kids.map((n) => n.attrs.id), ["x-c-pwr", "x-p-/s/u1", "x-c-in", "x-p-/s/c1", "x-p-/s/c2", "x-c-io"]);
  assert.match(node("x-c-pwr").text(), /col-pwr/);
  assert.equal(node("x-c-pwr").attrs.tabindex, "0");

  box.listeners.click({ target: node("x-c-in") });
  assert.deepEqual(clicks, ["in"]);
  assert.deepEqual(picks, { clusters: ["in"], parts: [] });

  const key = (id, k, mods = {}) => {
    const e = { key: k, target: node(id), stopped: false, preventDefault() {}, stopPropagation() { this.stopped = true; }, ...mods };
    box.listeners.keydown(e);
    return e;
  };
  key("x-c-in", "ArrowDown", { shiftKey: true });
  assert.deepEqual(picks, { clusters: ["in"], parts: ["/s/c1"] });
  key("x-p-/s/c1", "Enter");
  assert.deepEqual(activated, ["/s/c1"]);
  key("x-p-/s/c1", "a", { ctrlKey: true });
  assert.deepEqual(picks.parts, ["/s/u1", "/s/c1", "/s/c2"]);
  assert.equal(key("x-c-in", "j").stopped, true);
  key("x-c-in", "ArrowLeft");
  assert.equal(node("x-c-in").attrs["aria-expanded"], "false");
  key("x-c-in", "Escape");
  assert.deepEqual(picks, { clusters: [], parts: [] });

  key("x-c-in", "ArrowRight");
  filtering = true;
  tree.update();
  assert.deepEqual(box.kids.map((n) => n.attrs.id), ["x-c-pwr", "x-c-in", "x-p-/s/c2"]);
  tree.setPicks({ parts: ["/s/c2"] });
  assert.equal(node("x-p-/s/c2").attrs["aria-selected"], "true");
  tree.destroy();
  assert.equal(box.kids.length, 0);
});
