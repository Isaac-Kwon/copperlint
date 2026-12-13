// The window's tools for work that once needed a terminal: review and approve the plan, choose a fab profile,
// bring in a plan made elsewhere, add datasheets, and connect a coding agent. Each opens in one dialog, so
// the Flow tab can re-render underneath without losing what the person is typing.
import { $, clear, el } from "./dom.js";
import { agentSetupView, documentFileProblem, documentRows, mergeView, reviewHeadline, reviewRows } from "./toolsview.js";

let ctx = null;

/**
 * `c`: { api, sid(), name(), setName(name), toast(text, bad), errorText(e), refresh(), copyText(text) }.
 * Called once by the live window.
 */
export function initTools(c) {
  ctx = c;
}

function dialog() {
  let d = $("tool-dlg");
  if (!d) {
    d = el("dialog", { id: "tool-dlg", class: "tool-dlg", "aria-labelledby": "tool-title" });
    ($("live") || document.body).append(d);
  }
  return d;
}

function frame(title, ...body) {
  const d = dialog();
  clear(d);
  const close = el("button", { type: "button", text: "Close" });
  close.addEventListener("click", () => d.close());
  d.append(el("h2", { id: "tool-title", text: title }), ...body.filter((b) => b !== null && b !== undefined), el("p", { class: "end" }, close));
  if (!d.open) d.showModal();
  return d;
}

function busy(btn, text) {
  const was = btn.textContent;
  btn.disabled = true;
  btn.textContent = text;
  return () => {
    btn.disabled = false;
    btn.textContent = was;
  };
}

async function attempt(fn) {
  try {
    return await fn();
  } catch (e) {
    ctx.toast(ctx.errorText(e), true);
    return null;
  }
}

function nameField(purpose) {
  const input = el("input", { type: "text", value: ctx.name(), placeholder: "Your name", autocomplete: "name", spellcheck: "false", "aria-label": `Your name, ${purpose}` });
  input.addEventListener("change", () => ctx.setName(input.value.trim()));
  return { input, label: el("label", { class: "col" }, `Your name (${purpose})`, input) };
}

/** Open the tool for a flow button's `op`. */
export function openTool(op) {
  if (op === "approve") return openReview();
  if (op === "fab") return openFab();
  if (op === "import_plan") return openImport();
  if (op === "documents") return openDocuments();
  if (op === "agent_setup") return openAgentSetup();
  return null;
}

// ---- review and approve the plan ---------------------------------------------------------------------------

async function openReview(show = "proposed") {
  const id = ctx.sid();
  const lead = el("p", { class: "muted", text: "Reading the plan..." });
  frame("Review and approve the plan", lead);
  const review = await attempt(() => ctx.api.intentReview(id));
  if (!review || id !== ctx.sid()) return;
  renderReview(review, show);
}

