import assert from "node:assert/strict";
import { test } from "node:test";
import {
  bulkBanner,
  chatQuick,
  jobLine,
  chatJobTarget,
  chatExtras,
  presetFitsStage,
  flowNextText,
  jobLines,
  lowMovable,
  clearConfirmText, clearToast, freshView, heldChoices, heldConfirmText, heldRelease,
  boxOnPicture, connectionView, controlsState, filterViolations, flowCopyText, flowView, hitTest, logEntryLine, newModel, pictureToBoard,
  overlayLayerOptions, reduce, resultText, scoreView, selectedRowIds, sessionFromSearch, sortViolations, trendSeries,
} from "../../src/copperlint/dashboard/static/pure.js";

const live = (over = {}) => ({
  session: "s1", mode: "live", connection: "connected", agents: { paused: false, escalated: false }, txn: null,
  checkpoints: [{ id: 1, label: "start", hard: 3 }], board: { held: 0 }, drc: { state: "none" },
  overlays: { layer: null, count: 0 }, score: { hard: 3, hard_magnitude_mm: 1.5, soft_cost: 10 }, ...over,
});

test("connection badge covers every state and the stream", () => {
  assert.equal(connectionView(live(), "open").level, "ok");
  assert.equal(connectionView(live({ connection: "busy" }), "open").level, "warn");
  assert.equal(connectionView(live({ connection: "disconnected" }), "open").level, "bad");
  assert.equal(connectionView(live({ connection: "offline", mode: "offline" }), "open").level, "idle");
  const lost = connectionView(live(), "lost");
  assert.equal(lost.level, "warn");
  assert.match(lost.detail, /reconnecting/);
  assert.equal(connectionView(live(), "expired").level, "bad");
  assert.equal(connectionView(null, "open").label, "No session");
  const d = connectionView(live({ agents: { paused: true, escalated: true }, queued_commands: 2, base_file_changed: true }), "open").detail;
  assert.match(d, /paused/); assert.match(d, /escalated/); assert.match(d, /2 queued/); assert.match(d, /changed on disk/);
});

test("score: trend direction and provisional flag", () => {
  const a = { hard: 3, hard_magnitude_mm: 1, soft_cost: 10 };
  assert.equal(scoreView({ ...a, hard: 2 }, true, a).trend, "better");
  assert.equal(scoreView({ ...a, soft_cost: 11 }, true, a).trend, "worse");
  assert.equal(scoreView(a, true, a).trend, "same");
  assert.equal(scoreView({ ...a, hard: 4, soft_cost: 0 }, true, a).trend, "worse");
  assert.equal(scoreView(a, false).exact, false);
  assert.equal(scoreView(null).hard, "-");
  assert.equal(scoreView({ ...a, hard: 0 }).hardClass, "ok");
});

test("trend series normalises each line and handles one point and none", () => {
  assert.equal(trendSeries([]).n, 0);
  assert.deepEqual(trendSeries([{ hard: 5, soft_cost: 1 }]).hard, [[0.5, 0.5]]);
  const t = trendSeries([{ hard: 4, soft_cost: 1 }, { hard: 2, soft_cost: 3 }, { hard: 0, soft_cost: 2 }]);
  assert.deepEqual(t.hard.map((p) => p[1]), [1, 0.5, 0]);
  assert.deepEqual(t.soft.map((p) => p[0]), [0, 0.5, 1]);
});

const V = [
  { id: "a", tier: "HARD", rule: "HARD-X", priority: "P1", refs: ["C1"], magnitude_mm: 2 },
  { id: "b", tier: "SOFT", rule: "PROX-Y", priority: "P2", refs: ["U1", "C2"], cost: 5, measured: 3, limit: 2 },
  { id: "c", tier: "SOFT", rule: "PROX-Y", priority: "P3", refs: ["R10"], cost: 1 },
];

