// The Variants tab: run a set of placement candidates for the board or one cluster, compare two of them side by side
// (parts, ghost tracks and heat tiles from the routing preview) and let a person pick one. Nothing here moves a part:
// a pick is one daemon request (preview, then Apply) that goes through the HARD gate; a refusal shows its reason and
// there is no way around it. The numbers come from the daemon; the numbers-to-picture rules are in pure.js.
//
// Daemon routes: GET variants (table; ?variant=<id> one variant's moves), GET variants/<id>/route, POST variants/run,
// POST variants/route, POST variants/preview, POST variants/pick (window only).
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import { errorText, varBoxes, varFailedJob, varGhostTracks, varHeatTiles, varKeyAction, varKept, varNeedsSim, varNextPage, varOpenLines, varPercent, varReference, varRefusal, varRouteLine, varRows, varSort, varStale, varStep, varViewBox, varCell } from "./pure.js";

const NS = "http://www.w3.org/2000/svg";
const POLL_MS = 1500;
const MAX_PAGES = 30;

const V = {
  deps: null,
  scope: "board",
  doc: null, // last table answer
  sel: -1, // index into the sorted rows
  a: "", // variant ids in the two slots
  b: "",
  sortKey: "rank",
  sortDir: 1,
  moves: {}, // id -> [{id, pose}]
  routes: {}, // id -> route document | null (none yet)
  show: { tracks: true, heat: false, ratsnest: false, diff: true },
  runN: 4,
  busy: false,
  svgFailed: {}, // picture url -> true: that picture request failed, so this picture is drawn in the browser
  preview: null, // {id, label, view, hash}
  note: "", // a status or refusal line
  noteJob: false, // the note is a job's "making" or "routing" line: it goes when no variants job runs
  refusal: null,
  timer: null,
  loading: false,
  inited: false,
};

const svgEl = (tag, attrs = {}) => {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
  return n;
};

const rowsSorted = () => varSort(varRows(V.doc), V.sortKey, V.sortDir);
const rowById = (id) => varRows(V.doc).find((r) => r.id === id) ?? null;
const stateHash = () => V.deps?.info()?.state_hash || "";
const isStale = () => varStale(V.doc, stateHash());
const running = () => V.doc?.status === "running";

/** `deps`: {api(), sid(), info(), toast(text, bad), meta()} (functions, so the live session can change). */
export function initVariants(deps) {
  V.deps = deps;
  if (V.inited) return;
  V.inited = true;
  const root = $("p-var");
  root?.addEventListener("keydown", onKey);
}

/** Forget everything (session change). */
export function clearVariants() {
  stopPoll();
  Object.assign(V, { doc: null, sel: -1, a: "", b: "", moves: {}, routes: {}, svgFailed: {}, preview: null, note: "", noteJob: false, refusal: null, busy: false, loading: false });
}

function stopPoll() {
  if (V.timer !== null) clearInterval(V.timer);
  V.timer = null;
}

function startPoll() {
  if (V.timer !== null) return;
  V.timer = setInterval(() => loadVariants(true), POLL_MS);
}

/** Read the table (and, while a run is going, keep reading it). */
export async function loadVariants(quiet = false) {
  const d = V.deps;
  const sid = d?.sid();
  if (!d || !sid || V.loading) return;
  V.loading = true;
  try {
    const doc = await d.api().variants(sid, { scope: V.scope });
    const before = V.doc?.body?.set;
    const wasRunning = V.doc?.status === "running";
    V.doc = doc;
    if (before !== doc?.body?.set) {
      V.moves = {};
      V.routes = {};
      V.svgFailed = {};
      V.preview = null;
    } else if (wasRunning && doc?.status !== "running") {
      // a job just ended (a full route among them): a route document read while it ran is the one before it
      V.routes = {};
    }
    // the "making candidates" or "routing" line ends with its job (however fast); a failed job says why
    // (body.failed_job)
    if (V.noteJob && doc?.status !== "running") {
      V.note = "";
      V.noteJob = false;
    }
    const rows = rowsSorted();
    if (!rows.some((r) => r.id === V.a)) V.a = rows[0]?.id ?? "";
    if (!rows.some((r) => r.id === V.b)) V.b = rows[1]?.id ?? "";
    if (V.sel < 0 || V.sel >= rows.length) V.sel = rows.length ? 0 : -1;
    if (doc?.status === "running") startPoll();
    else stopPoll();
    await Promise.all([V.a, V.b].filter(Boolean).map((id) => ensureDetail(id)));
  } catch (e) {
    if (!quiet) d.toast?.(errorText(e), true);
    stopPoll();
  } finally {
    V.loading = false;
  }
  renderVariants();
}

