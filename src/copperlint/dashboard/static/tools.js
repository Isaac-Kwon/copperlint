// The window's tools for work that once needed a terminal: review and approve the plan, choose a fab profile,
// bring in a plan made elsewhere, add datasheets, and connect a coding agent. Each opens in one dialog, so
// the Flow tab can re-render underneath without losing what the person is typing.
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import { clearConfirmText, clearToast, heldChoices, heldConfirmText, heldRelease } from "./pure.js";
import { citationRows, filterChips, openPolicy, openPriorities, rowActions, statusBadge } from "./review.js";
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
  const close = el("button", { type: "button", text: t("common.close", "Close") });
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

function nameField() {
  const input = el("input", { type: "text", value: ctx.name(), placeholder: t("tools.name.placeholder", "Your name"), autocomplete: "name", spellcheck: "false", "aria-label": t("tools.name.aria", "Your name, recorded with each approval") });
  input.addEventListener("change", () => ctx.setName(input.value.trim()));
  return { input, label: el("label", { class: "col" }, t("tools.name.label", "Your name (recorded with each approval)"), input) };
}

/** Open the tool for a flow button's `op`. */
export function openTool(op) {
  if (op === "approve") return openReview();
  if (op === "review_all") return openReview("all");
  if (op === "fab") return openFab();
  if (op === "import_plan") return openImport();
  if (op === "documents") return openDocuments();
  if (op === "agent_setup") return openAgentSetup();
  if (op === "found_placement") return openFresh();
  if (op === "clear_board") return openClear();
  return null;
}

// ---- start fresh: ignore the current placement --------------------------------------------------------------

/** Turn the switch off: the current placement counts again. Nothing is asked; nothing moves. */
export async function useCurrentPlacement() {
  const res = await attempt(() => ctx.api.foundPlacement(ctx.sid(), "keep"));
  if (!res) return;
  ctx.toast(t("fresh.toast-off", "The current placement counts again."));
  ctx.refresh();
}

/**
 * Turn the switch on. Asks every time which held parts to release (a held part is one a person moved in KiCad):
 * released parts become like any other unlocked part, kept holds stay where they are. Locked parts are anchors
 * either way. Nothing moves.
 */
async function openFresh() {
  const id = ctx.sid();
  frame(t("fresh.dialog-title", "Ignore the current placement"), el("p", { class: "muted", text: t("fresh.reading", "Reading the held parts...") }));
  const doc = await attempt(() => ctx.api.holds(id));
  if (!doc || id !== ctx.sid()) return;
  const { rows, pending } = heldChoices(doc);
  const picked = new Set();
  const confirm = el("button", { type: "button", class: "primary" });
  const body = [
    el("p", { text: t("fresh.explain", "The positions found on the board will carry no intent: the placer starts from scratch, the assembly stages every part that is not locked or held anew, and a coding agent plans from the documents and the netlist only. Nothing moves now. Locked parts stay where they are as anchors.") }),
    el("p", { class: "muted small", text: t("fresh.persist", "The choice is kept for this board in the design intent file (project.found_placement) until you turn it off.") }),
  ];
  if (pending) body.push(el("p", { class: "finding warning", text: t("fresh.pending", "{n} parts of a bulk change still wait for your decision; decide that first.", { n: pending }) }));
  const update = () => {
    confirm.textContent = heldConfirmText(picked.size, rows.length);
  };
  body.push(...heldQuestion(rows, picked, update));
  update();
  confirm.addEventListener("click", async () => {
    const done = busy(confirm, t("fresh.saving", "Saving..."));
    const res = await attempt(() => ctx.api.foundPlacement(ctx.sid(), "ignore", heldRelease(rows, picked)));
    done();
    if (!res) return;
    const n = res.released?.length ?? 0;
    ctx.toast(n ? t("fresh.toast-on-released", "Ignoring the current placement; released {n} hold(s).", { n }) : t("fresh.toast-on", "Ignoring the current placement."));
    ctx.refresh();
    dialog().close();
  });
  body.push(el("div", { class: "row-actions" }, confirm));
  frame(t("fresh.dialog-title", "Ignore the current placement"), ...body);
}

