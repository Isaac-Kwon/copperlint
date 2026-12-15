import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { setLanguage } from "../../src/copperlint/dashboard/static/i18n.js";
import {
  allowRequest, fixButtons, ghostBoxes, partMenuItems, previewLines, previewModel, waiveTarget,
} from "../../src/copperlint/dashboard/static/pure.js";

const meta = {
  frame: { origin_mm: [0, 0], mirror: false, view_box: [0, 0, 100, 50] },
  footprints: [
    { ref: "C1", id: "/c1", bbox_mm: [10, 10, 12, 11], locked: false },
    { ref: "U1", id: "/u1", bbox_mm: [20, 20, 30, 24], locked: true },
  ],
};

test("a placer preview becomes one model: moves, scores and new HARD findings", () => {
  const res = {
    start_state_hash: "sha256:a",
    preview: {
      moves: [{ ref: "C1", from_mm: [11, 10.5], to_mm: [14, 10.5], rot_from: 0, rot_to: 0, dist_mm: 3 }],
      score_before: { hard: 2, soft_cost: 10 }, score_after_est: { hard: 1, soft_cost: 8.5 },
      new_hard: [{ id: "x", rule: "HARD-OVERLAP", refs: ["C1", "U1"] }], would_raise_hard: false,
    },
  };
  const m = previewModel("place", res);
  assert.equal(m.hash, "sha256:a");
  assert.deepEqual(m.moves[0], { ref: "C1", from: [11, 10.5], to: [14, 10.5], rotFrom: 0, rotTo: 0, dist: 3 });
  assert.deepEqual([m.hardBefore, m.hardAfter, m.softAfter], [2, 1, 8.5]);
  const lines = previewLines(m);
  assert.match(lines[0], /^1 parts move; the farthest by 3 mm: C1$/);
  assert.match(lines[1], /^HARD 2 to 1; soft cost 10 to 8\.5/);
  assert.match(lines[2], /HARD-OVERLAP/);
  assert.deepEqual(previewLines(previewModel("place", { preview: { moves: [] } })), ["Nothing would move."]);
});

test("a fix preview joins every move of a part into one from-to", () => {
  const res = {
    state_hash_before: "sha256:b",
    resolved: [
      { moves: [{ ref: "C1", from: { x_mm: 1, y_mm: 1, rot_deg: 0 }, to: { x_mm: 2, y_mm: 1, rot_deg: 0 } }] },
      { moves: [{ ref: "C1", from: { x_mm: 2, y_mm: 1, rot_deg: 0 }, to: { x_mm: 4, y_mm: 1, rot_deg: 90 } }] },
    ],
    score_before: { hard: 1, soft_cost: 3 }, score_after: { hard: 0, soft_cost: 3 },
    violations: { new: [{ id: "n", rule: "DFA-SPACE", tier: "SOFT" }] }, would_raise_hard: false,
  };
  const m = previewModel("fix", res);
  assert.equal(m.moves.length, 1);
  assert.deepEqual([m.moves[0].from, m.moves[0].to, m.moves[0].rotTo, m.moves[0].dist], [[1, 1], [4, 1], 90, 3]);
  assert.equal(m.hash, "sha256:b");
  assert.deepEqual(m.newHard, []); // a new SOFT finding is not a HARD one
});

test("ghost boxes: where a part stands now and after, a quarter turn swaps the box", () => {
  const [g] = ghostBoxes(meta, [{ ref: "C1", from: [11, 10.5], to: [21, 10.5], rotFrom: 0, rotTo: 0 }], 200);
  assert.deepEqual(g.from, { left: 20, top: 20, width: 4, height: 2 });
  assert.deepEqual(g.to, { left: 40, top: 20, width: 4, height: 2 });
  const [t90] = ghostBoxes(meta, [{ ref: "C1", from: [11, 10.5], to: [11, 10.5], rotFrom: 0, rotTo: 90 }], 200);
  assert.deepEqual([t90.to.width, t90.to.height], [2, 4]);
  assert.deepEqual(ghostBoxes(meta, [{ ref: "ZZ", from: [0, 0], to: [1, 1] }], 200), []);
  assert.deepEqual(ghostBoxes(null, [{ ref: "C1", from: [0, 0], to: [1, 1] }], 200), []);
});

