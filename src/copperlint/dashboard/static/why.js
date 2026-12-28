// What a person can see of how copperlint decided: where a limit came from and the evidence of the entry that set
// it, the rules that did not run, the heuristic defaults used, the report's summary and what a placer job did.
// Read only: everything comes from the report page, the plan review and the job the window already reads.
import { t } from "./i18n.js";
import { clear, dl, el } from "./dom.js";
import { fmt } from "./pure.js";

const HEURISTIC = "(heuristic)";

// ---- pure: rows from the report body -------------------------------------------------------------------------

const ruleEntry = (body, rule) => body?.ruleset?.rules?.[rule];
const withUnit = (value, unit) => {
  if (value === null || value === undefined) return "";
  const text = typeof value === "number" ? fmt(value) : String(value);
  return unit && unit !== "none" ? `${text} ${unit}` : text;
};

/** The value that layer set, in its own unit: a finding's limit can be a derived quantity in another one. */
function sourceValue(v, layer, param, fab, override) {
  if (layer === "instance" && override) return withUnit(override.value, override.unit);
  if (layer === "fab" && fab) return withUnit(fab.value, fab.unit);
  if (layer !== "instance" && layer !== "fab" && param) return withUnit(param.value);
  return withUnit(v.limit, v.unit);
}

/** Where the limit of a finding came from, or null when the finding names none. */
export function limitSource(v, body) {
  const src = v?.limit_source;
  if (!src) return null;
  const param = ruleEntry(body, v.rule)?.params?.[src.param];
  const fab = src.layer === "fab" ? body?.fab_applied?.[src.param] : undefined;
  const override = src.layer === "instance"
    ? (body?.overrides || []).find((o) => o.entry === src.entry && o.rule === v.rule && o.param === src.param && (!src.key || o.key === src.key))
    : undefined;
  return {
    param: src.param,
    layer: src.layer,
    value: sourceValue(v, src.layer, param, fab, override),
    entry: src.entry || "",
    key: src.key || "",
    cited: src.layer === "instance" ? !!src.cited : null,
    citations: override?.citations || [],
    source: override?.source || fab?.source || param?.source || "",
    level: fab?.level || "",
    profile: fab?.profile || "",
  };
}

/** Rules of the report that did not run, by id, with the reason the engine gave. */
export function inactiveRules(body) {
  return Object.entries(body?.ruleset?.rules || {})
    .filter(([, r]) => r.status !== "ran")
    .map(([rule, r]) => ({ rule, tier: r.tier || "", status: r.status, reason: r.reason || "" }))
    .sort((a, b) => (a.rule < b.rule ? -1 : a.rule > b.rule ? 1 : 0));
}

/** Parameters of the rules that ran whose value is a heuristic default, with the findings that used it. */
export function heuristicDefaults(body, violations = []) {
  const out = [];
  const rules = body?.ruleset?.rules || {};
  for (const rule of Object.keys(rules).sort()) {
    if (rules[rule].status !== "ran") continue;
    for (const name of Object.keys(rules[rule].params || {}).sort()) {
      const p = rules[rule].params[name];
      // A value the board or the ruleset set is not the default any more.
      if (p.origin || !String(p.source).includes(HEURISTIC)) continue;
      const usedBy = violations
        .filter((v) => v.rule === rule && v.limit_source?.param === name && v.limit_source.layer === "default")
        .map((v) => v.id);
      out.push({ rule, param: name, value: p.value, source: p.source, used_by: usedBy });
    }
  }
  return out;
}

/** The parts of the report that are not findings. */
export function summaryRows(body) {
  const s = body?.summary || {};
  const unknowns = new Map();
  for (const u of s.unknowns || []) {
    if (!unknowns.has(u.kind)) unknowns.set(u.kind, []);
    unknowns.get(u.kind).push({ detail: u.detail, refs: u.refs || [] });
  }
  return {
    manual: (body?.manual || []).map((m) => ({
      item: m.item,
      title: m.title,
      state: m.state,
      how: m.how_to_check || "",
      verdict: m.attestation?.verdict || "",
      by: m.attestation?.by || "",
    })),
    manualCounts: s.manual || {},
    coverage: s.coverage || null,
    unknowns: [...unknowns.keys()].sort().map((kind) => ({ kind, items: unknowns.get(kind) })),
    excluded: s.excluded_nets || [],
    profile: body?.ruleset?.priority_profile || "",
    weights: Object.entries(body?.ruleset?.priority_weights || {}).sort(([a], [b]) => (a < b ? -1 : 1)),
    overrideCounts: s.overrides || {},
    overrides: body?.overrides || [],
    fab: Object.keys(body?.fab_applied || {}).sort().map((name) => ({ name, ...body.fab_applied[name] })),
  };
}