function renderReview(review, show) {
  const picked = new Set();
  const rows = reviewRows(review, { show });
  const who = nameField("recorded with each approval");
  const body = [];
  body.push(el("p", { text: reviewHeadline(review) }));
  body.push(el("p", { class: "muted small", text: "Only approved entries change the lint and the placer. An agent only ever proposes; approving is yours. Entries you do not agree with can stay proposed: they have no effect." }));
  for (const f of review.file_findings || []) {
    if (f.severity !== "info") body.push(el("p", { class: `finding ${f.severity}`, text: `${f.severity === "error" ? "Error" : "Warning"} in ${f.path}: ${f.message}` }));
  }
  body.push(who.label);
  const toggle = el("label", { class: "chk" }, el("input", { type: "checkbox", ...(show === "all" ? { checked: true } : {}) }), " Show approved entries too");
  toggle.firstChild.addEventListener("change", (ev) => renderReview(review, ev.target.checked ? "all" : "proposed"));
  body.push(el("div", { class: "row-actions" }, toggle));
  const count = el("span", { class: "muted" });
  const approveSel = el("button", { type: "button", class: "primary", text: "Approve selected" });
  const update = () => {
    approveSel.disabled = picked.size === 0;
    count.textContent = picked.size ? `${picked.size} selected` : "";
  };
  const list = el("ul", { class: "plain review-list" });
  if (!rows.length) list.append(el("li", { class: "muted", text: show === "all" ? "The intent file has no entries." : "No proposed entries." }));
  for (const r of rows) {
    const box = el("input", { type: "checkbox", "aria-label": `Approve ${r.ref}` });
    box.disabled = !r.checkable;
    box.addEventListener("change", () => {
      if (box.checked) picked.add(r.ref);
      else picked.delete(r.ref);
      update();
    });
    const main = el("div", { class: "grow" },
      el("div", {}, el("span", { class: "mono", text: r.ref }), " ", el("span", { class: `badge ${r.status === "approved" ? "ok" : "idle"}`, text: r.status === "approved" ? `approved${r.approvedBy ? ` by ${r.approvedBy}` : ""}` : `proposed${r.by ? ` by ${r.by}` : ""}` })),
      el("div", { text: r.summary }));
    if (r.note) main.append(el("div", { class: "muted", text: r.note }));
    for (const c of r.cites) main.append(el("div", { class: "cite", text: c }));
    for (const f of r.findings) main.append(el("div", { class: `finding ${f.level}`, text: f.text }));
    if (r.why && r.status === "proposed") main.append(el("div", { class: "muted", text: `Cannot be approved yet (${r.why}).` }));
    if (r.text) main.append(el("details", {}, el("summary", { text: "Show the entry" }), el("pre", { class: "entry-text", text: r.text })));
    list.append(el("li", {}, box, main));
  }
  body.push(list);
  const run = async (btn, payload, what) => {
    const name = who.input.value.trim();
    if (!name) {
      ctx.toast("Enter your name first: it is recorded with each approval.", true);
      who.input.focus();
      return;
    }
    ctx.setName(name);
    const done = busy(btn, "Approving...");
    const res = await attempt(() => ctx.api.intentApprove(ctx.sid(), { ...payload, by: name }));
    done();
    if (!res) return;
    const n = res.approved.length;
    ctx.toast(n ? `Approved ${n} ${n === 1 ? "entry" : "entries"} (${what}).` : "Nothing was approved.");
    ctx.refresh();
    openReview(show);
  };
  approveSel.addEventListener("click", () => run(approveSel, { refs: [...picked] }, "selected"));
  const approveAll = el("button", { type: "button", text: `Approve all ${review.approvable} without errors` });
  approveAll.disabled = !review.approvable;
  let armedUntil = 0;
  approveAll.addEventListener("click", () => {
    if (Date.now() > armedUntil) {
      armedUntil = Date.now() + 4000;
      approveAll.textContent = `Confirm: approve ${review.approvable}`;
      setTimeout(() => {
        approveAll.textContent = `Approve all ${review.approvable} without errors`;
      }, 4000);
      return;
    }
    armedUntil = 0;
    run(approveAll, { all_proposed: true }, "all without errors");
  });
  update();
  body.push(el("div", { class: "row-actions" }, approveSel, approveAll, count));
  if (review.intent) body.push(el("p", { class: "muted small", text: `File: ${review.intent} (approvals are also logged beside it).` }));
  frame("Review and approve the plan", ...body);
}

// ---- fab profile --------------------------------------------------------------------------------------------

async function openFab() {
  const id = ctx.sid();
  frame("Fab profile", el("p", { class: "muted", text: "Reading the profiles..." }));
  const review = await attempt(() => ctx.api.intentReview(id));
  if (!review || id !== ctx.sid()) return;
  const current = review.fab_profile;
  const list = el("ul", { class: "plain" });
  const choices = [{ id: "", name: "None", description: "Use copperlint's rule defaults for clearances." }, ...(review.fab_profiles || [])];
  for (const p of choices) {
    const radio = el("input", { type: "radio", name: "fab", value: p.id, ...(p.id === (current || "") ? { checked: true } : {}) });
    list.append(el("li", {}, el("label", { class: "grow fab-choice" }, radio, el("span", {}, el("strong", { text: p.id || p.name }), el("span", { class: "muted", text: ` ${p.description}` })))));
  }
  const save = el("button", { type: "button", class: "primary", text: "Use this profile" });
  save.addEventListener("click", async () => {
    const pick = list.querySelector("input[name=fab]:checked")?.value ?? "";
    const done = busy(save, "Saving...");
    const res = await attempt(() => ctx.api.intentFab(ctx.sid(), pick || null));
    done();
    if (!res) return;
    ctx.toast(pick ? `Fab profile set to ${pick}.` : "Fab profile removed: the rule defaults apply.");
    ctx.refresh();
    dialog().close();
  });
  const unknown = current && !choices.some((c) => c.id === current) ? el("p", { class: "finding warning", text: `The intent file names ${current}, which is not one of these profiles.` }) : null;
  frame("Fab profile",
    el("p", { text: "The fab profile sets the clearances and limits of your board maker. It is written into the design intent file (project.fab_profile)." }),
    unknown, list, el("div", { class: "row-actions" }, save));
}