/** The question about held parts, as checkbox rows: `[]` when nothing is held. `update` runs after each change. */
function heldQuestion(rows, picked, update) {
  if (!rows.length) return [];
  const out = [el("p", { text: rows.length === 1 ? t("fresh.held-one", "1 part is held (you moved it in KiCad). Release its hold to treat it like any other part, or keep it where it is.") : t("fresh.held-many", "{n} parts are held (you moved them in KiCad). Choose which holds to release; the rest stay where they are and are respected.", { n: rows.length }) })];
  const list = el("ul", { class: "plain held-list" });
  const boxes = [];
  for (const r of rows) {
    const box = el("input", { type: "checkbox", "aria-label": t("fresh.release-ref", "Release the hold of {ref}", { ref: r.ref }) });
    box.addEventListener("change", () => {
      if (box.checked) picked.add(r.id);
      else picked.delete(r.id);
      update();
    });
    boxes.push([r, box]);
    list.append(el("li", {}, el("label", { class: "chk" }, box, ` ${r.ref}`)));
  }
  const all = el("button", { type: "button", text: t("fresh.select-all", "Select all") });
  const none = el("button", { type: "button", text: t("fresh.select-none", "Select none") });
  const set = (on) => {
    for (const [r, box] of boxes) {
      box.checked = on;
      if (on) picked.add(r.id);
      else picked.delete(r.id);
    }
    update();
  };
  all.addEventListener("click", () => set(true));
  none.addEventListener("click", () => set(false));
  out.push(el("div", { class: "row-actions" }, all, none), list);
  return out;
}

/**
 * "Clear the board": a person's action only (the window; no agent, MCP tool or command can do it). Takes every
 * part that may move off the board into a grid beside the outline, as one change (one undo step in KiCad, a
 * change to the copy offline), and turns "ignore the current placement" on. Asks every time which held parts
 * to release; locked parts never move. The HARD findings rise on purpose until the parts are placed again.
 */
async function openClear() {
  const id = ctx.sid();
  const title = t("clear.dialog-title", "Clear the board");
  frame(title, el("p", { class: "muted", text: t("fresh.reading", "Reading the held parts...") }));
  const doc = await attempt(() => ctx.api.holds(id));
  if (!doc || id !== ctx.sid()) return;
  const { rows, pending } = heldChoices(doc);
  const picked = new Set();
  const confirm = el("button", { type: "button", class: "primary" });
  const body = [
    el("p", { text: t("clear.explain", "Every part that is not locked moves off the board into a grid beside the outline. Locked parts never move.") }),
    el("p", { class: "finding warning", text: t("clear.hard", "The parts will be off the board, so HARD-OUTLINE findings will rise until they are placed again. This is expected, and this is the only action that keeps such a rise.") }),
    el("p", { class: "muted small", text: t("clear.undo", "In KiCad it is one undo step (Ctrl+Z). On an offline session it changes the copy; your board file is never written. It also turns on ignoring the current placement.") }),
  ];
  if (pending) body.push(el("p", { class: "finding warning", text: t("fresh.pending", "{n} parts of a bulk change still wait for your decision; decide that first.", { n: pending }) }));
  const update = () => {
    confirm.textContent = clearConfirmText(picked.size, rows.length);
  };
  body.push(...heldQuestion(rows, picked, update));
  update();
  confirm.addEventListener("click", async () => {
    const done = busy(confirm, t("clear.working", "Clearing..."));
    const res = await attempt(() => ctx.api.clearBoard(ctx.sid(), heldRelease(rows, picked)));
    done();
    if (!res) return;
    ctx.toast(clearToast(res));
    ctx.refresh();
    dialog().close();
  });
  body.push(el("div", { class: "row-actions" }, confirm));
  frame(title, ...body);
}

// ---- review and approve the plan ---------------------------------------------------------------------------

async function openReview(show = "proposed") {
  const id = ctx.sid();
  const lead = el("p", { class: "muted", text: t("tools.review.reading", "Reading the plan...") });
  frame(t("tools.review.title", "Review and approve the plan"), lead);
  const review = await attempt(() => ctx.api.intentReview(id));
  if (!review || id !== ctx.sid()) return;
  renderReview(review, show);
}

