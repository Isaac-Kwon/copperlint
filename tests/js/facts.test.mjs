import assert from "node:assert/strict";
import { test } from "node:test";
import { factRows, overrideRequest } from "../../src/copperlint/dashboard/static/facts.js";

const data = {
  nets: [{ name: "VCC", kind: "power", plane_net: true, evidence: "name; pins>=8" }],
  decaps: [{ id: "/a", ref: "C1", class: "decap", nets: ["VCC", "GND"], evidence: "100n" }],
  parts: [{ id: "/a", ref: "C1", value: "100n", role: "passive", role_evidence: "library Capacitor_SMD", package_class: "chip_0402", height_mm: null, height_source: "none" }],
  overrides: [
    { ref: "fact_overrides/OVR_1", on: "part", target: "/a", field: "decap_class" },
    { ref: "fact_overrides/OVR_2", on: "part", target: "/a", field: "role" },
    { ref: "fact_overrides/OVR_3", on: "net", target: "VCC", field: "plane_net" },
  ],
};

test("rows carry their evidence and the corrections that apply to them", () => {
  const rows = factRows(data);
  assert.deepEqual(rows.nets[0].overrides.map((o) => o.ref), ["fact_overrides/OVR_3"]);
  assert.deepEqual(rows.decaps[0].overrides.map((o) => o.ref), ["fact_overrides/OVR_1"]);
  assert.deepEqual(rows.parts[0].overrides.map((o) => o.ref), ["fact_overrides/OVR_2"]);
  assert.equal(rows.parts[0].title, "C1 (100n)");
  assert.equal(rows.parts[0].evidence, "library Capacitor_SMD");
  assert.deepEqual(factRows(null), { nets: [], decaps: [], parts: [] });
});

test("the override request needs a usable value, a reason and a name", () => {
  const on = { net: "VCC" };
  assert.deepEqual(overrideRequest(on, "plane_net", "false", " fed by a wide trace ", "Jane"), { on, field: "plane_net", value: false, reason: "fed by a wide trace", by: "Jane" });
  assert.equal(overrideRequest({ part: "/a" }, "height_mm", "1.2", "r", "n").value, 1.2);
  assert.equal(overrideRequest({ part: "/a" }, "height_mm", "0", "r", "n"), null);
  assert.equal(overrideRequest(on, "net_kind", "power", "", "n"), null);
  assert.equal(overrideRequest(on, "net_kind", "power", "r", " "), null);
});