const stopText = (stopped) => ({
  converged: t("why.job.stop-converged", "no further gain"),
  budget: t("why.job.stop-budget", "work budget used up"),
  time_cap: t("why.job.stop-time", "time cap reached; the best placement so far was taken"),
})[stopped] ?? stopped;

/** What a placer job did, as [label, value] pairs; empty values are left out. */
export function jobRows(result, launch = {}) {
  const r = { ...launch, ...(result || {}) };
  const list = (x) => (x || []).join(", ");
  const rows = [
    [t("why.job.mode", "Mode"), r.mode_reason ? `${r.mode} (${r.mode_reason})` : r.mode],
    [t("why.job.seed", "Seed"), r.seed],
    [t("why.job.cap", "Time cap"), typeof r.time_cap_s === "number" ? `${fmt(r.time_cap_s)} s` : null],
    [t("why.job.stopped", "Stopped because"), r.stopped ? stopText(r.stopped) : null],
    [t("why.job.applied", "Applied"), r.applied === undefined ? null : r.applied ? t("why.yes", "yes") : t("why.no", "no")],
    [t("why.job.moved", "Parts moved"), r.moved_refs ? r.moved_refs.length : null],
    [t("why.job.frozen", "Parts kept in place, by reason"), Object.entries(r.frozen || {}).sort(([a], [b]) => (a < b ? -1 : 1)).map(([k, n]) => `${k} ${n}`).join(", ")],
    [t("why.job.patterns", "Patterns held rigid"), list(r.patterns_held)],
    [t("why.job.pattern-notes", "Pattern notes"), (r.pattern_notes || []).join("; ")],
    [t("why.job.part-gap", "Gap kept between parts"), typeof r.part_gap_mm === "number" ? `${fmt(r.part_gap_mm)} mm` : null],
    [t("why.job.unplaceable", "Could not be placed"), list(r.unplaceable)],
  ];
  return rows.filter(([, v]) => v !== undefined && v !== null && v !== "");
}

// ---- state -----------------------------------------------------------------------------------------------------

let ctx = null;
const W = {
  meta: null, // the report body without its findings
  sid: null,
  violations: [],
  review: null, // {key, promise, rows}
  jobs: new Map(), // job id -> finished placer job view
  open: new Set(), // ids of the opened blocks
};

export function initWhy(context) {
  ctx = context;
}

export function resetWhy() {
  Object.assign(W, { meta: null, sid: null, violations: [], review: null });
  W.jobs.clear();
}

export function setWhyReport(sid, body, violations) {
  const meta = { ...body };
  delete meta.violations;
  Object.assign(W, { meta, sid, violations });
}

export function noteJob(view) {
  if (view?.kind !== "place" || view.status === "running" || view.status === "queued") return;
  W.jobs.set(view.job, view);
}

const current = () => (W.meta && W.sid === ctx.sid() ? W.meta : null);

// ---- entry evidence --------------------------------------------------------------------------------------------

/** The plan review of the session, read once per report state. */
function reviewRowsNow() {
  const key = `${ctx.sid()}|${current()?.state_hash}`;
  if (W.review?.key !== key) {
    const review = { key, rows: null };
    review.promise = ctx.guarded(ctx.api.intentReview(ctx.sid())).then((doc) => {
      review.rows = doc?.entries || [];
      return review.rows;
    });
    W.review = review;
  }
  return W.review;
}

function fillEvidence(box, ref, rows) {
  clear(box);
  const row = rows.find((r) => r.ref === ref);
  if (!row) {
    box.append(el("p", { class: "muted", text: t("why.entry.none", "The plan review does not list the entry {ref}.", { ref }) }));
    return;
  }
  box.append(dl([
    [t("why.entry.status", "Entry status"), row.status],
    [t("why.entry.by", "Written by"), row.by],
    [t("why.entry.approved-by", "Approved by"), row.approved_by],
    [t("why.entry.evidence", "Evidence"), row.summary],
    [t("why.entry.note", "Note"), row.note],
  ]));
  const cites = row.citations || [];
  if (!cites.length) box.append(el("p", { class: "muted", text: t("why.entry.no-citation", "The entry has no citation.") }));
  else box.append(el("ul", {}, ...cites.map((c) => el("li", { text: [c.doc || c.mpn, c.page ? `p. ${c.page}` : "", c.quote].filter(Boolean).join(" - ") }))));
}

