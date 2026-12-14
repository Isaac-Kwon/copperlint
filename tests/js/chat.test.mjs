import assert from "node:assert/strict";
import { test } from "node:test";
import { chatArgsText, chatExtras, chatNoticeExtra, chatQuick, chatResultText, chatRoleOptions, chatRunButtons, chatStepView, endpointKind, isLocalEndpoint, stageModelRows, stageModelTable } from "../../src/copperlint/dashboard/static/pure.js";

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

test("assembler settings: show_default, the menu answer style and a step limit", () => {
  const base = { provider: "ollama", jobCap: "120", think: "" };
  assert.deepEqual(chatExtras({ ...base, role: "assembler", showDefault: true, maxSteps: "" }), { job_cap_s: 120, show_default: true, answer_mode: "choice" });
  assert.deepEqual(chatExtras({ ...base, role: "assembler", showDefault: false, maxSteps: "25" }), { job_cap_s: 120, show_default: false, answer_mode: "choice", max_steps: 25 });
  assert.equal(chatExtras({ ...base, role: "assembler", maxSteps: "5000" }).max_steps, 1000);
  assert.equal("max_steps" in chatExtras({ ...base, role: "assembler", maxSteps: "junk" }), false);
  assert.equal("answer_mode" in chatExtras({ ...base, role: "placer", showDefault: false, maxSteps: "3" }), false);
});

test("the role list comes from the daemon, with a label for each", () => {
  const roles = chatRoleOptions(["placer", "assembler", "newrole"]);
  assert.deepEqual(roles.map((r) => r.value), ["placer", "assembler", "newrole"]);
  assert.match(roles[1].label, /^Assembler/);
  assert.equal(roles[2].label, "newrole");
  assert.deepEqual(chatRoleOptions(undefined).map((r) => r.value), ["placer", "planner", "flow", "ask", "assembler"]);
});

test("run buttons show only what the state of the run allows", () => {
  const acts = (status, run, role = "assembler") => chatRunButtons({ role, status, run }).map((b) => b.action);
  assert.deepEqual(acts("idle", { state: "waiting_person", policy_mode: false }), ["resume", "decide", "decide_rest", "policy"]);
  assert.deepEqual(acts("idle", { state: "paused", policy_mode: true }), ["resume", "decide_rest", "model"]);
  assert.deepEqual(acts("idle", { state: "blocked", policy_mode: false }), ["resume", "policy"]);
  assert.deepEqual(acts("running", { state: "running", policy_mode: false }), ["policy"]);
  assert.deepEqual(acts("idle", { state: "done", policy_mode: false }), []);
  assert.deepEqual(acts("idle", { state: "paused" }, "placer"), []);
  assert.deepEqual(chatRunButtons(null), []);
  assert.equal(chatRunButtons({ role: "assembler", status: "idle", run: { state: "paused" } })[1].label, "Let copperlint decide the rest");
  assert.equal(chatRunButtons({ role: "assembler", status: "idle", run: { state: "waiting_person" } })[1].label, "Let copperlint decide this step");
});

test("a decided step reads as who answered, the menu and the result", () => {
  const m = {
    role: "step", kind: "step", step_id: "stage:cl-2:1", n: 2, of: 8, phase: "stage", cluster: { id: "cl-2", label: "Input caps", kind: "leaf" },
    menu: [{ i: 0, text: "Accept the staged cluster", answer: "accept" }, { i: 1, text: "Skip it", answer: "skip" }], default: 0, choice: 1,
    reply: "[1]", by: "policy:invalid", invalid: 1, result: "rolled_back", hard_before: 12, hard_after: 14, local: { hard: 0, soft: 1.25 },
  };
  const v = chatStepView(m);
  assert.equal(v.title, "Step, stage: Input caps (cl-2)");
  assert.deepEqual(v.menu.map((x) => [x.chosen, x.isDefault]), [[false, true], [true, false]]);
  assert.match(v.byText, /policy.*not valid/);
  assert.equal(v.result, "rolled back");
  assert.equal(v.hard, "HARD 12 -> 14");
  assert.equal(v.local, "local HARD 0, soft 1.25");
  assert.match(chatStepView({ ...m, by: "policy", requested_by: "person" }).byText, /policy.*requested by the person/);
  assert.doesNotMatch(v.byText, /requested/);
  assert.equal(chatStepView({ ...m, step_n: 2, n: 17 }).title, "Step 2 of 8, stage: Input caps (cl-2)");
  const w = chatStepView({ role: "step", kind: "needs_person", step_id: "floor:cl-3:3", n: 3, of: 8, phase: "floor", cluster: { id: "cl-3", label: "cl-3" }, menu: m.menu, default: 0, text: "Step needs you." });
  assert.equal(w.title, "Step, floor: cl-3");
  assert.equal(w.menu.some((x) => x.chosen), false);
  assert.equal(w.text, "Step needs you.");
  assert.equal(w.byText, "");
});

