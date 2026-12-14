import assert from "node:assert/strict";
import { test } from "node:test";
import { agentSetupView, citeText, documentFileProblem, documentRows, mergeView, reviewHeadline, reviewRows, settingsRows } from "../../src/copperlint/dashboard/static/toolsview.js";

const review = {
  exists: true, proposed: 2, approvable: 1, counts: { error: 1, warning: 0, info: 0 },
  entries: [
    { ref: "groups/A", kind: "groups", status: "proposed", by: "ai", summary: "keep together", findings: [], blocked: false,
      citations: [{ doc: "sha256:" + "a".repeat(64), page: 3, mpn: "TPS62130", quote: "within 2 mm", in_store: true }] },
    { ref: "groups/B", kind: "groups", status: "proposed", by: "ai", summary: "x", blocked: true,
      findings: [{ severity: "error", message: "unknown part C99" }], citations: [] },
    { ref: "groups/C", kind: "groups", status: "approved", approved_by: "A. Designer", summary: "y", findings: [], citations: [] },
  ],
};

test("the review lists proposed entries, and only those without errors can be ticked", () => {
  const rows = reviewRows(review);
  assert.deepEqual(rows.map((r) => r.ref), ["groups/A", "groups/B"]);
  assert.equal(rows[0].checkable, true);
  assert.equal(rows[1].checkable, false);
  assert.match(rows[1].why, /unknown part C99/);
  assert.equal(rows[0].cites[0], 'TPS62130, page 3: "within 2 mm"');
  const all = reviewRows(review, { show: "all" });
  assert.equal(all.length, 3);
  assert.equal(all[2].checkable, false);
  assert.equal(all[2].approvedBy, "A. Designer");
  assert.deepEqual(reviewRows(null), []);
});

test("the review headline says what waits and what blocks", () => {
  assert.match(reviewHeadline(review), /2 proposed entries wait for you; 1 can be approved now/);
  assert.match(reviewHeadline(review), /1 error/);
  assert.match(reviewHeadline({ exists: false }), /no intent file/);
  assert.equal(reviewHeadline({ exists: true, proposed: 0, approvable: 0, counts: {} }), "Nothing waits for approval.");
});

test("a citation names the part, page and whether the store holds it", () => {
  assert.match(citeText({ doc: "sha256:" + "b".repeat(64), quote: "q", in_store: false }), /^sha256:bbbbbbbbbbbb \(not in the local store\): "q"$/);
  assert.equal(citeText({ quote: "book" }), 'no document: "book"');
});

test("a merge is offered for writing only when it is valid and changes something", () => {
  const dry = mergeView({ written: false, valid: true, changed: true, added: ["groups/A"], updated: [], duplicates: 0, refused: [{ ref: "groups/Z", why: "arrives approved" }], ignored_sections: ["project"], changes: [{ op: "added", ref: "groups/A", detail: "" }], errors: 0, warnings: 1 });
  assert.equal(dry.canWrite, true);
  assert.ok(dry.lines.some((l) => /Refused groups\/Z: arrives approved/.test(l)));
  assert.ok(dry.lines.some((l) => /Ignored section project/.test(l)));
  assert.deepEqual(dry.changes, ["added groups/A"]);
  assert.equal(mergeView({ written: true, valid: true, changed: true }).canWrite, false);
  assert.equal(mergeView({ written: false, valid: false, changed: true }).canWrite, false);
  assert.match(mergeView({ written: false, valid: true, changed: false }).headline, /Nothing new/);
});

test("datasheet rows put missing parts first and only offer web links", () => {
  const rows = documentRows({ parts: [
    { part: "B", refs: ["U2"], status: "have", docs: ["sha256:" + "c".repeat(64)], datasheet: "file:///x.pdf" },
    { part: "A", mpn: "TPS1", refs: ["U1", "U3"], status: "missing", docs: [], datasheet: "https://ti.com/x.pdf" },
  ] });
  assert.deepEqual(rows.map((r) => r.part), ["A", "B"]);
  assert.equal(rows[0].refs, "U1, U3");
  assert.equal(rows[0].link, "https://ti.com/x.pdf");
  assert.equal(rows[1].link, "");
  assert.equal(documentFileProblem({ name: "a.pdf", size: 10 }), "");
  assert.match(documentFileProblem({ name: "a.docx", size: 10 }), /not a PDF/);
  assert.match(documentFileProblem({ name: "a.pdf", size: 26 * 1024 * 1024 }), /25 MB/);
  assert.match(documentFileProblem(null), /Choose/);
});

test("agent setup says what is left to do", () => {
  const base = { json: { mcpServers: { copperlint: { command: "py", args: ["-m", "copperlint", "mcp-stdio"] } } }, skills: [{ name: "copperlint-planner", installed: false }, { name: "copperlint-placer", installed: true }] };
  assert.equal(agentSetupView({ ...base, claude: null }).claude.state, "absent");
  assert.equal(agentSetupView({ ...base, claude: "/c", registered: false }).claude.state, "todo");
  const done = agentSetupView({ ...base, claude: "/c", registered: true });
  assert.equal(done.claude.state, "done");
  assert.deepEqual(done.skills.missing, ["copperlint-planner"]);
  assert.match(done.json, /mcp-stdio/);
  assert.match(agentSetupView({ ...base, profiles: ["planner", "placer", "assembly", "all"] }).profiles, /"--profile", "planner" \(or placer, assembly\)/);
  assert.equal(agentSetupView(null), null);
});

test("the settings dialog shows a select for a choice and a checkbox for on or off", () => {
  const doc = {
    file: "/data/settings.json",
    settings: [
      { key: "mcp.stage_profiles", value: "connect", default: "off", choices: ["off", "connect", "dynamic"], saved: true, description: "d1" },
      { key: "chat.stage_tools", value: true, default: true, choices: null, saved: false, description: "d2" },
      { key: "x.new", value: false, default: false, choices: null, saved: false, description: "from the daemon" },
      { key: "chat.stage_models", value: {}, default: {}, choices: null, kind: "table", saved: false, description: "edited in the chat panel" },
    ],
  };
  assert.equal(settingsRows(doc).length, 3); // a structured setting has its own panel
  const [mcp, chat, other] = settingsRows(doc);
  assert.equal(mcp.kind, "select");
  assert.equal(mcp.value, "connect");
  assert.equal(mcp.changed, true);
  assert.deepEqual(mcp.options.map((o) => o.value), ["off", "connect", "dynamic"]);
  assert.match(mcp.options[0].label, /^Off: every agent sees every tool/);
  assert.match(mcp.label, /Stage tool sets for coding agents/);
  assert.equal(mcp.defaultText, "Default: off.");
  assert.equal(chat.kind, "check");
  assert.equal(chat.changed, false);
  assert.equal(chat.defaultText, "Default: on.");
  assert.equal(other.label, "x.new");
  assert.equal(other.help, "from the daemon");
  assert.deepEqual(settingsRows(null), []);
});