/** The moves and the routing preview of one variant, fetched once. */
async function ensureDetail(id) {
  const d = V.deps;
  const sid = d.sid();
  if (!(id in V.moves)) {
    const all = [];
    let cursor = id;
    for (let i = 0; i < MAX_PAGES && cursor; i += 1) {
      const page = await d.api().variants(sid, { scope: V.scope, variant: cursor });
      all.push(...(Array.isArray(page?.rows) ? page.rows : []));
      cursor = varNextPage(page);
    }
    V.moves[id] = all;
  }
  const row = rowById(id);
  const wantsRoute = row && (row.route || Number.isFinite(row.coarse_open));
  if (wantsRoute && !(id in V.routes)) {
    try {
      V.routes[id] = await d.api().variantRoute(sid, id, V.scope);
    } catch {
      V.routes[id] = null; // no routing preview for this one (404)
    }
  }
}

// ---- actions -------------------------------------------------------------------------------------------------

async function run() {
  const d = V.deps;
  const sid = d?.sid();
  if (!sid || V.busy) return;
  V.busy = true;
  V.note = "";
  V.refusal = null;
  renderVariants();
  try {
    await d.api().variantsRun(sid, { scope: V.scope, n: V.runN });
    V.note = t("var.msg.started", "Making {n} candidates. Nothing on the board changes.", { n: V.runN });
    V.noteJob = true;
    V.busy = false;
    await loadVariants(true);
    startPoll();
  } catch (e) {
    V.busy = false;
    V.noteJob = false;
    V.note = e?.code === "assembly_busy" ? t("var.msg.busy", "Another assembly job is running on this scope. Wait for it, then run again.") : errorText(e);
    renderVariants();
  }
}

async function routeFully(id) {
  const d = V.deps;
  const sid = d?.sid();
  const row = rowById(id);
  if (!sid || !row || V.busy) return;
  V.busy = true;
  renderVariants();
  try {
    await d.api().variantsRoute(sid, { scope: V.scope, id });
    delete V.routes[id];
    V.note = t("var.msg.routing", "Routing {label} on a copy. The board is not touched.", { label: row.label });
    V.noteJob = true;
    V.busy = false;
    await loadVariants(true);
    startPoll();
  } catch (e) {
    V.busy = false;
    V.noteJob = false;
    V.note = e?.code === "board_copy_failed" ? t("var.msg.unsaved", "copperlint could not copy the board as it is now in this session. Check that KiCad is still connected and not busy, then route again.") : errorText(e);
    renderVariants();
  }
}

async function preview() {
  const d = V.deps;
  const sid = d?.sid();
  const row = V.sel >= 0 ? rowsSorted()[V.sel] : null;
  if (!sid || !row || V.busy) return;
  if (V.preview?.id === row.id) {
    $("var-apply")?.focus(); // Enter again goes to Apply; it is never applied by a key alone
    return;
  }
  V.busy = true;
  V.refusal = null;
  renderVariants();
  try {
    const r = await d.api().variantsPreview(sid, { scope: V.scope, id: row.id, set: V.doc?.body?.set, expected_state_hash: stateHash() });
    V.preview = { id: row.id, label: row.label, view: r.preview ?? {}, hash: r.start_state_hash ?? stateHash() };
    V.note = "";
  } catch (e) {
    V.preview = null;
    V.refusal = varRefusal(e);
  }
  V.busy = false;
  renderVariants();
  $(V.preview ? "var-apply" : "var-run")?.focus();
}

function discard() {
  V.preview = null;
  V.refusal = null;
  V.note = "";
  renderVariants();
}