function renderReview(review, show) {
  const picked = new Set();
  const rows = reviewRows(review, { show });
  const who = nameField();
  const body = [];
  body.push(el("p", { text: reviewHeadline(review) }));
  body.push(el("p", { class: "muted small", text: t("tools.review.note", "Only approved entries change the lint and the placer. An agent only ever proposes; approving is yours. Entries you do not agree with can stay proposed: they have no effect.") }));
  for (const f of review.file_findings || []) {
    if (f.severity !== "info") body.push(el("p", { class: `finding ${f.severity}`, text: f.severity === "error" ? t("tools.review.file-error", "Error in {path}: {message}", { path: f.path, message: f.message }) : t("tools.review.file-warning", "Warning in {path}: {message}", { path: f.path, message: f.message }) }));
  }
  body.push(who.label);
  const person = () => {
    const name = who.input.value.trim();
    if (name) ctx.setName(name);
    else {
      ctx.toast(t("tools.review.need-name", "Enter your name first: it is recorded with each approval."), true);
      who.input.focus();
    }
    return name;
  };
  const rc = { ...ctx, person, attempt, reopen: (to = show) => openReview(to) };
  const settings = el("div", { class: "row-actions" });
  for (const [id, text, open] of [["review-policy", t("review.policy.open", "Approval policy..."), openPolicy], ["review-priorities", t("review.pri.open", "Rule priorities..."), openPriorities]]) {
    const b = el("button", { type: "button", id, text });
    b.addEventListener("click", () => open(rc));
    settings.append(b);
  }
  body.push(filterChips(review, show, (to) => renderReview(review, to)), settings);
  const count = el("span", { class: "muted" });
  const approveSel = el("button", { type: "button", class: "primary", text: t("tools.review.approve-selected", "Approve selected") });
  const update = () => {
    approveSel.disabled = picked.size === 0;
    count.textContent = picked.size ? t("tools.review.selected", "{n} selected", { n: picked.size }) : "";
  };
  const list = el("ul", { class: "plain review-list" });
  if (!rows.length) list.append(el("li", { class: "muted", text: show === "all" ? t("tools.review.no-entries", "The intent file has no entries.") : show === "proposed" ? t("tools.review.no-proposed", "No proposed entries.") : t("review.none", "No entries of this kind.") }));
  for (const r of rows) {
    const box = el("input", { type: "checkbox", "aria-label": t("tools.review.approve-ref", "Approve {ref}", { ref: r.ref }) });
    box.disabled = !r.checkable;
    box.addEventListener("change", () => {
      if (box.checked) picked.add(r.ref);
      else picked.delete(r.ref);
      update();
    });
    const main = el("div", { class: "grow" },
      el("div", {}, el("span", { class: "mono", text: r.ref }), " ", statusBadge(r)),
      el("div", { text: r.summary }));
    if (r.note) main.append(el("div", { class: "muted", text: r.note }));
    if (r.citations.length) main.append(...citationRows(r, rc));
    else for (const c of r.cites) main.append(el("div", { class: "cite", text: c }));
    for (const f of r.findings) main.append(el("div", { class: `finding ${f.level}`, text: f.text }));
    if (r.why && r.status === "proposed") main.append(el("div", { class: "muted", text: t("tools.review.cannot", "Cannot be approved yet ({why}).", { why: r.why }) }));
    if (r.text) main.append(el("details", {}, el("summary", { text: t("tools.review.show-entry", "Show the entry") }), el("pre", { class: "entry-text", text: r.text })));
    main.append(rowActions(r, rc));
    list.append(el("li", {}, box, main));
  }
  body.push(list);
  const run = async (btn, payload, what) => {
    const name = who.input.value.trim();
    if (!name) {
      ctx.toast(t("tools.review.need-name", "Enter your name first: it is recorded with each approval."), true);
      who.input.focus();
      return;
    }
    ctx.setName(name);
    const done = busy(btn, t("tools.review.approving", "Approving..."));
    const res = await attempt(() => ctx.api.intentApprove(ctx.sid(), { ...payload, by: name }));
    done();
    if (!res) return;
    const n = res.approved.length;
    ctx.toast(n ? (n === 1 ? t("tools.review.approved-one", "Approved 1 entry ({what}).", { what }) : t("tools.review.approved-many", "Approved {n} entries ({what}).", { n, what })) : t("tools.review.approved-none", "Nothing was approved."));
    ctx.refresh();
    openReview(show);
  };
  approveSel.addEventListener("click", () => run(approveSel, { refs: [...picked] }, t("tools.review.what-selected", "selected")));
  const approveAll = el("button", { type: "button", text: t("tools.review.approve-all", "Approve all {n} without errors", { n: review.approvable }) });
  approveAll.disabled = !review.approvable;
  let armedUntil = 0;
  approveAll.addEventListener("click", () => {
    if (Date.now() > armedUntil) {
      armedUntil = Date.now() + 4000;
      approveAll.textContent = t("tools.review.confirm-all", "Confirm: approve {n}", { n: review.approvable });
      setTimeout(() => {
        approveAll.textContent = t("tools.review.approve-all", "Approve all {n} without errors", { n: review.approvable });
      }, 4000);
      return;
    }
    armedUntil = 0;
    run(approveAll, { all_proposed: true }, t("tools.review.what-all", "all without errors"));
  });
  update();
  body.push(el("div", { class: "row-actions" }, approveSel, approveAll, count));
  if (review.intent) body.push(el("p", { class: "muted small", text: t("tools.review.file", "File: {path} (approvals are also logged beside it).", { path: review.intent }) }));
  frame(t("tools.review.title", "Review and approve the plan"), ...body);
}

