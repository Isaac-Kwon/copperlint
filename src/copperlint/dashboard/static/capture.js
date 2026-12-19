// Correction capture: the Log tab's list of a person's moves that went against a finding, with a one-click "why".
// Local only: the rows come from this board's session logs and are never sent anywhere. The pure helpers are
// exported for the node tests; the DOM code is at the bottom.
import { t } from "./i18n.js";
import { clear, el } from "./dom.js";

export const ANSWERS = ["rule_wrong", "special", "later"];

export function answerLabel(a) {
  if (a === "rule_wrong") return t("capture.rule-wrong", "Rule wrong here");
  if (a === "special") return t("capture.special", "Special case");
  return t("capture.later", "Later");
}

export function kindLabel(k) {
  if (k === "new") return t("capture.kind.new", "new");
  if (k === "reappeared") return t("capture.kind.reappeared", "came back");
  return t("capture.kind.worse", "worse");
}

const num = (x) => (typeof x === "number" && Number.isFinite(x) ? String(Math.round(x * 100) / 100) : "");

/** "0.4 -> 1.3" from the stored before / after ({measured, cost | magnitude_mm} or null). */
export function changeText(row) {
  const side = (s) => (s ? num(s.cost ?? s.magnitude_mm ?? s.measured) : "");
  const b = side(row.before);
  const a = side(row.after);
  return `${b || t("capture.absent", "none")} -> ${a || t("capture.absent", "none")}`;
}

/** The per-rule table rows, in the server's order. */
export function ruleRows(byRule) {
  return Object.entries(byRule || {}).map(([rule, c]) => ({
    rule,
    near: c.near || 0,
    against: c.against || 0,
    rule_wrong: c.rule_wrong || 0,
    special: c.special || 0,
    later: c.later || 0,
    open: c.open || 0,
  }));
}

/** What a row says about its answer: null when open. */
export function answerText(row) {
  const a = row.answer;
  if (!a) return null;
  if (a.refused) return `${answerLabel(a.answer)}: ${a.message || t("capture.refused", "not written ({code})", { code: a.refused })}`;
  const e = a.entries?.length ? ` -> ${a.entries.join(", ")}` : "";
  return `${answerLabel(a.answer)}${e}`;
}

/** Which answer buttons a row offers: a kept answer closes the row; a refused one or "later" can be given again. */
export function rowButtons(row) {
  const a = row.answer;
  if (a && !a.refused && (a.answer === "rule_wrong" || a.answer === "special")) return [];
  return ANSWERS.filter((x) => !(a && !a.refused && a.answer === x));
}

/** The toast after an answer. `bad` when nothing was written for a reason the person must see. */
export function answerToast(res) {
  if (res.refused === "hard") {
    return { bad: false, text: res.allowable ? t("capture.hard-allowable", "A HARD finding cannot be waived; opening the allowance dialog.") : t("capture.hard-no", "A HARD finding cannot be waived, and this rule takes no allowance.") };
  }
  if (res.refused) return { bad: true, text: res.message || res.refused };
  if (res.entries?.length) return { bad: false, text: t("capture.wrote", "Saved {entries} in the plan file.", { entries: res.entries.join(", ") }) };
  return { bad: false, text: t("capture.noted", "Noted for later; nothing was changed.") };
}

/** An Undo is offered on a kept answer that wrote entries and was not undone already. */
export function canUndo(row) {
  const a = row.answer;
  return !!a && !a.refused && (a.answer === "rule_wrong" || a.answer === "special") && !!a.entries?.length && !row.undone;
}

/** The toast after an undo: what was removed, and what was already gone. */
export function undoToast(res) {
  const removed = res.removed || [];
  if (removed.length) return { bad: false, text: t("capture.undone", "Removed {entries} from the plan file.", { entries: removed.join(", ") }) };
  return { bad: false, text: t("capture.undone-gone", "Nothing to remove: the entries were already gone.") };
}

/** Plain refusal text for an undo; null when the code is not one of the three the server names. */
export function undoRefusal(e) {
  const ref = e?.details?.ref || e?.details?.entry || "";
  if (e?.code === "entry_changed") return t("capture.undo.changed", "Not undone: {ref} was changed after this answer, so it is left as it is.", { ref: ref || e.message });
  if (e?.code === "replaced_entry") return t("capture.undo.replaced", "Not undone: this answer replaced an older approved entry, and removing it would lose that one.");
  if (e?.code === "nothing_to_undo") return t("capture.undo.nothing", "Nothing to undo for this row.");
  return null;
}

// ---- DOM -----------------------------------------------------------------------------------------------------

let ctx = null; // { api, sid, name, setName, toast, errorText, openAllow, refresh }
let data = null;
let forSid = null;
let wanted = true; // load when the Log tab opens and after an answer
let loading = false;
let prompt = null; // { row, answer } waiting for a name
let host = null;
let draw = () => {};

export function initCapture(context) {
  ctx = context;
}

/** The Log tab was opened (or an answer was given): the next render loads the list again. */
export function reloadCapture() {
  wanted = true;
}