async function apply() {
  const d = V.deps;
  const sid = d?.sid();
  const p = V.preview;
  if (!sid || !p || V.busy) return;
  V.busy = true;
  renderVariants();
  try {
    const r = await d.api().variantsPick(sid, { scope: V.scope, id: p.id, set: V.doc?.body?.set, expected_state_hash: p.hash });
    V.preview = null;
    V.refusal = null;
    V.noteJob = false;
    if (r.applied === false && r.pending) V.note = t("var.msg.pending", "{label} is waiting for KiCad. Nothing is final until it answers.", { label: p.label });
    else if (r.applied === false) V.note = t("var.msg.rolled-back", "{label} was rolled back by the check. Nothing changed.", { label: p.label });
    else V.note = t("var.msg.picked", "{label} applied: {n} parts moved, one undo in KiCad.", { label: p.label, n: r.moved ?? "?" });
    d.toast?.(V.note, r.applied === false);
  } catch (e) {
    V.preview = null;
    V.refusal = varRefusal(e);
  }
  V.busy = false;
  await loadVariants(true);
}

function toggle(name) {
  V.show[name] = !V.show[name];
  renderVariants();
}

function sortBy(col) {
  if (V.sortKey === col) V.sortDir = -V.sortDir;
  else {
    V.sortKey = col;
    V.sortDir = 1;
  }
  const rows = rowsSorted();
  V.sel = rows.length ? Math.min(Math.max(V.sel, 0), rows.length - 1) : -1;
  renderVariants();
}

async function select(i) {
  const rows = rowsSorted();
  if (!rows.length) return;
  V.sel = Math.min(rows.length - 1, Math.max(0, i));
  V.a = rows[V.sel].id;
  V.preview = V.preview?.id === V.a ? V.preview : null;
  renderVariants();
  try {
    await ensureDetail(V.a);
  } catch {
    /* the picture stays empty; the table is still right */
  }
  renderVariants();
}

async function toB() {
  const rows = rowsSorted();
  if (V.sel < 0 || !rows[V.sel]) return;
  V.b = rows[V.sel].id;
  renderVariants();
  try {
    await ensureDetail(V.b);
  } catch {
    /* as above */
  }
  renderVariants();
}

function onKey(e) {
  const tag = e.target?.tagName;
  const typing = tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA";
  const a = varKeyAction(e, typing);
  if (!a) return;
  // Enter and Space on a button belong to the button
  if ((a.act === "preview" || a.act === "toB") && tag === "BUTTON") return;
  e.preventDefault();
  e.stopPropagation();
  if (a.act === "step") select(varStep(V.sel, rowsSorted().length, a.by));
  else if (a.act === "jump") select(a.at);
  else if (a.act === "toB") toB();
  else if (a.act === "swap") {
    [V.a, V.b] = [V.b, V.a];
    renderVariants();
  } else if (a.act === "preview") preview();
  else if (a.act === "discard") discard();
  else if (a.act === "route") {
    const row = rowsSorted()[V.sel];
    if (row) routeFully(row.id);
  } else toggle(a.act);
}

// ---- drawing -------------------------------------------------------------------------------------------------

const btn = (id, text, on, { disabled = false, title = "", pressed = null } = {}) => {
  const b = el("button", { type: "button", id, text, disabled, title: title || null, "aria-pressed": pressed === null ? null : String(pressed) });
  b.addEventListener("click", on);
  return b;
};

export function renderVariants() {
  const root = $("p-var");
  if (!root || root.hidden) return;
  const d = V.deps;
  const keepFocus = document.activeElement?.id || "";
  clear(root);
  if (!d?.sid()) {
    root.append(el("p", { class: "muted", text: t("var.needs-session", "Variants need a board session: open a board live from KiCad or offline.") }));
    return;
  }
  root.append(controls());
  if (V.note) root.append(el("p", { id: "var-note", role: "status", text: V.note }));
  if (V.refusal) root.append(refusalView(V.refusal));
  const failed = running() ? null : varFailedJob(V.doc);
  if (failed) root.append(failedJobView(failed));
  const rows = rowsSorted();
  if (running()) root.append(el("p", { id: "var-progress", role: "status", text: t("var.running", "Making candidates...") }));
  if (typeof V.doc?.body?.note === "string" && V.doc.body.note) root.append(el("p", { id: "var-set-note", class: "muted", text: t("var.set-note", "This set: {note}.", { note: V.doc.body.note }) }));
  if (V.doc && isStale()) root.append(el("p", { id: "var-stale", class: "plan-warn", text: t("var.stale", "The board or the plan changed since these were made. Run them again; a pick would be refused.") }));
  if (!rows.length) {
    if (!running()) root.append(el("p", { class: "muted", id: "var-none", text: t("var.none", "There are no candidates for this scope yet. Run a set to compare them here.") }));
  } else {
    root.append(keptView());
    root.append(table(rows));
    root.append(pictures());
    root.append(pickBar(rows));
  }
  root.append(el("p", { class: "muted var-keys", text: t("var.keys", "Keys: Up/Down or J/K select, 1-9 jump, Space sets B, X swaps, T tracks, C heat, N open links, D differences, R route fully, Enter preview, Esc discard.") }));
  if (keepFocus) $(keepFocus)?.focus();
}