// ---- fab profile --------------------------------------------------------------------------------------------

async function openFab() {
  const id = ctx.sid();
  frame(t("tools.fab.title", "Fab profile"), el("p", { class: "muted", text: t("tools.fab.reading", "Reading the profiles...") }));
  const review = await attempt(() => ctx.api.intentReview(id));
  if (!review || id !== ctx.sid()) return;
  const current = review.fab_profile;
  const list = el("ul", { class: "plain" });
  const choices = [{ id: "", name: t("tools.fab.none", "None"), description: t("tools.fab.none-desc", "Use copperlint's rule defaults for clearances.") }, ...(review.fab_profiles || [])];
  for (const p of choices) {
    const radio = el("input", { type: "radio", name: "fab", value: p.id, ...(p.id === (current || "") ? { checked: true } : {}) });
    list.append(el("li", {}, el("label", { class: "grow fab-choice" }, radio, el("span", {}, el("strong", { text: p.id || p.name }), el("span", { class: "muted", text: ` ${p.description}` })))));
  }
  const save = el("button", { type: "button", class: "primary", text: t("tools.fab.use", "Use this profile") });
  save.addEventListener("click", async () => {
    const pick = list.querySelector("input[name=fab]:checked")?.value ?? "";
    const done = busy(save, t("tools.fab.saving", "Saving..."));
    const res = await attempt(() => ctx.api.intentFab(ctx.sid(), pick || null));
    done();
    if (!res) return;
    ctx.toast(pick ? t("tools.fab.set", "Fab profile set to {name}.", { name: pick }) : t("tools.fab.removed", "Fab profile removed: the rule defaults apply."));
    ctx.refresh();
    dialog().close();
  });
  const unknown = current && !choices.some((c) => c.id === current) ? el("p", { class: "finding warning", text: t("tools.fab.unknown", "The intent file names {name}, which is not one of these profiles.", { name: current }) }) : null;
  frame(t("tools.fab.title", "Fab profile"),
    el("p", { text: t("tools.fab.intro", "The fab profile sets the clearances and limits of your board maker. It is written into the design intent file (project.fab_profile).") }),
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
    if (f.size > 512 * 1024) return out.append(el("p", { class: "finding error", text: t("tools.import.too-large", "{name} is larger than 512 KB.", { name: f.name }) }));
    const text = await f.text();
    out.append(el("p", { class: "muted", text: t("tools.import.checking", "Checking the plan...") }));
    const res = await attempt(() => ctx.api.intentMerge(ctx.sid(), text, false));
    clear(out);
    if (res) showMerge(out, res, text);
  });
  frame(t("tools.import.title", "Import a plan file"),
    el("p", { text: t("tools.import.intro", "A plan made by another planner or tool (a copperlint/intent@0 YAML file) comes in as proposed entries. Nothing is approved on the way in, and entries that arrive approved are refused.") }),
    el("label", { class: "col" }, t("tools.import.file", "Plan file"), file), out);
}