async function load() {
  const id = ctx.sid();
  if (!id || loading) return;
  loading = true;
  wanted = false;
  try {
    const doc = await ctx.api().corrections(id);
    if (id === ctx.sid()) {
      data = doc;
      forSid = id;
    }
  } catch {
    if (id === ctx.sid()) data = null;
  } finally {
    loading = false;
    draw();
  }
}

async function undo(row, by) {
  try {
    const res = await ctx.api().correctionUndo(ctx.sid(), { row: row.id, by });
    const note = undoToast(res);
    ctx.toast(note.text, note.bad);
    ctx.refresh?.();
  } catch (e) {
    ctx.toast(undoRefusal(e) || ctx.errorText(e), true);
  }
  wanted = true;
  draw();
}

async function answer(row, which, by) {
  try {
    const res = await ctx.api().correctionAnswer(ctx.sid(), { row: row.id, answer: which, by });
    const note = answerToast(res);
    ctx.toast(note.text, note.bad);
    if (res.refused === "hard" && res.allowable) ctx.openAllow({ id: row.violation, rule: row.rule });
    ctx.refresh?.();
  } catch (e) {
    ctx.toast(ctx.errorText(e), true);
  }
  wanted = true;
  draw();
}

function click(row, which) {
  const name = (ctx.name() || "").trim();
  if (name) return which === "undo" ? undo(row, name) : answer(row, which, name);
  prompt = { row, answer: which };
  draw();
}

function namePrompt() {
  const input = el("input", { id: "capture-name", type: "text", maxlength: "200", autocomplete: "name", "aria-label": t("tools.name.placeholder", "Your name") });
  const go = el("button", { type: "submit", text: t("capture.name-go", "Save answer") });
  const form = el("form", { class: "capture-name" }, el("label", {}, `${t("capture.name", "Your name (recorded with the answer)")} `, input), go);
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const n = input.value.trim();
    if (!n) return;
    ctx.setName(n);
    const p = prompt;
    prompt = null;
    if (p.answer === "undo") undo(p.row, n);
    else answer(p.row, p.answer, n);
  });
  return form;
}

function rowNode(row) {
  const said = answerText(row);
  const bar = el("div", { class: "row-actions" });
  for (const a of rowButtons(row)) {
    const b = el("button", { type: "button", text: answerLabel(a) });
    b.addEventListener("click", () => click(row, a));
    bar.append(b);
  }
  if (canUndo(row)) {
    const u = el("button", { type: "button", class: "capture-undo", text: t("capture.undo", "Undo"), title: t("capture.undo-tip", "Remove the entries this answer wrote from the plan file.") });
    u.addEventListener("click", () => click(row, "undo"));
    bar.append(u);
  }
  return el("li", { class: "capture-row" },
    el("span", { class: "mono", text: (row.refs || []).join(", ") }), " ",
    el("span", { text: `${row.rule} ${kindLabel(row.kind)}` }), " ",
    el("span", { class: "num", text: changeText(row) }), " ",
    el("time", { class: "muted", text: (row.t || "").slice(11, 19) }), " ",
    el("span", { class: "muted", title: t("capture.guess-tip", "A guess: the move and the finding are close, not proven related."), text: t("capture.guess", "guess") }),
    said ? el("div", { class: "muted", text: said }) : null,
    row.undone ? el("div", { class: "muted", text: t("capture.was-undone", "Answer undone by {by}; you can answer again.", { by: row.undone.by || "" }) }) : null, bar);
}

/** Fill the capture box at the top of the Log tab. Loads once per open of the tab and after an answer. */
export function renderCapture(root) {
  if (!ctx) return;
  if (!host) host = el("div", { id: "capture-list", class: "capture-list" });
  draw = () => paint();
  root.prepend(host);
  if ((wanted || forSid !== ctx.sid()) && ctx.sid()) load();
  paint();
}

function paint() {
  if (!host) return;
  clear(host);
  if (!data || forSid !== ctx?.sid() || (!data.rows.length && !Object.keys(data.by_rule || {}).length)) return;
  host.append(el("h3", { text: t("capture.title", "Moves that went against a finding") }));
  const rules = ruleRows(data.by_rule);
  if (rules.length) {
    const head = el("tr", {}, ...[t("capture.col.rule", "Rule"), t("capture.col.near", "Near moves"), t("capture.col.against", "Against"), t("capture.col.wrong", "Rule wrong"), t("capture.col.special", "Special"), t("capture.col.later", "Later"), t("capture.col.open", "Open")].map((h) => el("th", { text: h })));
    const body = el("tbody");
    for (const r of rules) body.append(el("tr", {}, el("td", { text: r.rule }), ...[r.near, r.against, r.rule_wrong, r.special, r.later, r.open].map((n) => el("td", { class: "num", text: String(n) }))));
    host.append(el("table", { class: "mini" }, el("thead", {}, head), body));
  }
  if (prompt) host.append(namePrompt());
  if (data.rows.length) host.append(el("ul", { class: "capture-rows" }, ...data.rows.map(rowNode)));
  if (data.truncated) host.append(el("p", { class: "muted", text: t("capture.truncated", "Only the newest rows are shown.") }));
}