function controls() {
  const bar = el("div", { class: "row-actions var-controls" });
  const scope = el("input", { id: "var-scope", type: "text", value: V.scope, spellcheck: "false", "aria-label": t("var.scope-aria", "Scope: board, or a cluster id") });
  scope.addEventListener("change", () => {
    V.scope = scope.value.trim() || "board";
    V.moves = {};
    V.routes = {};
    V.doc = null;
    V.preview = null;
    loadVariants();
  });
  const n = el("input", { id: "var-n", type: "number", min: 2, max: 8, value: V.runN, "aria-label": t("var.n-aria", "How many candidates (2 to 8)") });
  n.addEventListener("change", () => {
    V.runN = Math.min(8, Math.max(2, Math.round(Number(n.value)) || 4));
    n.value = String(V.runN);
  });
  bar.append(el("label", { for: "var-scope", text: t("var.scope", "Scope") }), scope, el("label", { for: "var-n", text: t("var.n", "Candidates") }), n);
  bar.append(btn("var-run", t("var.run", "Run candidates"), run, { disabled: V.busy || running() }));
  bar.append(btn("var-refresh", t("var.refresh", "Refresh"), () => loadVariants(), { disabled: V.loading }));
  return bar;
}

function table(rows) {
  const cols = [
    ["rank", t("var.col.rank", "Rank")], ["label", t("var.col.label", "Name")], ["strategy", t("var.col.strategy", "Strategy")],
    ["hard", "HARD"], ["soft", "SOFT"], ["moved", t("var.col.moved", "Moved")], ["coarse_open", t("var.col.coarse-open", "Open (coarse)")],
    ["completion", t("var.col.completion", "Routed")], ["vias", t("var.col.vias", "Vias")], ["open", t("var.col.open", "Open")],
  ];
  const tb = el("table", { id: "var-table", class: "var-table" });
  const head = el("tr");
  for (const [key, label] of cols) {
    const th = el("th", { scope: "col", "aria-sort": V.sortKey === key ? (V.sortDir > 0 ? "ascending" : "descending") : "none" });
    const b = el("button", { type: "button", class: "linklike", text: label });
    b.addEventListener("click", () => sortBy(key));
    th.append(b);
    head.append(th);
  }
  head.append(el("th", { scope: "col", text: "A|B" }));
  tb.append(el("thead", {}, head));
  const body = el("tbody");
  const stale = isStale();
  const ref = varReference(V.doc);
  if (ref) {
    // the default run each candidate is compared against: not a candidate, so it has no rank and cannot be picked
    const tr = el("tr", { class: "var-row var-ref", id: "var-ref" });
    for (const [key] of cols) {
      let text = "";
      if (key === "label") text = `${ref.label} (${t("var.ref", "reference")})`;
      else if (key === "hard" || key === "soft" || key === "moved" || key === "coarse_open") text = ref[key] ?? "";
      tr.append(el("td", { text: String(text) }));
    }
    tr.append(el("td"));
    body.append(tr);
  }
  rows.forEach((r, i) => {
    const tr = el("tr", { class: `var-row${i === V.sel ? " sel" : ""}${stale ? " stale" : ""}${r.status === "failed" ? " failed" : ""}`, "data-var": r.id, "aria-selected": String(i === V.sel), title: r.status === "failed" && typeof r.error === "string" ? r.error : null });
    for (const [key] of cols) {
      let text = varCell(r, key);
      if (key === "completion") text = text === null ? "" : varPercent(text);
      if (key === "rank" && r.status === "failed") text = t("var.failed", "failed");
      tr.append(el("td", { text: text === null ? "" : String(text) }));
    }
    const ab = el("td");
    ab.append(el("span", { class: "var-slot", text: `${r.id === V.a ? "A" : ""}${r.id === V.b ? "B" : ""}` }));
    tr.append(ab);
    tr.addEventListener("click", () => select(i));
    body.append(tr);
  });
  tb.append(body);
  return el("div", { class: "var-table-wrap" }, tb);
}