test("filters and sorting", () => {
  assert.deepEqual(filterViolations(V, { tier: "SOFT" }).map((v) => v.id), ["b", "c"]);
  assert.deepEqual(filterViolations(V, { rule: "PROX-Y", prio: "P3" }).map((v) => v.id), ["c"]);
  assert.deepEqual(filterViolations(V, { ref: "c" }).map((v) => v.id), ["a", "b"]);
  assert.deepEqual(filterViolations(V, { onlySelected: true, selectedRefs: ["U1"] }).map((v) => v.id), ["b"]);
  assert.deepEqual(filterViolations(V, { onlySelected: true, selectedRefs: [] }), []);
  assert.deepEqual(sortViolations(V, "cost", -1).map((v) => v.id), ["b", "a", "c"].sort((x, y) => 0) && ["b", "a", "c"]);
  assert.deepEqual(sortViolations(V, "default", 1).map((v) => v.id), ["a", "b", "c"]);
  assert.deepEqual(sortViolations(V, "refs", 1).map((v) => v.id), ["a", "c", "b"]);
  assert.equal(V[0].id, "a", "input is not mutated");
});

test("reverse sync marks the rows that touch the KiCad selection", () => {
  assert.deepEqual([...selectedRowIds(V, ["C2", "R10"])].sort(), ["b", "c"]);
  assert.equal(selectedRowIds(V, []).size, 0);
});

test("controls are enabled by mode, connection, transaction and selection", () => {
  const ok = controlsState(live(), { selection: 1 });
  assert.equal(ok.select.enabled, true);
  assert.equal(ok.commit.enabled, false);
  assert.equal(ok.pause.enabled, true);
  assert.equal(ok.resume.enabled, false);
  assert.equal(ok.revert.enabled, true);
  assert.equal(ok.export.enabled, false);
  assert.equal(controlsState(live({ connection: "disconnected" })).select.enabled, false);
  assert.match(controlsState(live({ connection: "disconnected" })).select.reason, /disconnected/);
  assert.equal(controlsState(live({ txn: { id: 2, state: "open", owner: "agent:x" } })).rollback.enabled, true);
  assert.equal(controlsState(live({ agents: { paused: true } })).resume.enabled, true);
  assert.equal(controlsState(live({ agents: { paused: true } })).pause.enabled, false);
  assert.equal(controlsState(live(), { selection: 0 }).lock.enabled, false);
  assert.equal(controlsState(live({ board: { held: 2 } }), { selection: 1 }).release.enabled, true);
  const off = controlsState(live({ mode: "offline", connection: "offline" }));
  assert.equal(off.select.enabled, false);
  assert.equal(off.export.enabled, true);
  assert.equal(off.reload.enabled, true);
  assert.equal(off.overlayRefresh.enabled, false);
  const rep = controlsState(live({ mode: "report", connection: "report" }), { selection: 1 });
  for (const k of ["pause", "lock", "lint", "drc", "export", "select"]) assert.equal(rep[k].enabled, false, k);
  assert.equal(controlsState(null).select.reason, "No session open");
  assert.equal(controlsState(live({ drc: { state: "running" } })).drc.enabled, false);
});

function model() {
  const m = newModel();
  m.infos.s1 = live();
  m.active = "s1";
  return m;
}