// ---- import a plan ------------------------------------------------------------------------------------------

function openImport() {
  const file = el("input", { type: "file", accept: ".yaml,.yml,text/yaml" });
  const out = el("div", { class: "merge-out" });
  file.addEventListener("change", async () => {
    clear(out);
    const f = file.files?.[0];
    if (!f) return;
    if (f.size > 512 * 1024) return out.append(el("p", { class: "finding error", text: `${f.name} is larger than 512 KB.` }));
    const text = await f.text();
    out.append(el("p", { class: "muted", text: "Checking the plan..." }));
    const res = await attempt(() => ctx.api.intentMerge(ctx.sid(), text, false));
    clear(out);
    if (res) showMerge(out, res, text);
  });
  frame("Import a plan file",
    el("p", { text: "A plan made by another planner or tool (a copperlint/intent@0 YAML file) comes in as proposed entries. Nothing is approved on the way in, and entries that arrive approved are refused." }),
    el("label", { class: "col" }, "Plan file", file), out);
}

function showMerge(out, res, text) {
  const v = mergeView(res);
  out.append(el("p", { text: v.headline }));
  for (const line of v.lines) out.append(el("p", { class: "muted", text: line }));
  if (v.changes.length) out.append(el("details", { open: v.changes.length <= 12 }, el("summary", { text: `${v.changes.length} changes` }), el("pre", { class: "entry-text", text: v.changes.join("\n") })));
  if (v.canWrite) {
    const go = el("button", { type: "button", class: "primary", text: "Bring the plan in" });
    go.addEventListener("click", async () => {
      const done = busy(go, "Writing...");
      const r = await attempt(() => ctx.api.intentMerge(ctx.sid(), text, true));
      done();
      if (!r) return;
      clear(out);
      showMerge(out, r, text);
      ctx.refresh();
      const next = el("button", { type: "button", text: "Review and approve now" });
      next.addEventListener("click", () => openReview());
      out.append(el("div", { class: "row-actions" }, next));
    });
    out.append(el("div", { class: "row-actions" }, go));
  }
}

// ---- datasheets ---------------------------------------------------------------------------------------------

function readBase64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).replace(/^data:[^,]*,/, ""));
    r.onerror = () => reject(r.error || new Error("cannot read the file"));
    r.readAsDataURL(file);
  });
}

async function openDocuments() {
  const id = ctx.sid();
  frame("Datasheets", el("p", { class: "muted", text: "Reading the parts..." }));
  const docs = await attempt(() => ctx.api.documents(id));
  if (!docs || id !== ctx.sid()) return;
  const rows = documentRows(docs);
  const file = el("input", { type: "file", accept: ".pdf,.html,.htm,application/pdf,text/html", hidden: true });
  const mpn = el("input", { type: "text", placeholder: "Part number, e.g. TPS62130", spellcheck: "false", autocomplete: "off" });
  const status = el("p", { class: "muted", role: "status" });
  const pick = el("button", { type: "button", class: "primary", text: "Choose a PDF..." });
  pick.addEventListener("click", () => file.click());
  file.addEventListener("change", async () => {
    const f = file.files?.[0];
    file.value = "";
    const problem = documentFileProblem(f);
    if (problem) return ctx.toast(problem, true);
    const done = busy(pick, "Adding...");
    status.textContent = `Reading ${f.name} (a large PDF takes a few seconds)...`;
    const res = await attempt(async () => ctx.api.addDocument(ctx.sid(), { name: f.name, data: await readBase64(f), mpn: mpn.value.trim() || null }));
    done();
    status.textContent = "";
    if (!res) return;
    ctx.toast(res.text_error ? `Stored ${f.name}, but its text could not be read (${res.text_error}).` : `Stored ${f.name} (${res.pages} pages) for ${res.mpn || "no part number"}.`, !!res.text_error);
    ctx.refresh();
    openDocuments();
  });
  const list = el("ul", { class: "plain" });
  for (const r of rows) {
    const use = el("button", { type: "button", text: r.missing ? "Add its PDF..." : "Add another..." });
    use.addEventListener("click", () => {
      mpn.value = r.mpn || r.part;
      file.click();
    });
    const what = el("div", { class: "grow" }, el("strong", { text: r.part || "(no part number)" }), el("span", { class: "muted", text: ` ${r.refs}` }),
      el("div", { class: r.missing ? "finding warning" : "muted", text: r.missing ? "No datasheet stored." : `Stored: ${r.docs}` }));
    if (r.link) what.append(el("div", {}, el("a", { href: r.link, target: "_blank", rel: "noopener noreferrer", text: "Open the datasheet link of this part" })));
    list.append(el("li", {}, what, use));
  }
  frame("Datasheets",
    el("p", { text: `The planner cites layout limits only from datasheets stored on this computer. ${docs.missing ? `${docs.missing} of ${rows.length} key parts have none yet.` : "Every key part has one."}` }),
    el("p", { class: "muted small", text: "Download the PDF from the maker's site in your browser, then add it here. copperlint never downloads anything itself." }),
    list,
    el("div", { class: "group" }, el("h3", { text: "Add a datasheet" }), el("label", { class: "col" }, "Part number it is for", mpn), el("div", { class: "row-actions" }, pick), status, file));
}