/** Which groups the runs left in place; every other group of the scope was placed again by each candidate. */
function keptView() {
  const kept = varKept(V.doc);
  const reasons = {
    copper: t("var.kept.copper", "tracks hold a part"),
    hand_group: t("var.kept.hand", "hand group"),
    invalid_plan: t("var.kept.plan", "plan does not allow it"),
    other: t("var.kept.other", "kept"),
  };
  const box = el("div", { id: "var-kept", class: "muted var-kept" });
  if (!kept.length) {
    box.append(el("p", { text: t("var.kept.none", "Varied: every group in this scope was placed again. Fixed: none.") }));
    return box;
  }
  box.append(el("p", { text: t("var.kept.head", "Fixed (not placed again): {n}. Every other group was varied.", { n: kept.length }) }));
  const ul = el("ul", { class: "var-kept-list" });
  for (const k of kept) ul.append(el("li", { text: `${k.cluster}: ${reasons[k.reason]}` }));
  box.append(ul);
  return box;
}

function pictures() {
  const wrap = el("div", { id: "var-pics", class: "var-pics" });
  const tools = el("div", { class: "row-actions var-toggles" });
  for (const [k, text, id] of [["tracks", t("var.show.tracks", "Ghost tracks (T)"), "var-t-tracks"], ["heat", t("var.show.heat", "Heat tiles (C)"), "var-t-heat"], ["ratsnest", t("var.show.ratsnest", "Open links (N)"), "var-t-ratsnest"], ["diff", t("var.show.diff", "Differences (D)"), "var-t-diff"]]) {
    tools.append(btn(id, text, () => toggle(k), { pressed: V.show[k] }));
  }
  tools.append(btn("var-swap", t("var.swap", "Swap A and B (X)"), () => {
    [V.a, V.b] = [V.b, V.a];
    renderVariants();
  }, { disabled: !V.a || !V.b }));
  wrap.append(tools);
  const pair = el("div", { class: "var-pair" });
  pair.append(slot("A", V.a), slot("B", V.b));
  wrap.append(pair);
  return wrap;
}