test("events fold into the model and name the refetches", () => {
  const m = model();
  assert.deepEqual(reduce(m, "hello", { instance_id: "i1", sessions: ["s1"] }), []);
  assert.deepEqual(reduce(m, "hello", { instance_id: "i2", sessions: ["s1"] }), ["all"]);
  const fx = reduce(m, "state", { session: "s1", state_hash: "h2", score: { hard: 2, hard_magnitude_mm: 1, soft_cost: 9 }, exact: false });
  assert.ok(fx.includes("state") && fx.includes("history") && fx.includes("board"));
  assert.equal(m.exact, false);
  assert.equal(m.infos.s1.score.hard, 2);
  assert.equal(m.prevScore.hard, 3);
  reduce(m, "selection", { session: "s1", ids: ["x"], refs: ["C1"], origin: "kicad" });
  assert.deepEqual(m.selection.refs, ["C1"]);
  reduce(m, "selection", { session: "s2", ids: [], refs: ["Z9"], origin: "kicad" });
  assert.deepEqual(m.selection.refs, ["C1"], "another session does not change the selection");
  assert.deepEqual(reduce(m, "report", { session: "s1" }), ["report", "board"]);
  assert.deepEqual(reduce(m, "report", { session: "s2" }), []);
  reduce(m, "agents", { session: "s1", paused: true, escalated: false });
  assert.equal(m.infos.s1.agents.paused, true);
  reduce(m, "txn", { session: "s1", id: 5, owner: "agent:m", state: "open" });
  assert.equal(m.infos.s1.txn.owner, "agent:m");
  reduce(m, "step", { session: "s1", actor: "agent:m", message: "nudge C1", moved_refs: ["C1"] });
  assert.equal(m.infos.s1.txn.steps, 1);
  const rb = reduce(m, "txn", { session: "s1", id: 5, owner: "agent:m", state: "rolled_back" });
  assert.equal(m.infos.s1.txn, null);
  assert.ok(rb.some((e) => e.startsWith("toast:")));
  reduce(m, "overlays", { session: "s1", layer: "User.1", count: 4, stale: false });
  assert.equal(m.infos.s1.overlays.count, 4);
  reduce(m, "overlays", { session: "s1", layer: "User.2", layers: ["User.2", "Eco1.User"], count: 4, stale: false });
  assert.deepEqual(overlayLayerOptions(m.infos.s1), ["User.2", "Eco1.User"]);
  reduce(m, "overlays", { session: "s1", layer: "User.2", count: 5, stale: false });
  assert.deepEqual(m.infos.s1.overlays.layers, ["User.2", "Eco1.User"]);
  assert.equal(overlayLayerOptions({}).length, 9);
  reduce(m, "file_changed", { session: "s1", path_kind: "board" });
  assert.equal(m.infos.s1.base_file_changed, true);
  reduce(m, "connection", { session: "s1", state: "disconnected" });
  assert.equal(m.infos.s1.connection, "disconnected");
  assert.deepEqual(reduce(m, "resync", {}), ["all"]);
  assert.deepEqual(reduce(m, "bye", {}), ["close"]);
  assert.ok(m.log.some((l) => /nudge C1/.test(l.text)));
});

test("queued commands report back and checkpoint requests are kept", () => {
  const m = model();
  m.queued[3] = "lock";
  const fx = reduce(m, "command", { session: "s1", n: 3, status: "done" });
  assert.deepEqual(m.queued, {});
  assert.ok(fx.includes("toast:lock done"));
  reduce(m, "checkpoint_request", { session: "s1", job: "job-2", kind: "approval", message: "Move J1?", actor: "agent:m" });
  assert.equal(m.checkpoints[0].job, "job-2");
  reduce(m, "job", { session: "s1", job: "job-1", kind: "drc", status: "done" });
  assert.equal(m.jobs["job-1"].status, "done");
});

test("the log keeps a bounded tail", () => {
  const m = model();
  for (let i = 0; i < 450; i++) reduce(m, "step", { session: "s1", message: `m${i}` });
  assert.equal(m.log.length, 400);
  assert.match(m.log.at(-1).text, /m449/);
});

test("session log entries print scalar fields only", () => {
  assert.equal(logEntryLine({ seq: 2, t: "x", event: "commit", steps: 3, created: [{ a: 1 }], hard_after: 1 }), "commit steps=3 hard_after=1");
});

const meta = (mirror = false) => ({
  frame: { origin_mm: [0, 0], mirror, view_box: [10, 20, 100, 50] },
  footprints: [
    { ref: "U1", id: "u1", bbox_mm: [20, 30, 40, 40] },
    { ref: "C1", id: "c1", bbox_mm: [25, 32, 30, 36] },
  ],
});

