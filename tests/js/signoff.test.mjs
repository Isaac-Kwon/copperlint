import assert from "node:assert/strict";
import { test } from "node:test";
import { signoffSections, signoffStatus } from "../../src/copperlint/dashboard/static/signoff.js";

const page = {
  counts: { hard: 1, soft_cost: 2.5 },
  top: { hard: [{ rule: "HARD-OVERLAP", refs: ["U1", "U2"], hint: "overlap" }], soft: [] },
  allowed: [{ rule: "VIA-IN-PAD", refs: ["U3"], basis: "datasheet", entry: "limits/A", consequence: { process: "filled vias" } }],
  waivers: [{ entry: "limits/W", by: "A. Person", at: "2026-12-01T00:00:00Z" }],
  unchecked_citations: [{ entry: "limits/C", doc: "ds", page: 3, quote: "q" }],
  thresholds: [{ name: "assemble_min_parts", value: 80, source: "default (heuristic)" }],
  files: { dru: { path: "b.kicad_dru", present: true, hash: "0123", edited: false }, written: [{ kind: "export", path: "out/b.kicad_pcb" }], created: [] },
};

test("every section lists what the page holds", () => {
  const defaults = [{ rule: "PROX-DECAP", param: "max_mm", value: 3, source: "(heuristic)" }];
  const lines = Object.fromEntries(signoffSections(page, defaults).map((s) => [s.id, s.lines.join("\n")]));
  assert.match(lines.hard, /HARD-OVERLAP U1, U2/);
  assert.match(lines.allowed, /datasheet .*filled vias/);
  assert.match(lines.waivers, /limits\/W/);
  assert.match(lines.citations, /p\. 3/);
  assert.match(lines.defaults, /PROX-DECAP\.max_mm = 3[\s\S]*assemble_min_parts = 80/);
  assert.match(lines.files, /0123[\s\S]*export: out\/b\.kicad_pcb/);
});

test("the status line says why a sign-off is stale", () => {
  const signed = { by: "A", at: "2026-12-01T00:00:00Z", current: false, stale_reason: "attestations_changed" };
  assert.match(signoffStatus(signed), /attestations changed/);
  assert.match(signoffStatus(null), /Not signed off/);
});