test("plan_changed notices name the hashes and who changed the plan", () => {
  assert.equal(chatNoticeExtra({ kind: "plan_changed", plan_hash_before: "sha256:aaaaaaaa11", plan_hash_after: "sha256:bbbbbbbb22", by: "agent:mcp1", tool: "propose_assembly" }), "plan aaaaaaaa -> bbbbbbbb, by agent:mcp1 (propose_assembly)");
  assert.equal(chatNoticeExtra({ kind: "done" }), "");
});

test("the assemble quick buttons start an assembler chat from another role", () => {
  const flow = { current: "assemble" };
  assert.ok(chatQuick(flow, "placer").some((q) => q.start === "assembler"));
  assert.ok(chatQuick(flow, "assembler").every((q) => !q.start || q.start !== "assembler"));
});

const PRESETS = [
  { id: "ollama", label: "Ollama", provider: "ollama", endpoint: "http://127.0.0.1:11434" },
  { id: "lmstudio", label: "LM Studio", provider: "openai", endpoint: "http://127.0.0.1:1234/v1" },
  { id: "claude", label: "Claude", provider: "anthropic", endpoint: "https://api.anthropic.com", key_env: "ANTHROPIC_API_KEY", model: "claude-x" },
];

test("the model per stage table reads the saved setting, one row per flow stage", () => {
  const table = {
    plan: { provider: "anthropic", model: "claude-x", api_key_env: "ANTHROPIC_API_KEY" },
    assemble: { provider: "ollama", endpoint: "http://100.64.0.7:11434", model: "asm-3b", num_ctx: 8192 },
  };
  const rows = stageModelRows(table, ["plan", "assemble", "place"], PRESETS);
  assert.deepEqual(rows.map((r) => [r.stage, r.preset, r.model]), [["plan", "claude", "claude-x"], ["assemble", "ollama", "asm-3b"], ["place", "", ""]]);
  assert.equal(rows[1].endpoint, "http://100.64.0.7:11434");
  assert.equal(rows[1].numCtx, "8192");
  assert.equal(rows[0].name, "Plan (design intent)");
  assert.deepEqual(stageModelRows(null, null, PRESETS), []);
});

test("the model per stage table is saved without empty rows and with the service's key variable", () => {
  const rows = [
    { stage: "plan", preset: "claude", endpoint: "https://api.anthropic.com", model: " claude-x ", numCtx: "" },
    { stage: "assemble", preset: "ollama", endpoint: "http://100.64.0.7:11434", model: "asm-3b", numCtx: "1024" },
    { stage: "place", preset: "", endpoint: "", model: "kept out", numCtx: "" },
    { stage: "refine", preset: "lmstudio", endpoint: "", model: "", numCtx: "" },
  ];
  assert.deepEqual(stageModelTable(rows, PRESETS), {
    plan: { provider: "anthropic", model: "claude-x", endpoint: "https://api.anthropic.com", api_key_env: "ANTHROPIC_API_KEY" },
    assemble: { provider: "ollama", model: "asm-3b", endpoint: "http://100.64.0.7:11434", num_ctx: 2048 },
  });
  // read back, the same table
  const back = stageModelRows(stageModelTable(rows, PRESETS), ["plan", "assemble"], PRESETS);
  assert.deepEqual(back.map((r) => r.preset), ["claude", "ollama"]);
});