// ---- connect a coding agent ---------------------------------------------------------------------------------

async function openAgentSetup() {
  frame("Connect a coding agent", el("p", { class: "muted", text: "Looking for Claude Code..." }));
  const st = await attempt(() => ctx.api.agentSetup());
  if (!st) return;
  const v = agentSetupView(st);
  const body = [el("p", { text: "A coding agent such as Claude Code can plan the board and move parts through copperlint. Connect it once; every board you open afterwards can use it." })];

  const claudeBox = el("div", { class: "group" }, el("h3", { text: "1. Add copperlint to Claude Code" }), el("p", { class: v.claude.state === "done" ? "ok-text" : "", text: v.claude.text }));
  if (v.claude.state === "todo") {
    const add = el("button", { type: "button", class: "primary", text: "Add copperlint to Claude Code" });
    add.addEventListener("click", async () => {
      const done = busy(add, "Adding...");
      const res = await attempt(() => ctx.api.agentSetupClaude());
      done();
      if (res) {
        ctx.toast(res.message);
        openAgentSetup();
      }
    });
    claudeBox.append(el("div", { class: "row-actions" }, add));
  }
  const again = el("button", { type: "button", text: "Check again" });
  again.addEventListener("click", () => openAgentSetup());
  claudeBox.append(el("div", { class: "row-actions" }, again));
  if (v.note) claudeBox.append(el("p", { class: "muted small", text: v.note }));
  body.push(claudeBox);

  const skillBox = el("div", { class: "group" }, el("h3", { text: "2. Install the copperlint skills" }),
    el("p", { class: "muted small", text: `They teach Claude Code how to plan and place with copperlint. They go to ${st.skills_dir}.` }),
    el("p", { class: v.skills.state === "done" ? "ok-text" : "", text: v.skills.text }));
  const inst = el("button", { type: "button", class: v.skills.state === "todo" ? "primary" : "", text: v.skills.state === "todo" ? "Install the skills" : "Update the skills" });
  inst.addEventListener("click", async () => {
    const done = busy(inst, "Copying...");
    const res = await attempt(() => ctx.api.agentSetupSkills(v.skills.state !== "todo"));
    done();
    if (res) {
      ctx.toast(`Skills: ${res.skills.map((s) => `${s.name} ${s.result}`).join(", ")}.`);
      openAgentSetup();
    }
  });
  skillBox.append(el("div", { class: "row-actions" }, inst));
  body.push(skillBox);

  body.push(el("div", { class: "group" }, el("h3", { text: "3. Ask" }),
    el("p", { text: "Start Claude Code (a new session picks up copperlint), keep this board open in KiCad, and ask for example: \"Plan this board with copperlint\" or \"Fix the HARD findings with copperlint\"." })));

  const copyJson = el("button", { type: "button", text: "Copy" });
  copyJson.addEventListener("click", () => ctx.copyText(v.json));
  body.push(el("details", {}, el("summary", { text: "Another MCP client" }),
    el("p", { class: "muted small", text: "Paste this into the client's MCP server configuration." }),
    el("pre", { class: "entry-text", text: v.json }), el("div", { class: "row-actions" }, copyJson),
    el("p", { class: "muted small", text: v.profiles })));
  frame("Connect a coding agent", ...body);
}
