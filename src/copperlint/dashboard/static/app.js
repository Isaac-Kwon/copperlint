// copperlint report viewer: plain ES module, no dependencies, no network except the optional ?report= fetch.
const PAGE_SIZE = 25;
const $ = (id) => document.getElementById(id);

const state = {
  report: null,
  rows: [],
  filtered: [],
  sortKey: "default",
  sortDir: 1,
  page: 0,
  selected: -1, // index into state.filtered
};

const COLUMNS = [
  { key: "tier", label: "Tier", get: (v) => v.tier },
  { key: "rule", label: "Rule", get: (v) => v.rule },
  { key: "priority", label: "Prio", get: (v) => v.priority || "" },
  { key: "refs", label: "Refs", get: (v) => (v.refs || []).join(", ") },
  { key: "excess", label: "Measured / limit", get: (v) => excess(v), num: true },
  { key: "cost", label: "Cost", get: (v) => (v.tier === "HARD" ? v.magnitude_mm : v.cost) ?? 0, num: true },
];

function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (v !== undefined && v !== null) e.setAttribute(k, String(v));
  }
  for (const k of kids) if (k) e.append(k);
  return e;
}
const fmt = (n, d = 3) => (typeof n === "number" ? String(Number(n.toFixed(d))) : "-");
const excess = (v) => (typeof v.measured === "number" && typeof v.limit === "number" ? v.measured - v.limit : 0);

// ---- loading -------------------------------------------------------------
function showError(msg) {
  const e = $("error");
  e.textContent = msg;
  e.hidden = !msg;
}

export function validate(doc) {
  if (!doc || typeof doc !== "object") throw new Error("Not a JSON object.");
  if (typeof doc.schema !== "string" || !doc.schema.startsWith("copperlint/report@"))
    throw new Error("Not a copperlint report (missing schema copperlint/report@N).");
  const b = doc.body;
  if (!b || !b.summary || !Array.isArray(b.violations) || !Array.isArray(b.manual))
    throw new Error("Report body is incomplete (summary, violations, manual required).");
  return doc;
}

function loadText(text, label) {
  try {
    setReport(validate(JSON.parse(text)), label);
    showError("");
  } catch (err) {
    showError(`Could not open ${label}: ${err.message}`);
  }
}

async function loadFile(file) {
  loadText(await file.text(), file.name);
}

