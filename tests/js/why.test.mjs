import assert from "node:assert/strict";
import { test } from "node:test";
import { heuristicDefaults, inactiveRules, jobRows, limitSource, summaryRows } from "../../src/copperlint/dashboard/static/why.js";

const body = {
  ruleset: {
    priority_profile: "default",
    priority_weights: { P2: 3, P1: 9, P3: 1 },
    rules: {
      "PROX-DECAP": {
        status: "ran",
        tier: "SOFT",
        params: {
          max_mm: { value: 3, source: "typical practice (heuristic)" },
          via_mm: { value: 1, source: "typical practice (heuristic)", origin: "board" },
          pitch_mm: { value: 2, source: "data sheet" },
        },
      },
      ISLAND: { status: "ran", tier: "SOFT", params: { gap_mm: { value: 1.5, source: "layout note" } } },
      "ESD-CAP": { status: "not_applicable", tier: "SOFT", reason: "no budget", params: { max_pf: { value: 0, source: "(heuristic)" } } },
      "AREA": { status: "skipped", tier: "SOFT", params: {} },
    },
  },
  fab_applied: { min_gap_mm: { value: 0.2, unit: "mm", level: "preferred", source: "JLCPCB, retrieved 2026-01-01", profile: "2 layer" } },
  overrides: [
    { entry: "limits/ISL_5V", rule: "ISLAND", param: "gap_mm", key: "part:/u1", value: 4, unit: "mm", state: "applied", cited: true, citations: [{ doc: "ds", page: 7 }], source: "the data sheet" },
    { entry: "limits/ISL_STALE", rule: "ISLAND", param: "gap_mm", key: "part:/u2", value: 5, unit: "mm", state: "stale", cited: false, citations: [], source: "" },
  ],
  summary: {
    manual: { unattested: 1, attested: 0, stale: 0, failed: 0 },
    overrides: { applied: 1, stale: 1 },
    coverage: { catalog_rows: 10, checked: 7, manual: 1, ratio: 0.7 },
    excluded_nets: ["GND"],
    unknowns: [
      { kind: "role", detail: "no value", refs: ["R1"] },
      { kind: "height", detail: "unknown height", refs: ["J1"] },
      { kind: "height", detail: "unknown height", refs: ["J2"] },
    ],
  },
  manual: [{ item: "M-1", tier: "MANUAL", title: "Check it", state: "unattested", how_to_check: "Look" }],
};

test("the limit source of a finding, by layer", () => {
  const base = { rule: "ISLAND", limit: 1.5, unit: "mm" };
  const def = limitSource({ ...base, limit_source: { param: "gap_mm", layer: "default" } }, body);
  assert.deepEqual([def.layer, def.value, def.source, def.entry, def.cited], ["default", "1.5", "layout note", "", null]);
  const inst = limitSource({ ...base, limit: 4, limit_source: { param: "gap_mm", layer: "instance", entry: "limits/ISL_5V", key: "part:/u1", cited: true } }, body);
  assert.deepEqual([inst.entry, inst.source, inst.cited, inst.citations], ["limits/ISL_5V", "the data sheet", true, [{ doc: "ds", page: 7 }]]);
  const fab = limitSource({ rule: "ISLAND", limit: 0.2, unit: "mm", limit_source: { param: "min_gap_mm", layer: "fab" } }, body);
  assert.deepEqual([fab.level, fab.profile, fab.source], ["preferred", "2 layer", "JLCPCB, retrieved 2026-01-01"]);
  assert.equal(limitSource({ rule: "ISLAND" }, body), null);
});

test("rules that did not run, sorted, with their reason", () => {
  assert.deepEqual(inactiveRules(body).map((r) => [r.rule, r.status, r.reason]), [["AREA", "skipped", ""], ["ESD-CAP", "not_applicable", "no budget"]]);
  assert.deepEqual(inactiveRules(null), []);
});

test("heuristic defaults of the rules that ran, with the findings that used them", () => {
  const found = [
    { id: "a", rule: "PROX-DECAP", limit_source: { param: "max_mm", layer: "default" } },
    { id: "b", rule: "PROX-DECAP", limit_source: { param: "max_mm", layer: "instance" } },
  ];
  assert.deepEqual(heuristicDefaults(body, found).map((r) => [r.rule, r.param, r.value, r.used_by]), [["PROX-DECAP", "max_mm", 3, ["a"]]]);
});

test("summary rows: manual items, unknowns by kind, weights, fab values", () => {
  const s = summaryRows(body);
  assert.deepEqual(s.manual.map((m) => [m.item, m.state, m.how]), [["M-1", "unattested", "Look"]]);
  assert.deepEqual(s.unknowns.map((g) => [g.kind, g.items.length]), [["height", 2], ["role", 1]]);
  assert.deepEqual(s.weights, [["P1", 9], ["P2", 3], ["P3", 1]]);
  assert.deepEqual(s.excluded, ["GND"]);
  assert.equal(s.fab[0].name, "min_gap_mm");
});

test("placer job rows leave empty values out", () => {
  const rows = Object.fromEntries(jobRows(
    { mode: "improve", seed: 1, time_cap_s: 120, stopped: "budget", applied: true, moved_refs: ["C1", "C2"], frozen: { routed_copper: 7, mechanical: 8 }, unplaceable: [] },
    { mode_reason: "given by the caller", patterns_held: ["pattern:adc"] },
  ));
  assert.equal(rows.Mode, "improve (given by the caller)");
  assert.equal(rows["Parts moved"], 2);
  assert.equal(rows["Parts kept in place, by reason"], "mechanical 8, routed_copper 7");
  assert.equal(rows["Patterns held rigid"], "pattern:adc");
  assert.equal("Could not be placed" in rows, false);
});