test("the fix button is offered for placement fixes and not for fixes that change copper", () => {
  const v = { fix: [{ tool: "move_inward", args: { ref: "C1" } }, { tool: "reroute_hint", args: {} }, { tool: "place_adjacent", args: { ref: "C2" } }] };
  assert.deepEqual(fixButtons(v).map((f) => [f.index, f.tool]), [[0, "move_inward"], [2, "place_adjacent"]]);
  assert.deepEqual(fixButtons({}), []);
});

test("only a SOFT finding with a limit it can set may be waived", () => {
  const ok = { tier: "SOFT", measured: 5.001, limit_source: { layer: "default", param: "max_distance_mm", keys: ["part:/a"] } };
  assert.equal(waiveTarget(ok).ok, true);
  assert.equal(waiveTarget({ ...ok, tier: "HARD" }).ok, false);
  assert.match(waiveTarget({ ...ok, limit_source: { layer: "instance", entry: "limits/E1", keys: ["part:/a"] } }).reason, /limits\/E1/);
  assert.equal(waiveTarget({ ...ok, limit_source: { layer: "default", keys: [] } }).ok, false);
  assert.equal(waiveTarget({ tier: "SOFT", measured: 1 }).ok, false);
  assert.equal(waiveTarget({ ...ok, measured: "x" }).ok, false);
});

test("the part menu offers four constraints and a lock; a locked part cannot be locked again", () => {
  const items = partMenuItems({ ref: "U1", locked: true });
  assert.deepEqual(items.map((i) => i.kind), ["keep_near_here", "keep_side", "keep_rotation", "next_to", "lock"]);
  assert.equal(items.at(-1).disabled, true);
  assert.equal(partMenuItems({ ref: "C1", locked: false }).at(-1).disabled, false);
  assert.equal(items[0].label, "Keep U1 near here");
});

test("the allow request needs a basis, a scope and a name; a cited basis carries its citation", () => {
  const form = { violation: "v", basis: "datasheet", scope: "pin", by: " A. B ", doc: "sha256:" + "a".repeat(64), page: "3", quote: " keep it open " };
  assert.deepEqual(allowRequest(form), { violation: "v", basis: "datasheet", scope: "pin", by: "A. B", citations: [{ quote: "keep it open", doc: form.doc, page: 3 }] });
  assert.equal(allowRequest({ ...form, by: "" }), null);
  assert.equal(allowRequest({ ...form, basis: "" }), null);
  const plain = allowRequest({ violation: "v", basis: "mechanical", scope: "part", by: "A", note: " the card edge overhangs ", doc: "IPC-4761", quote: "q" });
  assert.deepEqual(plain.citations, [{ quote: "q", ref_text: "IPC-4761" }]);
  assert.equal(plain.note, "the card edge overhangs");
  assert.equal(allowRequest({ ...form, within: "kz1" }).within, "kz1");
  assert.equal(allowRequest({ ...form, extra_cost: "10 USD" }), null); // a consequence names its process
  assert.deepEqual(allowRequest({ ...form, process: "filled and capped", extra_cost: "10 USD" }).consequence, { process: "filled and capped", extra_cost: "10 USD" });
});

test("Korean texts for the preview and the part menu", () => {
  setLanguage("ko");
  try {
    assert.equal(previewLines(previewModel("place", { preview: { moves: [] } }))[0], "움직이는 부품이 없습니다.");
    assert.equal(partMenuItems({ ref: "U1" })[1].label, "U1을(를) 이 면에 유지");
    assert.match(waiveTarget({ tier: "SOFT" }).reason, /한계/);
  } finally {
    setLanguage("en");
  }
});

test("element ids stay unique across the page and the window modules", () => {
  const dir = "src/copperlint/dashboard/static/";
  const files = ["index.html", "preview.js", "pending.js", "facts.js", "review.js", "why.js", "signoff.js"];
  const seen = new Map();
  for (const f of files) {
    const text = readFileSync(dir + f, "utf8");
    const ids = f.endsWith(".html") ? [...text.matchAll(/\bid="([^"$]+)"/g)] : [...text.matchAll(/\bid: "([a-z0-9-]+)"/g)];
    for (const [, id] of ids) {
      const where = seen.get(id);
      if (where && where !== f) assert.fail(`id ${id} is in ${where} and ${f}`);
      seen.set(id, f);
    }
  }
  assert.ok(seen.has("preview-bar") && seen.has("preview-apply") && seen.has("allow-confirm") && seen.has("waive-reason"));
});