async function loadUrl(rel) {
  // Only same-origin, relative URLs: never fetch another host.
  const u = new URL(rel, location.href);
  if (u.origin !== location.origin) {
    showError("?report= must be a relative URL on this server.");
    return;
  }
  try {
    const r = await fetch(u, { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    loadText(await r.text(), rel);
  } catch (err) {
    showError(`Could not fetch ${rel}: ${err.message}`);
  }
}

// ---- model ---------------------------------------------------------------
function setReport(doc, label) {
  state.report = doc;
  state.rows = doc.body.violations;
  $("source").textContent = label;
  $("empty").hidden = true;
  $("report").hidden = false;
  const sel = $("f-rule");
  sel.replaceChildren(el("option", { value: "", text: "all" }));
  for (const r of [...new Set(state.rows.map((v) => v.rule))].sort()) sel.append(el("option", { value: r, text: r }));
  $("f-tier").value = $("f-prio").value = $("f-ref").value = "";
  state.sortKey = "default";
  state.sortDir = 1;
  state.page = 0;
  renderSummary();
  renderHead();
  applyFilters();
  renderManual();
  renderMeta();
}

function applyFilters() {
  const tier = $("f-tier").value, rule = $("f-rule").value, prio = $("f-prio").value;
  const q = $("f-ref").value.trim().toLowerCase();
  let rows = state.rows.filter(
    (v) =>
      (!tier || v.tier === tier) &&
      (!rule || v.rule === rule) &&
      (!prio || v.priority === prio) &&
      (!q || (v.refs || []).some((r) => r.toLowerCase().includes(q))),
  );
  if (state.sortKey !== "default") {
    const col = COLUMNS.find((c) => c.key === state.sortKey);
    rows = rows
      .map((v, i) => [v, i])
      .sort(([a, i], [b, j]) => {
        const x = col.get(a), y = col.get(b);
        const c = col.num ? x - y : String(x).localeCompare(String(y), "en", { numeric: true });
        return c * state.sortDir || i - j;
      })
      .map(([v]) => v);
  }
  state.filtered = rows;
  state.page = 0;
  state.selected = rows.length ? 0 : -1;
  renderTable();
  renderDetail();
}

// ---- rendering -----------------------------------------------------------
function card(title, ...kids) {
  return el("div", { class: "card" }, el("h2", { text: title }), ...kids);
}

function renderSummary() {
  const s = state.report.body.summary;
  const root = $("summary");
  root.replaceChildren();
  root.append(
    card("Hard", el("div", { class: `big ${s.hard ? "hard" : "ok"}`, text: String(s.hard) }),
      el("div", { class: "muted", text: `magnitude ${fmt(s.hard_magnitude)} mm` })),
    card("Soft cost", el("div", { class: `big ${s.soft_cost ? "soft" : "ok"}`, text: fmt(s.soft_cost, 2) }),
      el("div", { class: "muted", text: "lower is better" })),
  );
  const c = s.coverage;
  const ratio = typeof c.ratio === "number" ? c.ratio : c.catalog_rows ? c.checked / c.catalog_rows : 0;
  root.append(card("Coverage", el("div", { class: "big", text: `${fmt(ratio * 100, 1)}%` }),
    el("div", { class: "muted", text: `${c.checked} checked, ${c.manual} manual of ${c.catalog_rows}` })));
  const m = s.manual;
  root.append(card("Manual checks", el("div", { class: "big", text: String(m.unattested + m.stale + (m.failed || 0)) }),
    el("div", { class: "muted", text: `need attention; ${m.attested} attested, ${m.stale} stale, ${m.unattested} unattested` +
      (m.failed ? `, ${m.failed} failed` : "") })));

  const entries = Object.entries(s.by_rule);
  const val = ([, r]) => (typeof r.cost === "number" ? r.cost : r.magnitude || 0);
  const max = Math.max(...entries.map(val), 1e-9);
  const bars = el("div", { class: "card bars" }, el("h2", { text: "Cost by rule" }));
  for (const e of entries.sort((a, b) => val(b) - val(a) || a[0].localeCompare(b[0]))) {
    const [rule, r] = e;
    const hard = typeof r.cost !== "number";
    const fill = el("div", { class: `bar-fill${hard ? " hard" : ""}` });
    fill.style.width = `${(val(e) / max) * 100}%`;
    bars.append(el("div", { class: "bar-row" }, el("span", { class: "mono", text: rule }),
      el("div", { class: "bar-track" }, fill),
      el("span", { class: "num", text: `${fmt(val(e), 2)}${hard ? " mm" : ""} (${r.count})` })));
  }
  root.append(bars);
  const notes = [];
  if (s.excluded_nets?.length) notes.push(["Excluded nets", s.excluded_nets.join(", ")]);
  for (const u of s.unknowns || []) notes.push([`Unknown ${u.kind}`, `${(u.refs || []).join(", ")}: ${u.detail}`]);
  if (notes.length) {
    const c2 = el("div", { class: "card bars" }, el("h2", { text: "Not classified / excluded" }));
    for (const [k, v] of notes) c2.append(el("div", {}, el("span", { class: "muted", text: `${k}: ` }), el("span", { text: v })));
    root.append(c2);
  }
}

function renderHead() {
  const tr = $("vhead");
  tr.replaceChildren();
  for (const col of COLUMNS) {
    const th = el("th", { scope: "col", tabindex: 0, "data-key": col.key, text: col.label });
    if (state.sortKey === col.key) th.setAttribute("aria-sort", state.sortDir > 0 ? "ascending" : "descending");
    const act = () => {
      if (state.sortKey === col.key && state.sortDir > 0) state.sortDir = -1;
      else if (state.sortKey === col.key) state.sortKey = "default";
      else { state.sortKey = col.key; state.sortDir = 1; }
      renderHead();
      applyFilters();
    };
    th.addEventListener("click", act);
    th.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); act(); } });
    tr.append(th);
  }
}