test("picture to board mapping and hit test (smallest part first, mirrored bottom view)", () => {
  // picture 1000 px wide: 10 px per mm
  assert.deepEqual(pictureToBoard(meta(), 0, 0, 1000), [10, 20]);
  assert.deepEqual(pictureToBoard(meta(), 1000, 500, 1000), [110, 70]);
  assert.deepEqual(pictureToBoard(meta(true), 0, 0, 1000), [110, 20]);
  assert.deepEqual(hitTest(meta(), 175, 140, 1000).map((f) => f.ref), ["C1", "U1"]);
  assert.deepEqual(hitTest(meta(), 250, 150, 1000).map((f) => f.ref), ["U1"]);
  assert.deepEqual(hitTest(meta(), 900, 400, 1000), []);
  assert.deepEqual(hitTest(meta(true), 1000 - 175, 140, 1000).map((f) => f.ref), ["C1", "U1"]);
  const b = boxOnPicture(meta(), [20, 30, 40, 40], 1000);
  assert.deepEqual([b.left, b.top, b.width, b.height], [100, 100, 200, 100]);
  const mb = boxOnPicture(meta(true), [20, 30, 40, 40], 1000);
  assert.deepEqual([mb.left, mb.top, mb.width, mb.height], [700, 100, 200, 100]);
});

test("result texts and session id from the address", () => {
  assert.match(resultText("lock", { queued: true, command: 4 }), /command 4/);
  assert.match(resultText("commit", { committed: true, hard_before: 3, hard_after: 2, rollback: null }), /Committed.*3 to 2/);
  assert.match(resultText("commit", { rollback: {}, hard_before: 2, hard_after: 3 }), /rolled back/);
  assert.match(resultText("select", { selected: ["a"], zoomed: true }), /zoomed/);
  assert.equal(sessionFromSearch("?session=s12"), "s12");
  assert.equal(sessionFromSearch("?report=x"), null);
  assert.equal(sessionFromSearch("?session=s0"), null);
});

const FLOW = {
  schema: "copperlint/flow@0",
  current: "plan",
  next: "Plan (design intent)",
  stages: [
    { id: "parts", title: "Parts from the schematic", status: "done", summary: "41 parts", skippable: false, actions: [] },
    {
      id: "plan", title: "Plan (design intent)", status: "todo", summary: "No design intent yet.", skippable: true,
      actions: [
        { kind: "agent", label: "Plan with a coding agent", prompt: "plan_board", text: "In Claude Code" },
        { kind: "cli", label: "Import a plan", command: "copperlint intent propose-merge --from PLAN.yaml --write" },
      ],
    },
    {
      id: "approve", title: "Approve the plan", status: "waiting", summary: "Nothing yet.", skippable: true, needs: ["plan"],
      actions: [],
    },
    {
      id: "place", title: "First placement", status: "todo", summary: "3 parts off the board", skippable: false,
      actions: [
        { kind: "ui", label: "Run the placer from scratch", op: "place", args: { mode: "scratch" } },
        { kind: "agent", label: "Ask the agent", tool: "run_placer" },
      ],
    },
    {
      id: "fab", title: "Fab profile", status: "skipped", summary: "No fab profile.", skippable: true, actions: [],
      skipped: { by: "A. Designer", at: "2026-12-08T10:00:00Z", note: "later" },
    },
  ],
};