function evidence(ref) {
  const box = el("div", { id: "why-entry", "aria-live": "polite" });
  const review = reviewRowsNow();
  if (review.rows) fillEvidence(box, ref, review.rows);
  else {
    box.append(el("p", { class: "muted", text: t("why.entry.reading", "Reading the entry...") }));
    review.promise.then((rows) => fillEvidence(box, ref, rows));
  }
  return box;
}

// ---- rendering: detail -------------------------------------------------------------------------------------------

const layerText = (layer) => ({
  instance: t("why.layer.instance", "an intent entry for these parts"),
  board: t("why.layer.board", "a board setting in the intent"),
  ruleset: t("why.layer.ruleset", "the ruleset"),
  fab: t("why.layer.fab", "the fab profile"),
  default: t("why.layer.default", "the rule default"),
})[layer] ?? layer;

/** The "Why this limit" block of the Detail tab. */
export function whyDetail(v) {
  const box = el("section", { id: "why-panel" }, el("h2", { text: t("why.title", "Why this limit") }));
  const src = limitSource(v, current());
  if (!src) {
    box.append(el("p", { class: "muted", text: t("why.none", "The report names no limit source for this finding.") }));
    return box;
  }
  const cites = src.citations.map((c) => [c.doc, c.page ? `p. ${c.page}` : ""].filter(Boolean).join(" ")).join(", ");
  const list = dl([
    [t("why.layer", "Set by"), `${src.layer}: ${layerText(src.layer)}`],
    [t("why.param", "Parameter"), src.param],
    [t("why.value", "Value"), src.value],
    [t("why.entry", "Entry"), src.entry],
    [t("why.key", "Applies to"), src.key],
    [t("why.cited", "Cited"), src.cited === null ? "" : src.cited ? t("why.yes", "yes") : t("why.no", "no")],
    [t("why.citations", "Citations"), cites],
    [t("why.level", "Fab level"), [src.level, src.profile].filter(Boolean).join(", ")],
    [t("why.source", "Source"), src.source],
  ]);
  list.id = `why-src-${src.param}`;
  box.append(list);
  if (src.entry.includes("/")) box.append(evidence(src.entry));
  return box;
}

// ---- rendering: the report block of the Flow tab -------------------------------------------------------------------

function fold(id, title, ...kids) {
  const d = el("details", { id }, el("summary", { text: title }), ...kids);
  d.open = W.open.has(id);
  d.addEventListener("toggle", () => {
    if (d.open) W.open.add(id);
    else W.open.delete(id);
  });
  return d;
}

const none = (text) => el("p", { class: "muted", text });
const table = (heads, rows) => el("table", { class: "mini why-table" },
  el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { scope: "col", text: h })))),
  el("tbody", {}, ...rows.map((cells) => el("tr", {}, ...cells.map((c) => el("td", { text: String(c ?? "") }))))));

function summaryBlock(s) {
  const c = s.coverage;
  const kids = [dl([
    [t("why.sum.profile", "Priority profile"), s.profile],
    [t("why.sum.weights", "Priority weights"), s.weights.map(([k, w]) => `${k} ${fmt(w)}`).join(", ")],
    [t("why.sum.coverage", "Catalogue coverage"), c ? t("why.sum.coverage-text", "{checked} of {rows} items checked, {manual} manual", { checked: c.checked, rows: c.catalog_rows, manual: c.manual }) : ""],
    [t("why.sum.excluded", "Plane nets left out"), s.excluded.join(", ") || t("why.sum.no-excluded", "none")],
  ])];
  const unknowns = s.unknowns.reduce((n, g) => n + g.items.length, 0);
  kids.push(el("h4", { text: t("why.sum.unknowns", "Unknowns ({n})", { n: unknowns }) }));
  for (const g of s.unknowns) {
    kids.push(fold(`why-unknown-${g.kind}`, `${g.kind} (${g.items.length})`,
      el("ul", {}, ...g.items.map((u) => el("li", { text: [u.refs.join(", "), u.detail].filter(Boolean).join(": ") })))));
  }
  kids.push(el("h4", { text: t("why.sum.fab", "Fab values applied") }));
  if (!s.fab.length) kids.push(none(t("why.sum.no-fab", "No rule read a fab value.")));
  else {
    kids.push(table(
      [t("why.col.name", "Name"), t("why.value", "Value"), t("why.col.level", "Level"), t("why.source", "Source")],
      s.fab.map((f) => [f.name, withUnit(f.value, f.unit), f.level, f.source])));
  }
  return fold("why-summary", t("why.sum.title", "Summary, unknowns and fab values"), ...kids);
}