function renderTable() {
  const pages = Math.max(1, Math.ceil(state.filtered.length / PAGE_SIZE));
  state.page = Math.min(state.page, pages - 1);
  const start = state.page * PAGE_SIZE;
  const body = $("vbody");
  body.replaceChildren();
  state.filtered.slice(start, start + PAGE_SIZE).forEach((v, k) => {
    const i = start + k;
    const tr = el("tr", { class: "row", id: `row-${i}`, role: "row", "aria-selected": i === state.selected });
    tr.append(el("td", {}, el("span", { class: `tier ${v.tier}`, text: v.tier })),
      el("td", { class: "mono", text: v.rule }), el("td", { text: v.priority || "-" }),
      el("td", { text: (v.refs || []).join(", ") }),
      el("td", { class: "num", text: typeof v.measured === "number" ? `${fmt(v.measured)} / ${fmt(v.limit)} ${v.unit || ""}` : "-" }),
      el("td", { class: "num", text: fmt(v.tier === "HARD" ? v.magnitude_mm : v.cost, 2) + (v.tier === "HARD" ? " mm" : "") }));
    tr.addEventListener("click", () => { select(i); body.focus(); });
    body.append(tr);
  });
  if (state.selected >= 0) body.setAttribute("aria-activedescendant", `row-${state.selected}`);
  else body.removeAttribute("aria-activedescendant");
  const total = state.rows.length, tp = state.report.body.page?.total ?? total;
  $("count").textContent = `${state.filtered.length} of ${total} shown` + (tp > total ? ` (report holds ${tp}; load further pages)` : "");
  $("pageinfo").textContent = `page ${state.page + 1} / ${pages}`;
  $("prev").disabled = state.page === 0;
  $("next").disabled = state.page >= pages - 1;
}

function select(i) {
  if (!state.filtered.length) return;
  state.selected = Math.max(0, Math.min(state.filtered.length - 1, i));
  state.page = Math.floor(state.selected / PAGE_SIZE);
  renderTable();
  renderDetail();
  $(`row-${state.selected}`)?.scrollIntoView({ block: "nearest" });
}

function onTableKey(e) {
  const keys = { ArrowDown: 1, ArrowUp: -1, PageDown: PAGE_SIZE, PageUp: -PAGE_SIZE };
  if (e.key in keys) select(state.selected + keys[e.key]);
  else if (e.key === "Home") select(0);
  else if (e.key === "End") select(state.filtered.length - 1);
  else return;
  e.preventDefault();
}

function dl(pairs) {
  const d = el("dl");
  for (const [k, v] of pairs) if (v !== undefined && v !== null && v !== "") d.append(el("dt", { text: k }), el("dd", { text: String(v) }));
  return d;
}

function renderDetail() {
  const root = $("detail");
  const v = state.filtered[state.selected];
  root.replaceChildren();
  if (!v) { root.append(el("p", { class: "muted", text: "Select a violation." })); return; }
  root.append(el("h2", { text: `${v.tier} ${v.rule}` }), el("p", { text: v.hint || "(no hint)" }));
  const measured = typeof v.measured === "number" ? `${fmt(v.measured)} ${v.unit || ""}` : null;
  const limit = typeof v.limit === "number" ? `${fmt(v.limit)} ${v.unit || ""}` : null;
  root.append(dl([
    ["Measured", measured], ["Limit", limit],
    ["Priority", v.priority], ["Cost", typeof v.cost === "number" ? fmt(v.cost, 2) : null],
    ["Magnitude", typeof v.magnitude_mm === "number" ? `${fmt(v.magnitude_mm)} mm` : null],
    ["Refs", (v.refs || []).join(", ")], ["Nets", (v.nets || []).join(", ")], ["Pins", (v.pins || []).join(", ")],
    ["Location", v.at_mm ? `x ${fmt(v.at_mm[0])}, y ${fmt(v.at_mm[1])} mm${v.side ? ` (${v.side})` : ""}` : null],
    ["Intent entry", v.intent_entry], ["Id", v.id],
  ]));
  root.append(el("h2", { text: "Fix actions" }));
  if (!v.fix?.length) root.append(el("p", { class: "muted", text: "No enumerated fix." }));
  for (const f of v.fix || []) root.append(el("pre", { text: `${f.tool}(${JSON.stringify(f.args)})` }));
}