test("flow view: next step, statuses, skips and copy texts", () => {
  const v = flowView(FLOW, { name: "" });
  assert.equal(v.current, "plan");
  assert.equal(v.next, "Next: Plan (design intent). No design intent yet.");
  const by = Object.fromEntries(v.stages.map((s) => [s.id, s]));
  assert.equal(by.parts.level, "ok");
  assert.equal(by.plan.current, true);
  assert.deepEqual(by.plan.steps.map((s) => s.copy), ["/mcp__copperlint__plan_board", "copperlint intent propose-merge --from PLAN.yaml --write"]);
  assert.equal(by.plan.skip.enabled, false);
  assert.match(by.plan.skip.reason, /name/);
  assert.equal(flowView(FLOW, { name: " A " }).stages[1].skip.enabled, true);
  assert.equal(by.parts.skip, null);
  assert.equal(by.place.skip, null);
  assert.equal(by.approve.needs, "Waits for: Plan (design intent)");
  assert.equal(by.fab.unskip, true);
  assert.equal(by.fab.skippedText, "Skipped by A. Designer on 2026-12-08: later");
  assert.deepEqual(by.place.buttons, [{ op: "place", args: { mode: "scratch" }, label: "Run the placer from scratch", enabled: true, reason: "" }]);
  assert.equal(by.place.steps[0].copy, "run_placer");
});

test("flow view: a running placer disables its button; a finished board says what is next", () => {
  const v = flowView(FLOW, { running: { place: "job-4" } });
  const place = v.stages.find((s) => s.id === "place");
  assert.equal(place.buttons[0].enabled, false);
  assert.match(place.buttons[0].reason, /placer is running/);
  const done = flowView({ ...FLOW, current: null, next: "The board is placed and checked: route it in KiCad." });
  assert.equal(done.next, "The board is placed and checked: route it in KiCad.");
  assert.equal(flowView(null), null);
  assert.equal(flowCopyText({ kind: "kicad", label: "x", text: "y" }), "");
});

test("the bulk change banner and the release-all action", () => {
  assert.equal(bulkBanner({ pending_bulk_change: null }), null);
  const refs = Array.from({ length: 25 }, (_, i) => `C${i}`);
  const b = bulkBanner({ pending_bulk_change: { count: 25, refs, at: "2026-12-08T10:11:12Z" } });
  assert.match(b.text, /^25 parts changed in KiCad at once \(10:11:12\)/);
  assert.match(b.text, /will not move them until you decide/);
  assert.equal(b.refs.length, 20);
  assert.equal(b.more, 5);
  assert.match(bulkBanner({ pending_bulk_change: { count: 1, refs: ["U1"] } }).text, /^1 part changed/);
  const live = (board) => ({ mode: "live", connection: "connected", board });
  assert.equal(controlsState(live({ held: 0 })).releaseAll.enabled, false);
  assert.equal(controlsState(live({ held: 3 })).releaseAll.enabled, true);
  assert.match(resultText("bulk", { decision: "hold", count: 4 }), /Holding 4/);
  assert.match(resultText("bulk", { decision: "leave", count: 4 }), /4 part\(s\) left movable/);
  assert.match(resultText("releaseAll", { released: ["C1", "C2"] }), /2 part/);
  assert.match(resultText("cancelJob", { job: "job-3", status: "cancelled" }), /Cancelled job-3; nothing was applied/);
});

test("low-movable alert", () => {
  const info = (movable, extra = {}) => ({ mode: "live", board: { footprints: 100, movable, held: 80, locked: 10 }, ...extra });
  assert.equal(lowMovable(info(10)), null);
  const low = lowMovable(info(9));
  assert.equal(low.held, 80);
  assert.match(low.text, /^Only 9 of 100 parts can move: 80 held, 10 locked in KiCad/);
  assert.equal(lowMovable(info(9, { pending_bulk_change: { count: 3 } })), null);
  assert.equal(lowMovable(info(9, { mode: "report" })), null);
  assert.equal(lowMovable(null), null);
});