function manualBlock(s) {
  const n = s.manualCounts;
  return fold("why-manual", t("why.manual.title", "Manual checks: {open} unattested, {stale} stale, {done} attested", { open: n.unattested ?? 0, stale: n.stale ?? 0, done: n.attested ?? 0 }),
    s.manual.length
      ? el("ul", {}, ...s.manual.map((m) => el("li", {},
        el("span", { class: "mono", text: m.item }), ` ${m.title} `,
        el("span", { class: `badge ${m.state === "attested" && m.verdict !== "fail" ? "ok" : "idle"}`, text: m.verdict ? `${m.state}: ${m.verdict}, ${m.by}` : m.state }),
        m.how ? el("div", { class: "muted", text: m.how }) : null)))
      : none(t("why.manual.none", "No manual item.")));
}

function inactiveBlock(rows) {
  return fold("why-inactive", t("why.inactive.title", "Rules that did not run ({n})", { n: rows.length }),
    rows.length
      ? table(
        [t("why.col.rule", "Rule"), t("why.col.status", "Status"), t("why.col.reason", "Reason")],
        rows.map((r) => [r.rule, r.status, r.reason || (r.status === "skipped" ? t("why.inactive.off", "turned off") : "")]))
      : none(t("why.inactive.none", "Every rule ran.")));
}

function defaultsBlock(rows) {
  return fold("why-defaults", t("why.defaults.title", "Heuristic defaults used ({n})", { n: rows.length }),
    rows.length
      ? table(
        [t("why.col.rule", "Rule"), t("why.param", "Parameter"), t("why.value", "Value"), t("why.col.findings", "Findings"), t("why.source", "Source")],
        rows.map((r) => [r.rule, r.param, r.value, r.used_by.length, r.source]))
      : none(t("why.defaults.none", "No rule that ran uses a heuristic default.")));
}

function overridesBlock(s) {
  const n = s.overrideCounts;
  const kids = [];
  if (!s.overrides.length) kids.push(none(t("why.over.none", "No entry sets a limit for particular parts.")));
  else {
    kids.push(table(
      [t("why.entry", "Entry"), t("why.col.rule", "Rule"), t("why.param", "Parameter"), t("why.key", "Applies to"), t("why.value", "Value"), t("why.col.status", "Status")],
      s.overrides.map((o) => [o.entry, o.rule, o.param, o.key, withUnit(o.value, o.unit), o.state])));
  }
  if (s.overrides.some((o) => o.state === "stale")) {
    const b = el("button", { type: "button", text: t("why.over.review", "Open the stale entries in the review") });
    b.addEventListener("click", () => ctx.openReview());
    kids.push(el("p", { class: "muted", text: t("why.over.stale", "A stale entry is not applied: the parts it was written for changed.") }), el("div", { class: "row-actions" }, b));
  }
  return fold("why-overrides", t("why.over.title", "Limits set by entries: {applied} applied, {stale} stale", { applied: n.applied ?? 0, stale: n.stale ?? 0 }), ...kids);
}

/** The "Report" block of the Flow tab, or null before the report was read. */
export function whyFlow() {
  const body = current();
  if (!body) return null;
  const s = summaryRows(body);
  return fold("why-report", t("why.report", "Report"),
    summaryBlock(s),
    manualBlock(s),
    inactiveBlock(inactiveRules(body)),
    defaultsBlock(heuristicDefaults(body, W.violations)),
    overridesBlock(s));
}

// ---- rendering: placer results in the Action log -----------------------------------------------------------------

/** One folded block per placer job that ended while this window was open, or null. */
export function whyJobs() {
  if (!W.jobs.size) return null;
  const box = el("section", { id: "why-jobs" }, el("h3", { text: t("why.job.title", "Placer results") }));
  for (const v of W.jobs.values()) {
    const rows = jobRows(v.result, v.launch);
    box.append(fold(`why-job-${v.job}`, t("why.job.head", "{job}: {status}", { job: v.job, status: v.status }),
      v.error ? el("p", { class: "finding error", text: v.error.message || v.error.code }) : null,
      dl(rows)));
  }
  return box;
}

/** A job ended: keep its result and draw it if the Log tab is open. */
export async function fetchJob(sid, job) {
  const view = await ctx.guarded(ctx.api.job(sid, job));
  if (sid !== ctx.sid() || !view) return;
  noteJob(view);
  ctx.redrawLog();
}
