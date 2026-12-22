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

test("needs simulation: one line per item with the reasons, nothing when the report lists none", async () => {
  const { needsSimSection } = await import("../../src/copperlint/dashboard/static/signoff.js");
  assert.equal(needsSimSection({}), null);
  assert.equal(needsSimSection({ needs_sim: [] }), null);
  const item = {
    rule: "MS-DIG-AWAY", victim: "AIN", aggressor: "CLK", layers: ["F.Cu"], coupled_mm: 4.2, allow_mm: 5, gap_mm: 0.18,
    reasons: ["near_allowance", "sensitive_victim"], records: ["REC1"],
  };
  const s = needsSimSection({ needs_sim: [item] });
  assert.equal(s.lines.length, 1);
  assert.match(s.lines[0], /AIN \/ CLK on F\.Cu: 4\.2 mm coupled, gap 0\.18 mm, allowance 5 mm \(MS-DIG-AWAY\)/);
  assert.match(s.lines[0], /close to the allowance; sensitive net \(net_signals REC1\)/);
  assert.match(s.note, /does not judge them/);
});

test("Korean: the needs simulation texts exist and fill the placeholders", async () => {
  const { setLanguage } = await import("../../src/copperlint/dashboard/static/i18n.js");
  const { needsSimSection } = await import("../../src/copperlint/dashboard/static/signoff.js");
  setLanguage("ko");
  try {
    const s = needsSimSection({ needs_sim: [{ rule: "NOISE-3W", victim: "AN", aggressor: "CLK", layers: ["F.Cu"], coupled_mm: 10, allow_mm: 12.5, gap_mm: 0.3, reasons: ["near_allowance"] }] });
    assert.equal(s.title, "시뮬레이션 필요");
    assert.match(s.lines[0], /AN \/ CLK \(F\.Cu\): 10 mm 결합, 간격 0\.3 mm, 허용 12\.5 mm \(NOISE-3W\); 허용치에 가까움/);
  } finally {
    setLanguage("en");
  }
});