function slot(letter, id) {
  const box = el("figure", { class: "var-slot-fig", id: `var-fig-${letter}` });
  const row = id ? rowById(id) : null;
  box.append(el("figcaption", { text: row ? `${letter}: ${row.label} (${row.strategy})` : `${letter}: ${t("var.empty-slot", "none chosen")}` }));
  if (!row) return box;
  box.append(picture(row));
  if (row.status === "failed") {
    const why = typeof row.error === "string" && row.error ? row.error : t("var.failed.unknown", "no reason was recorded");
    box.append(el("p", { class: "plan-warn var-failed-why", role: "status", text: t("var.failed.why", "This candidate did not finish: {why}", { why }) }));
  }
  const route = V.routes[id] ?? null;
  if (V.svgFailed[svgUrl(row)] && V.show.ratsnest && !route?.full) box.append(el("p", { class: "muted var-open-note", text: t("var.open.after-route", "Open links show here after a full route.") }));
  const line = varRouteLine(row, route);
  const text = line.kind === "full"
    ? t("var.route.full", "Routed {pct}, {vias} vias, {open} open", { pct: varPercent(line.completion) || "?", vias: line.vias ?? "?", open: line.open ?? "?" })
    : t("var.route.coarse", "Coarse only: {open} open links", { open: line.open ?? "?" });
  box.append(el("p", { class: "muted var-routeline", text: line.stale ? `${text} ${t("var.route.stale", "(out of date)")}` : text }));
  if (line.kind !== "full" && line.note) box.append(el("p", { class: "muted var-route-note", text: t("var.route.none", "No full route yet: {note}", { note: line.note }) }));
  if (line.forced > 0) {
    box.append(el("p", { class: "plan-warn var-forced", role: "status", text: t("var.route.forced", "{n} force-closed: the router closed them although a HARD rule breaks", { n: line.forced }) }));
    const shown = line.forcedItems.slice(0, 5);
    for (const it of shown) {
      const net = it.net ?? t("var.route.forced.nonet", "no routed net");
      const msg = it.magnitude_nm === 0
        ? t("var.route.forced.item0", "{net}: breaks {rule}, closed anyway", { net, rule: it.rule })
        : t("var.route.forced.item", "{net}: {rule} over by {mm} mm, closed anyway", { net, rule: it.rule, mm: (it.magnitude_nm / 1e6).toFixed(3) });
      box.append(el("p", { class: "muted var-forced-item", text: msg }));
    }
    const rest = line.forcedItems.length - shown.length + line.forcedMore;
    if (rest > 0) box.append(el("p", { class: "muted var-forced-item", text: t("var.route.forced.more", "and {n} more", { n: rest }) }));
  }
  const sim = varNeedsSim(route);
  if (sim) {
    box.append(el("p", { class: "plan-warn var-sim", role: "status", text: sim.total > 0 ? t("var.sim.head", "{n} coupled runs pass the lint but need a circuit simulation", { n: sim.total }) : t("var.sim.none", "No coupled runs need a simulation") }));
    const shown = sim.items.slice(0, 5);
    for (const it of shown) {
      const msg = t("var.sim.item", "{rule}: {victim} next to {aggressor}, {coupled} mm coupled (allowed {allow} mm)", { rule: it.rule, victim: it.victim, aggressor: it.aggressor, coupled: it.coupledMm ?? "?", allow: it.allowMm ?? "?" });
      box.append(el("p", { class: "muted var-sim-item", text: msg }));
    }
    const rest = sim.total - shown.length;
    if (rest > 0) box.append(el("p", { class: "muted var-sim-item", text: t("var.sim.more", "and {n} more", { n: rest }) }));
  }
  if (line.kind !== "full") box.append(btn(`var-route-${letter}`, t("var.route.go", "Route fully (R)"), () => routeFully(id), { disabled: V.busy || isStale() || row.status === "failed" }));
  return box;
}

/** The daemon's picture of a variant with the current toggles; the version names the board and the route document. */
function svgUrl(row) {
  const d = V.deps;
  // a picture taken before a full route is not reused after it
  const routeTag = (V.routes[row.id]?.full?.route_hash ?? "").slice(7, 19);
  return d.api().variantSvgUrl(d.sid(), row.id, { scope: V.scope, tracks: V.show.tracks, congestion: V.show.heat, ratsnest: V.show.ratsnest, diff: V.show.diff, v: `${stateHash().slice(0, 12)}${routeTag}` });
}

/** One variant as an inline SVG in board millimetres: parts, differences, heat, ghost tracks, open links. */
function picture(row) {
  const d = V.deps;
  const url = svgUrl(row);
  if (!V.svgFailed[url]) {
    // the daemon draws the picture; if this picture request fails (KiCad busy, a set just replaced), the
    // client-side drawing below takes over for this picture only, and a new board state or route asks again.
    // Open links (N): the links a full route left open, or before one the airwires; Differences (D): the parts
    // moved from the board, whatever slot B holds. The browser drawing marks the same moved parts, but it has
    // no airwires: before a full route it draws no open links and the slot says so.
    const img = el("img", { class: "var-svg", src: url, alt: t("var.pic-aria", "Candidate {label}", { label: row.label }) });
    img.addEventListener("error", () => {
      V.svgFailed[url] = true;
      renderVariants();
    });
    return img;
  }
  const meta = d.meta?.();
  const boxes = varBoxes(meta?.footprints ?? [], V.moves[row.id] ?? []);
  const vb = varViewBox(boxes, d.info()?.board?.outline_bbox_mm);
  const svg = svgEl("svg", { class: "var-svg", viewBox: vb.join(" "), role: "img", "aria-label": t("var.pic-aria", "Candidate {label}", { label: row.label }), preserveAspectRatio: "xMidYMid meet" });
  const route = V.routes[row.id] ?? null;
  const g = svgEl("g");
  if (V.show.heat) for (const h of varHeatTiles(route)) g.append(svgEl("rect", { x: h.x, y: h.y, width: h.w, height: h.w, class: `var-heat h${h.level}` }));
  for (const b of boxes) {
    // Differences (D): the parts moved from the board, as the daemon picture marks them
    const differs = V.show.diff && b.moved;
    g.append(svgEl("rect", { x: b.box[0], y: b.box[1], width: b.box[2] - b.box[0], height: b.box[3] - b.box[1], class: `var-part${b.moved ? " moved" : ""}${b.locked ? " locked" : ""}${differs ? " differs" : ""}` }));
  }
  if (V.show.tracks) for (const s of varGhostTracks(route)) g.append(svgEl("line", { x1: s.x0, y1: s.y0, x2: s.x1, y2: s.y1, class: "var-track", "stroke-width": Math.max(0.05, s.w) }));
  if (V.show.ratsnest) for (const l of varOpenLines(route)) g.append(svgEl("line", { x1: l.x0, y1: l.y0, x2: l.x1, y2: l.y1, class: "var-open" }));
  svg.append(g);
  return svg;
}