test("quick actions follow the flow stage and the chat role", () => {
  const ids = (cur, role, o) => chatQuick({ current: cur }, role, o).map((q) => q.id);
  assert.deepEqual(ids("plan", null), ["plan", "where"]);
  assert.deepEqual(ids("approve", "ask"), ["approve", "where"]);
  assert.deepEqual(ids("plan", "ask"), ["where"]);
  assert.deepEqual(ids("refine", "placer"), ["fixHard", "polish", "where"]);
  assert.deepEqual(ids("refine", "placer", { report: true }), ["where"]);
  assert.deepEqual(ids("assemble", "assembler"), ["assemble", "assemble10", "asmPlan", "asmAuto", "where"]);
  assert.deepEqual(ids(null, null), ["worst", "fixHard", "where"]);
  assert.deepEqual(ids("something-new", null), ["worst", "fixHard", "where"]);
  assert.deepEqual(chatQuick(null, null).map((q) => q.id), ["worst", "fixHard", "where"]);
  const plan = chatQuick({ current: "plan" }, "placer")[0];
  assert.equal(plan.label, "Start a planner chat");
  assert.equal(plan.start, "planner");
  assert.equal(chatQuick({ current: "place" }, "flow")[0].start, null);
  assert.equal(chatQuick({ current: "check" }, "flow")[0].writes, false);
});

test("the assemble buttons start the assembler role from another chat", () => {
  assert.deepEqual(chatQuick({ current: "assemble" }, "placer").map((q) => q.id), ["assemble", "assemble10", "asmPlan", "asmAuto", "where"]);
  assert.equal(chatQuick({ current: "assemble" }, "placer")[0].label, "Start an assembler chat");
  assert.equal(chatQuick({ current: "assemble" }, "placer")[2].label, "Start a planner chat");
});

test("job lines come from the running ids, in id order", () => {
  const views = { "job-2": { job: "job-2", kind: "drc", status: "running" }, "job-1": { job: "job-1", kind: "place", status: "done" } };
  const lines = jobLines(new Set(["job-2", "job-1", "job-0"]), views);
  assert.deepEqual(lines.map((l) => l.id), ["job-0", "job-2"]);
  assert.equal(lines[0].text, "Placer job-0 running");
  assert.deepEqual(jobLines(new Set(), views), []);
});

test("the job line", () => {
  assert.equal(jobLine({ job: "job-1", kind: "place", status: "done" }), null);
  const j = jobLine({ job: "job-3", kind: "place", status: "running", progress: { stage: "legalise", stage_index: 1, stages: 5, candidates_used: 20, candidates_max: 80, elapsed_s: 12.4 } });
  assert.equal(j.text, "Placer job-3 running: legalise (2 of 5), 20 of 80 candidates, 12 s");
  assert.equal(j.fraction, 0.25);
  assert.equal(j.cancel, true);
  const d = jobLine({ job: "job-4", kind: "drc", status: "running" });
  assert.equal(d.text, "KiCad DRC job-4 running");
  assert.equal(d.cancel, false);
  assert.equal(d.fraction, null);
});

test("the flow alert has text only when the flow has something to say", () => {
  assert.equal(flowNextText(null), "");
  assert.equal(flowNextText({ stages: [] }), "");
  assert.equal(flowNextText({ stages: [], next: "  " }), "");
  assert.equal(flowNextText({ stages: [], next: "Place it" }), "Place it");
  assert.equal(flowNextText({ stages: [{ id: "a", title: "Plan", summary: "Do it", status: "todo" }], current: "a" }), "Next: Plan. Do it");
});

test("chat setup extras go into the request body only where they apply", () => {
  assert.deepEqual(chatExtras({ role: "placer", provider: "ollama", jobCap: "300", think: "off" }), { job_cap_s: 300, think: false });
  assert.deepEqual(chatExtras({ role: "flow", provider: "openai", jobCap: "5000", think: "on" }), { job_cap_s: 600 });
  assert.deepEqual(chatExtras({ role: "ask", provider: "ollama", jobCap: "120", think: "" }), {});
  assert.deepEqual(chatExtras({ role: "placer", provider: "ollama", jobCap: "x", think: "on" }), { think: true });
  const asm = { role: "assembler", provider: "decisions", jobCap: "120", showDefault: true, maxSteps: "" };
  assert.deepEqual(chatExtras({ ...asm, minConfidence: "0.6" }), { job_cap_s: 120, show_default: true, answer_mode: "choice", min_confidence: 0.6 });
  assert.deepEqual(chatExtras({ ...asm, minConfidence: "3" }).min_confidence, 1);
  assert.equal("min_confidence" in chatExtras({ ...asm, minConfidence: "0" }), false);
  assert.equal(chatExtras({ ...asm, provider: "ollama", minConfidence: "0.6" }).min_confidence, 0.6);
  assert.equal("min_confidence" in chatExtras({ ...asm, role: "placer", minConfidence: "0.6" }), false);
});

