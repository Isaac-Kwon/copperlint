import assert from "node:assert/strict";
import { test } from "node:test";
import { chatArgsText, chatResultText, endpointKind, isLocalEndpoint } from "../../src/copperlint/dashboard/static/pure.js";

test("local endpoint detection", () => {
  assert.ok(isLocalEndpoint("http://127.0.0.1:11434"));
  assert.ok(isLocalEndpoint("http://localhost:1234/v1"));
  assert.ok(!isLocalEndpoint("https://api.anthropic.com"));
  assert.ok(!isLocalEndpoint("not a url"));
});

test("tool call arguments read as the parts they name", () => {
  const acts = { actions: [{ tool: "nudge", args: { ref: "C3" } }, { tool: "place_adjacent", args: { ref: "C4" } }] };
  assert.equal(chatArgsText(acts), "nudge C3; place_adjacent C4");
  assert.equal(chatArgsText({}), "");
  assert.equal(chatArgsText({ top: 5 }), "top=5");
  assert.ok(chatArgsText({ x: "y".repeat(200) }).endsWith("..."));
});

test("tool results read as an error, a score change or what came back", () => {
  const err = JSON.stringify({ error: { code: "paused", message: "the human paused agent writes" } });
  assert.equal(chatResultText(err, true), "paused: the human paused agent writes");
  const step = { score_before: { hard: 2, soft_cost: 4 }, score_after: { hard: 1, soft_cost: 3.5 }, applied: true };
  assert.equal(chatResultText(JSON.stringify(step), false), "HARD 2, SOFT 4 -> HARD 1, SOFT 3.5");
  assert.match(chatResultText(JSON.stringify({ ...step, would_raise_hard: true, applied: false }), false), /would raise HARD \(not applied\)$/);
  assert.equal(chatResultText(JSON.stringify({ summary: { hard: 0, soft_cost: 2 }, violations: [1, 2] }), false), "HARD 0, SOFT 2; 2 findings shown");
  assert.equal(chatResultText(JSON.stringify({ job: "job-3", status: "running" }), false), "job job-3 running");
  assert.equal(chatResultText("{oops", false), "done");
});

test("endpoint kinds word the hint: Tailscale is fine over http, other plain http needs the box", () => {
  const k = (h, scheme = "http") => endpointKind(`${scheme}:/` + `/${h}`);
  assert.equal(k("127.0.0.1:11434"), "local");
  assert.equal(k("100.101.102.103:11434"), "tailnet");
  assert.equal(k("100.128.0.1:11434"), "http");
  assert.equal(k("gpu-box.tail1234.ts.net:11434"), "tailnet");
  assert.equal(k("[fd7a:115c:a1e0::1]:11434"), "tailnet");
  assert.equal(k("gpu-box:11434"), "name");
  assert.equal(k("192.168.1.20:11434"), "http");
  assert.equal(k("api.openai.com", "https"), "https");
  assert.equal(endpointKind("nonsense"), "bad");
});