function showMerge(out, res, text) {
  const v = mergeView(res);
  out.append(el("p", { text: v.headline }));
  for (const line of v.lines) out.append(el("p", { class: "muted", text: line }));
  if (v.changes.length) out.append(el("details", { open: v.changes.length <= 12 }, el("summary", { text: t("tools.import.changes", "{n} changes", { n: v.changes.length }) }), el("pre", { class: "entry-text", text: v.changes.join("\n") })));
  if (v.canWrite) {
    const go = el("button", { type: "button", class: "primary", text: t("tools.import.bring-in", "Bring the plan in") });
    go.addEventListener("click", async () => {
      const done = busy(go, t("tools.import.writing", "Writing..."));
      const r = await attempt(() => ctx.api.intentMerge(ctx.sid(), text, true));
      done();
      if (!r) return;
      clear(out);
      showMerge(out, r, text);
      ctx.refresh();
      const next = el("button", { type: "button", text: t("tools.import.review-now", "Review and approve now") });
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
    r.onerror = () => reject(r.error || new Error(t("tools.doc.cannot-read", "cannot read the file")));
    r.readAsDataURL(file);
  });
}

async function openDocuments() {
  const id = ctx.sid();
  frame(t("tools.doc.title", "Datasheets"), el("p", { class: "muted", text: t("tools.doc.reading", "Reading the parts...") }));
  const docs = await attempt(() => ctx.api.documents(id));
  if (!docs || id !== ctx.sid()) return;
  const rows = documentRows(docs);
  const file = el("input", { type: "file", accept: ".pdf,.html,.htm,application/pdf,text/html", hidden: true });
  const mpn = el("input", { type: "text", placeholder: t("tools.doc.mpn-placeholder", "Part number, e.g. TPS62130"), spellcheck: "false", autocomplete: "off" });
  const status = el("p", { class: "muted", role: "status" });
  const pick = el("button", { type: "button", class: "primary", text: t("tools.doc.choose", "Choose a PDF...") });
  pick.addEventListener("click", () => file.click());
  file.addEventListener("change", async () => {
    const f = file.files?.[0];
    file.value = "";
    const problem = documentFileProblem(f);
    if (problem) return ctx.toast(problem, true);
    const done = busy(pick, t("tools.doc.adding", "Adding..."));
    status.textContent = t("tools.doc.reading-file", "Reading {name} (a large PDF takes a few seconds)...", { name: f.name });
    const res = await attempt(async () => ctx.api.addDocument(ctx.sid(), { name: f.name, data: await readBase64(f), mpn: mpn.value.trim() || null }));
    done();
    status.textContent = "";
    if (!res) return;
    ctx.toast(res.text_error ? t("tools.doc.stored-no-text", "Stored {name}, but its text could not be read ({error}).", { name: f.name, error: res.text_error }) : t("tools.doc.stored", "Stored {name} ({pages} pages) for {mpn}.", { name: f.name, pages: res.pages, mpn: res.mpn || t("tools.doc.no-mpn-short", "no part number") }), !!res.text_error);
    ctx.refresh();
    openDocuments();
  });
  const list = el("ul", { class: "plain" });
  for (const r of rows) {
    const use = el("button", { type: "button", text: r.missing ? t("tools.doc.add-pdf", "Add its PDF...") : t("tools.doc.add-another", "Add another...") });
    use.addEventListener("click", () => {
      mpn.value = r.mpn || r.part;
      file.click();
    });
    const what = el("div", { class: "grow" }, el("strong", { text: r.part || t("tools.doc.no-mpn", "(no part number)") }), el("span", { class: "muted", text: ` ${r.refs}` }),
      el("div", { class: r.missing ? "finding warning" : "muted", text: r.missing ? t("tools.doc.none-stored", "No datasheet stored.") : t("tools.doc.stored-list", "Stored: {docs}", { docs: r.docs }) }));
    if (r.link) what.append(el("div", {}, el("a", { href: r.link, target: "_blank", rel: "noopener noreferrer", text: t("tools.doc.open-link", "Open the datasheet link of this part") })));
    list.append(el("li", {}, what, use));
  }
  frame(t("tools.doc.title", "Datasheets"),
    el("p", { text: `${t("tools.doc.intro", "The planner cites layout limits only from datasheets stored on this computer.")} ${docs.missing ? t("tools.doc.missing", "{missing} of {total} key parts have none yet.", { missing: docs.missing, total: rows.length }) : t("tools.doc.all-have", "Every key part has one.")}` }),
    el("p", { class: "muted small", text: t("tools.doc.download-note", "Download the PDF from the maker's site in your browser, then add it here. copperlint never downloads anything itself.") }),
    list,
    el("div", { class: "group" }, el("h3", { text: t("tools.doc.add-heading", "Add a datasheet") }), el("label", { class: "col" }, t("tools.doc.mpn-label", "Part number it is for"), mpn), el("div", { class: "row-actions" }, pick), status, file));
}

// ---- connect a coding agent ---------------------------------------------------------------------------------

async function openAgentSetup() {
  frame(t("tools.agent.title", "Connect a coding agent"), el("p", { class: "muted", text: t("tools.agent.looking", "Looking for Claude Code...") }));
  const st = await attempt(() => ctx.api.agentSetup());
  if (!st) return;
  const v = agentSetupView(st);
  const body = [el("p", { text: t("tools.agent.intro", "A coding agent such as Claude Code can plan the board and move parts through copperlint. Connect it once; every board you open afterwards can use it.") })];

  const claudeBox = el("div", { class: "group" }, el("h3", { text: t("tools.agent.step1", "1. Add copperlint to Claude Code") }), el("p", { class: v.claude.state === "done" ? "ok-text" : "", text: v.claude.text }));
  if (v.claude.state === "todo") {
    const add = el("button", { type: "button", class: "primary", text: t("tools.agent.add", "Add copperlint to Claude Code") });
    add.addEventListener("click", async () => {
      const done = busy(add, t("tools.doc.adding", "Adding..."));
      const res = await attempt(() => ctx.api.agentSetupClaude());
      done();
      if (res) {
        ctx.toast(res.message);
        openAgentSetup();
      }
    });
    claudeBox.append(el("div", { class: "row-actions" }, add));
  }
  const again = el("button", { type: "button", text: t("tools.agent.check-again", "Check again") });
  again.addEventListener("click", () => openAgentSetup());
  claudeBox.append(el("div", { class: "row-actions" }, again));
  if (v.note) claudeBox.append(el("p", { class: "muted small", text: v.note }));
  body.push(claudeBox);

  const skillBox = el("div", { class: "group" }, el("h3", { text: t("tools.agent.step2", "2. Install the copperlint skills") }),
    el("p", { class: "muted small", text: t("tools.agent.skills-note", "They teach Claude Code how to plan and place with copperlint. They go to {dir}.", { dir: st.skills_dir }) }),
    el("p", { class: v.skills.state === "done" ? "ok-text" : "", text: v.skills.text }));
  const inst = el("button", { type: "button", class: v.skills.state === "todo" ? "primary" : "", text: v.skills.state === "todo" ? t("tools.agent.install", "Install the skills") : t("tools.agent.update", "Update the skills") });
  inst.addEventListener("click", async () => {
    const done = busy(inst, t("tools.agent.copying", "Copying..."));
    const res = await attempt(() => ctx.api.agentSetupSkills(v.skills.state !== "todo"));
    done();
    if (res) {
      ctx.toast(t("tools.agent.skills-result", "Skills: {list}.", { list: res.skills.map((s) => `${s.name} ${s.result}`).join(", ") }));
      openAgentSetup();
    }
  });
  skillBox.append(el("div", { class: "row-actions" }, inst));
  body.push(skillBox);

  body.push(el("div", { class: "group" }, el("h3", { text: t("tools.agent.step3", "3. Ask") }),
    el("p", { text: t("tools.agent.ask", "Start Claude Code (a new session picks up copperlint), keep this board open in KiCad, and ask for example: \"Plan this board with copperlint\" or \"Fix the HARD findings with copperlint\".") })));

  const copyJson = el("button", { type: "button", text: t("common.copy", "Copy") });
  copyJson.addEventListener("click", () => ctx.copyText(v.json));
  body.push(el("details", {}, el("summary", { text: t("tools.agent.other", "Another MCP client") }),
    el("p", { class: "muted small", text: t("tools.agent.paste", "Paste this into the client's MCP server configuration.") }),
    el("pre", { class: "entry-text", text: v.json }), el("div", { class: "row-actions" }, copyJson),
    el("p", { class: "muted small", text: v.profiles })));
  frame(t("tools.agent.title", "Connect a coding agent"), ...body);
}