test("a decision model may be the model of the assemble stage only", () => {
  const decider = { id: "openrouter-decisions", provider: "decisions", roles: ["assembler"] };
  assert.equal(presetFitsStage(decider, "assemble"), true);
  assert.equal(presetFitsStage(decider, "place"), false);
  assert.equal(presetFitsStage({ id: "ollama", provider: "ollama" }, "place"), true);
});

test("a closing job notice goes to the line already drawn for that job", () => {
  const line = { id: "line" };
  assert.equal(chatJobTarget({ kind: "job_end", job: "job-1" }, { "job-1": line }), line);
  assert.equal(chatJobTarget({ kind: "job_end", job: "job-2" }, { "job-1": line }), null);
  assert.equal(chatJobTarget({ kind: "job", job: "job-1" }, { "job-1": line }), null);
});

test("the start-fresh block follows the flow's found_placement", () => {
  const off = freshView({ stages: [] });
  assert.equal(off.on, false);
  assert.match(off.action, /Ignore the current placement/);
  assert.match(off.hint, /nothing moves/);
  const on = freshView({ found_placement: "ignore", stages: [] });
  assert.equal(on.on, true);
  assert.match(on.state, /Ignoring/);
  assert.match(on.action, /Use the current placement again/);
  assert.match(on.hint, /Nothing moved by itself/);
  assert.equal(freshView(null).on, false);
  assert.equal(freshView({ found_placement: "keep" }).on, false); // only `ignore` is ever sent
});

test("the held parts of the question are rows by reference, and the release list is the picked ones in order", () => {
  const doc = { parts: [{ id: "u-a", ref: "C1" }, { id: "u-b", ref: "C2" }, { id: "u-c", ref: "C3" }, { nope: 1 }], pending: 0 };
  const { rows, pending } = heldChoices(doc);
  assert.deepEqual(rows.map((r) => r.ref), ["C1", "C2", "C3"]);
  assert.equal(pending, 0);
  assert.deepEqual(heldRelease(rows, new Set()), []); // select none: every hold stays
  assert.deepEqual(heldRelease(rows, new Set(rows.map((r) => r.id))), ["u-a", "u-b", "u-c"]); // select all
  assert.deepEqual(heldRelease(rows, new Set(["u-c", "u-a", "gone"])), ["u-a", "u-c"]); // only listed parts
  assert.deepEqual(heldChoices(null), { rows: [], pending: 0 });
  assert.equal(heldChoices({ parts: [], pending: 4 }).pending, 4);
});

test("the confirm button says what happens to the holds", () => {
  assert.equal(heldConfirmText(0, 0), "Ignore the current placement");
  assert.equal(heldConfirmText(0, 3), "Ignore the placement, keep all holds");
  assert.equal(heldConfirmText(2, 3), "Ignore the placement, release 2 of 3");
});

test("the clear-the-board button and toast say that the HARD rise is expected", () => {
  assert.equal(clearConfirmText(0, 0), "Clear the board");
  assert.equal(clearConfirmText(0, 3), "Clear the board, keep all holds");
  assert.equal(clearConfirmText(2, 3), "Clear the board, release 2 of 3");
  assert.match(clearToast({ moved: ["C1", "C2"] }), /Moved 2 parts.*HARD.*rise/);
  assert.match(clearToast({ moved: [] }), /Nothing to move/);
  assert.match(freshView({}).clear, /Clear the board/);
  assert.match(freshView({}).clearHint, /undo step/);
});