function renderManual() {
  const root = $("manual");
  root.replaceChildren(el("h2", { text: `Manual checks (${state.report.body.manual.length}), never scored` }));
  for (const m of state.report.body.manual) {
    const row = el("div", { class: "item" },
      el("span", { class: `state ${m.state}`, text: m.state }), " ", el("strong", { text: m.title || m.item }),
      " ", el("span", { class: "muted mono", text: m.item }));
    if (m.how_to_check) row.append(el("div", { class: "muted", text: m.how_to_check }));
    if (m.attestation) {
      const a = m.attestation;
      row.append(el("div", { class: "muted", text: `${a.verdict} by ${a.by} at ${a.at}` + (m.state === "stale" ? " (board changed since)" : "") }));
    }
    root.append(row);
  }
}

function renderMeta() {
  const { envelope: e, body: b } = state.report;
  $("meta").textContent = `${e.tool.name} ${e.tool.version}, generated ${e.generated_at}` +
    `${e.iteration != null ? `, iteration ${e.iteration}` : ""}, state ${b.state_hash.slice(0, 19)}...` +
    `, ruleset ${b.ruleset.version} (${b.ruleset.priority_profile || "default"})`;
}

// ---- wiring --------------------------------------------------------------
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("copperlint-theme", t); } catch { /* storage may be disabled */ }
}

function init() {
  let saved = null;
  try { saved = localStorage.getItem("copperlint-theme"); } catch { /* ignore */ }
  if (saved === "light" || saved === "dark") setTheme(saved);
  $("theme-btn").addEventListener("click", () =>
    setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light"));
  $("file-input").addEventListener("change", (e) => { const f = e.target.files[0]; if (f) loadFile(f); e.target.value = ""; });
  const drop = $("drop");
  for (const t of ["dragenter", "dragover"]) drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("dragging"); });
  for (const t of ["dragleave", "drop"]) drop.addEventListener(t, () => drop.classList.remove("dragging"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); const f = e.dataTransfer?.files[0]; if (f) loadFile(f); });
  for (const id of ["f-tier", "f-rule", "f-prio"]) $(id).addEventListener("change", applyFilters);
  $("f-ref").addEventListener("input", applyFilters);
  $("vbody").addEventListener("keydown", onTableKey);
  $("prev").addEventListener("click", () => select((state.page - 1) * PAGE_SIZE));
  $("next").addEventListener("click", () => select((state.page + 1) * PAGE_SIZE));
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/INPUT|SELECT/.test(document.activeElement.tagName)) { e.preventDefault(); $("f-ref").focus(); }
  });
  const rel = new URLSearchParams(location.search).get("report");
  if (rel) loadUrl(rel);
  probeLive();
}

// Live mode: a login cookie from /launch makes /api/v1/bootstrap answer 200. Without it this stays the
// file viewer.
async function probeLive() {
  try {
    const r = await fetch("/api/v1/bootstrap", { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const boot = await r.json();
    if (!boot || typeof boot.csrf !== "string") throw new Error("no login");
    const live = await import("./live.js");
    await live.start(boot);
  } catch {
    $("no-live").hidden = false;
  }
}

if (typeof document !== "undefined") init();