function pickBar(rows) {
  const bar = el("div", { id: "var-pickbar", class: "var-pickbar" });
  const row = rows[V.sel];
  if (!row) return bar;
  const p = V.preview;
  if (!p) {
    bar.append(btn("var-preview", t("var.preview", "Preview {label} (Enter)", { label: row.label }), preview, { disabled: V.busy || isStale() || row.status === "failed" }));
    return bar;
  }
  const v = p.view ?? {};
  bar.append(el("p", { id: "var-pv", role: "status", text: t("var.pv.line", "{label}: HARD {before} to {after}{raises}", { label: p.label, before: v.score_before?.hard ?? "?", after: v.score_after_est?.hard ?? "?", raises: v.would_raise_hard ? t("var.pv.raises", ", it would raise HARD; Apply will refuse it") : "" }) }));
  bar.append(btn("var-apply", t("var.apply", "Apply {label}", { label: p.label }), apply, { disabled: V.busy, title: t("var.apply-title", "One undo step in KiCad; the HARD check can still refuse it") }));
  bar.append(btn("var-discard", t("var.discard", "Discard"), discard));
  return bar;
}

/** Why the last variants job of this scope ended without a result (a run or a full route). */
function failedJobView(f) {
  const box = el("div", { id: "var-job-failed", class: "alert bad", role: "alert" });
  const head = f.what === "route"
    ? t("var.job.route-failed", "The full route did not finish: {message}", { message: f.message || f.code })
    : t("var.job.run-failed", "The candidates could not be made: {message}", { message: f.message || f.code });
  box.append(el("span", { text: head }));
  if (f.reason) box.append(el("span", { class: "muted", text: ` ${f.reason}` }));
  if (f.parts.length) box.append(el("span", { class: "muted", text: ` ${f.parts.join(", ")}` }));
  return box;
}

function refusalView(r) {
  const box = el("div", { id: "var-refusal", class: "alert bad", role: "alert" });
  const head = {
    would_raise_hard: t("var.err.raise", "Refused: it would raise HARD from {before} to {after}. Nothing was applied.", { before: r.hardBefore ?? "?", after: r.hardAfter ?? "?" }),
    locked: t("var.err.locked", "Refused: a part is locked, so the whole pick is refused."),
    held: t("var.err.held", "Refused: a part is held, so the whole pick is refused."),
    hand_group: t("var.err.hand", "Refused: a part is in a hand group, so the whole pick is refused."),
    stale_state: t("var.err.stale", "Refused: the board or the plan changed since these candidates were made ({reason}). Run them again.", { reason: r.reason || "state" }),
    person_only: t("var.err.person", "Only a person can pick a candidate, in this window."),
    variant_failed: t("var.err.failed", "This candidate did not finish, so it cannot be picked."),
    unknown_variant: t("var.err.unknown", "This candidate is no longer in the set."),
  }[r.code] ?? t("var.err.other", "Refused: {message}", { message: r.message || r.code });
  box.append(el("span", { text: head }));
  if (r.parts.length) box.append(el("span", { class: "muted", text: ` ${r.parts.join(", ")}` }));
  if (r.found.length) box.append(el("span", { class: "muted", text: ` ${r.found.join("; ")}` }));
  return box;
}
