// Live mode of the copperlint window: one daemon session, one event stream. DOM code only; the rules of
// what is enabled, how events fold into state and how a picture maps to the board live in pure.js.
import { ApiError, createApi, openEvents } from "./api.js";
import { t } from "./i18n.js";
import { $, clear, dl, el } from "./dom.js";
import { factsBlock, initFacts, invalidateFacts, resetFacts } from "./facts.js";
import { initTools, openTool, useCurrentPlacement } from "./tools.js";
import { handEvent, handIndex, initHand, loadHandIndex, onHandIndex, placementSelect, renderHand } from "./hand.js";
import { checkText, fetchTree, initPlan, mountTree, planEvent, renderPlan } from "./plan.js";
import { fetchJob, initWhy, noteJob, resetWhy, setWhyReport, whyDetail, whyFlow, whyJobs } from "./why.js";
import { initIntentView, renderIntent } from "./intentview.js";
import { confirmSend, editingLimits, initPending, renderGovernance, renderPendingCard } from "./pending.js";
import { initSignoff, openSignoff } from "./signoff.js";
import { initCapture, reloadCapture, renderCapture } from "./capture.js";
import { closePartMenu, drawGhosts, initPreview, openAllow, openPartMenu, openWaive, previewFix, previewPlace, previewStep, renderPreviewBar, resetPreview } from "./preview.js";
import { clearMap, initPlaceMap, renderMapBar, renderMapLayer } from "./placemap.js";
import { clearVariants, initVariants, loadVariants, renderVariants } from "./variants.js";
import { drawAsmPic, hoverCandidate } from "./asmpic.js";
import { daemonHostResult, daemonView, settingsRows } from "./toolsview.js";
import {
  COLUMNS, PAGE_SIZE, REPORT_PAGE, MAX_REPORT_PAGES, accountingRow, boxOnPicture, chatArgsText,
  bulkBanner, chatExtras, presetFitsStage, stageModelRows, stageModelTable, chatJobTarget, chatNoticeExtra, chatQuick, chatRoleOptions, chatRunButtons, chatStepView, chatResultText, flowNextText, jobLines, connectionView, controlsState, endpointKind,
  personAnswerError, personAnswers, personAnswersLive, personDefault, loginNotice, loginRows,
  distinctRules, errorText, filterViolations, flowView, freshView, fmt, hitTest, jobLine, logEntryLine, lowMovable, newModel, overlayLayerOptions, pageOf,
  reduce, resultText, scoreView, selectedRowIds, sessionFromSearch, sessionLabel, sortViolations, trendLabel,
  trendSeries,
  fixButtons, waiveTarget,
  ASM_REVIEW_KEY, askPersonOp, asmAutoBody, regionFields, regionFieldsOp, placementAllOps, placementEff, placementMode, placementOps, asmCardView, asmEscalationFocus, asmProgressText, asmRows, asmTree, reviewOf, reviewView, shapesOnPicture, slackOp, slackText, stepCluster,
} from "./pure.js";
import {
  DRAG_SLOP_PX, clampView, conditionOf, findingsByRef, fitSize, fitView, labelPlan, panBy, panToBoxes, partInfo, partKind,
  pointOnPicture, viewHit, visibleParts, zoomAt,
} from "./pure.js";

const S = {
  csrf: null,
  model: newModel(),
  rows: [], // every violation of the active session's report
  reportTotal: 0,
  shown: [], // filtered + sorted
  selected: -1, // index into shown
  sortKey: "default",
  sortDir: 1,
  page: 0,
  meta: null,
  partSel: { ids: [], refs: [] },
  history: [],
  earlier: [], // session-log entries from before this page load
  tab: "detail",
  jobsSeen: {},
  jobIds: new Set(), // running jobs of the active session (from job events and the flow)
  jobViews: {}, // job id -> last view from the daemon (progress)
  jobTimer: null,
  stream: "connecting",
  pending: new Set(),
  probe: null,
  events: null,
  accountingTimer: null,
  health: 0,
  flow: null, // copperlint/flow@0 of the active session
  flowOpen: {}, // stage id -> opened or closed by the person
  name: "",
  login: null, // this window's login id (not a secret)
  launch: "browser", // "console" when the daemon prints window links on its own console
  loginNotices: [], // logins other browsers made since this page loaded: {id, text}
};

let api = createApi({ getCsrf: () => S.csrf });
const sid = () => S.model.active;
const info = () => (S.model.active ? S.model.infos[S.model.active] : undefined);
const FOLLOW_KEY = "copperlint-follow";

// ---- feedback ------------------------------------------------------------------------------------------

function toast(text, bad = false) {
  const box = el("div", { class: `toast${bad ? " bad" : ""}`, role: bad ? "alert" : "status", text });
  $("toasts").append(box);
  setTimeout(() => box.remove(), bad ? 9000 : 5000);
}

function armed(btn, label, run) {
  const original = btn.textContent;
  let timer = null;
  const reset = () => {
    timer = null;
    btn.textContent = original;
  };
  btn.addEventListener("click", () => {
    if (timer === null) {
      btn.textContent = t("common.confirm", "Confirm: {label}", { label });
      timer = setTimeout(reset, 4000);
      return;
    }
    clearTimeout(timer);
    reset();
    run();
  });
}

/** Run one UI command. A 409 transaction_open offers to commit or roll back the agent's work and retries once. */
async function act(kind, fn, { retry = true } = {}) {
  try {
    const res = await fn();
    if (res?.queued) S.model.queued[res.command] = kind;
    toast(resultText(kind, res));
    schedule("state");
    renderAll();
    return res;
  } catch (e) {
    if (e instanceof ApiError && e.code === "transaction_open" && retry) {
      const decision = await askAboutTransaction(e.details?.owner);
      if (decision) return act(kind, fn, { retry: false });
      return null;
    }
    toast(errorText(e), true);
    return null;
  }
}

function askAboutTransaction(owner) {
  const dlg = $("ask-dlg");
  $("ask-text").textContent = t("ask.text", "{owner} has a transaction open on this board. Commit or roll back its work, then your action is retried.", { owner: owner || t("ask.an-agent", "An agent") });
  return new Promise((resolve) => {
    const done = (v) => {
      for (const [id, h] of handlers) $(id).removeEventListener("click", h);
      dlg.close();
      resolve(v);
    };
    const run = (fn) => async () => {
      try {
        toast(resultText("commit", await fn()));
        done(true);
      } catch (e) {
        toast(errorText(e), true);
        done(false);
      }
    };
    const handlers = [
      ["ask-commit", run(() => api.commit(sid()))],
      ["ask-rollback", run(() => api.rollback(sid()))],
      ["ask-cancel", () => done(false)],
    ];
    for (const [id, h] of handlers) $(id).addEventListener("click", h);
    dlg.addEventListener("close", () => resolve(false), { once: true });
    dlg.showModal();
  });
}

// ---- settings (a person's choices, saved by the daemon) ---------------------------------------------------

async function openSettings() {
  const dlg = $("settings-dlg");
  if (!dlg.open) dlg.showModal();
  let doc;
  try {
    doc = await api.settings();
  } catch (e) {
    clear($("settings-body")).append(el("p", { class: "finding warning", text: errorText(e) }));
    return;
  }
  renderSettings(doc);
}

function renderSettings(doc) {
  const body = clear($("settings-body"));
  for (const r of settingsRows(doc)) {
    const id = `set-${r.key.replace(/[^a-z0-9]+/gi, "-")}`;
    let input;
    if (r.kind === "select") {
      input = el("select", { id }, ...r.options.map((o) => el("option", { value: o.value, text: o.label })));
      input.value = r.value;
    } else {
      input = el("input", { id, type: "checkbox" });
      input.checked = !!r.value;
    }
    input.addEventListener("change", async () => {
      const value = r.kind === "select" ? input.value : input.checked;
      input.disabled = true;
      try {
        const saved = await api.settingsSet({ [r.key]: value });
        if (r.key === "window.language") {
          location.reload(); // the language applies once, before the first draw
          return;
        }
        renderSettings(saved);
        toast(t("settings.saved", "Setting saved."));
      } catch (e) {
        toast(errorText(e), true);
        input.disabled = false;
      }
    });
    const label = r.kind === "select"
      ? el("label", { class: "col", for: id }, r.label, input)
      : el("label", { class: "chk", for: id }, input, ` ${r.label}`);
    body.append(el("div", { class: "group" }, label,
      el("p", { class: "muted small", text: `${r.help} ${r.defaultText} (${r.key})` })));
  }
  renderDaemonSection(body, doc);
  $("settings-file").textContent = doc.file ? t("settings.file", "Saved in {file}; it wins over the same key in config.toml.", { file: doc.file }) : "";
}

function renderDaemonSection(body, doc) {
  const v = daemonView(doc);
  if (!v) return;
  const choose = (label, host, stopNow, disabled) => {
    const b = el("button", { type: "button", text: label });
    b.disabled = !!disabled;
    b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        const res = await api.daemonHost(host, stopNow);
        toast(daemonHostResult(res));
        if (!res.stopped) renderSettings(await api.settings());
      } catch (e) {
        toast(errorText(e), true);
        b.disabled = false;
      }
    });
    return b;
  };
  const buttons = v.choices.map((c) => choose(c.label, c.host, false, c.disabled));
  if (v.stopHost) buttons.push(choose(t("settings.stop-now", "Stop now"), v.stopHost, true, false));
  body.append(el("div", { class: "group" }, el("h3", { text: t("settings.daemon", "copperlint daemon") }),
    el("p", { text: `${v.running} ${v.chosen}` }),
    ...(v.problem ? [el("p", { class: "finding warning", text: v.problem })] : []),
    ...v.explain.map((text) => el("p", { class: "muted small", text })),
    el("div", { class: "row-actions" }, ...buttons)));
}

// ---- effects scheduled by events ----------------------------------------------------------------------

let flushTimer = null;
function schedule(...effects) {
  for (const e of effects) S.pending.add(e);
  if (flushTimer === null) flushTimer = setTimeout(flush, 150);
}

async function flush() {
  flushTimer = null;
  const todo = [...S.pending];
  S.pending.clear();
  if (todo.includes("all")) return refreshAll();
  const tasks = [];
  if (todo.includes("state")) tasks.push(loadState());
  if (todo.includes("report")) tasks.push(loadReport());
  if (todo.includes("history")) tasks.push(loadHistory());
  if (todo.includes("flow") || todo.includes("report")) tasks.push(loadFlow());
  if (todo.includes("assembly") || todo.includes("flow")) tasks.push(loadAssembly());
  await Promise.all(tasks);
  if (todo.includes("board")) updatePictures();
  renderAll();
}

async function guarded(promise) {
  try {
    return await promise;
  } catch (e) {
    if (e instanceof ApiError && (e.status === 401 || e.status === 403)) setStream("expired");
    return null;
  }
}

async function loadState() {
  const id = sid();
  if (!id) return;
  const doc = await guarded(api.state(id));
  if (doc && id === sid()) {
    const old = S.model.infos[id];
    if (old && old.state_hash !== doc.state_hash) S.model.prevScore = old.score;
    S.model.infos[id] = doc;
  }
}

async function loadReport() {
  const id = sid();
  if (!id) return;
  const rows = [];
  let offset = 0;
  let total = 0;
  let body = null;
  for (let n = 0; n < MAX_REPORT_PAGES; n++) {
    const p = await guarded(api.reportPage(id, offset, REPORT_PAGE, false));
    if (!p) return;
    body = p.body;
    rows.push(...p.body.violations);
    total = p.body.page?.total ?? rows.length;
    if (p.body.page?.next_offset == null) break;
    offset = p.body.page.next_offset;
  }
  if (id !== sid()) return;
  const keep = S.shown[S.selected]?.id;
  S.rows = rows;
  S.reportTotal = total;
  if (body) setWhyReport(id, body, rows);
  S.reportMeta = body;
  invalidateFacts();
  fillRuleFilter();
  applyFilters(keep);
}

async function loadHistory() {
  const id = sid();
  if (!id) return;
  const doc = await guarded(api.history(id));
  if (doc && id === sid()) S.history = doc.points || [];
}

async function loadLog() {
  const id = sid();
  if (!id) return;
  const doc = await guarded(api.log(id, 0));
  if (doc && id === sid()) S.earlier = doc.events || [];
}

async function refreshAll() {
  const id = sid();
  S.rows = [];
  S.shown = [];
  S.selected = -1;
  S.meta = null;
  S.partSel = { ids: [], refs: [] };
  clearMap();
  clearVariants();
  S.model.log = [];
  S.model.checkpoints = [];
  S.model.selection = { ids: [], refs: [], origin: null };
  S.flow = null;
  S.jobIds.clear();
  S.jobViews = {};
  resetWhy();
  resetFacts();
  resetPreview();
  Object.assign(A, { summary: null, card: null, pages: [], tree: [], proposal: null, noPlan: false, perGroup: false, selected: "", detail: null, chosen: null, into: "", shapes: null, seen: "", editOk: false, sig: "", loadedAt: 0 });
  if (id) await Promise.all([loadState(), loadReport(), loadHistory(), loadLog()]);
  const list = await guarded(api.sessions());
  if (list) for (const s of list.sessions) S.model.infos[s.session] = id === s.session && S.model.infos[id] ? S.model.infos[id] : s;
  for (const k of Object.keys(S.model.infos)) if (list && !list.sessions.some((s) => s.session === k)) delete S.model.infos[k];
  if (!S.model.infos[S.model.active]) S.model.active = Object.keys(S.model.infos).sort().at(-1) ?? null;
  await loadFlow();
  updatePictures();
  renderAll();
  if (S.tab === "chat" || CH.sessionOf !== null) refreshChats();
  if (!S.model.active) openNewDialog();
}

// ---- rendering: header ---------------------------------------------------------------------------------

function renderAll() {
  renderSessions();
  renderHeader();
  renderTable();
  renderDetail();
  renderAlerts();
  renderPendingCard();
  renderPreviewBar();
  renderControls();
  renderLog();
  renderHistory();
  renderHits();
  renderBoardBar();
  renderFlow();
  renderQuick();
  renderAsm();
  renderPlan();
}

function renderSessions() {
  const pick = $("session-pick");
  const ids = Object.keys(S.model.infos).sort((a, b) => Number(a.slice(1)) - Number(b.slice(1)));
  const sig = ids.map((k) => `${k}|${sessionLabel(S.model.infos[k])}`).join("\n") + `\n${sid()}`;
  if (pick.dataset.sig === sig) return;
  pick.dataset.sig = sig;
  clear(pick);
  if (!ids.length) pick.append(el("option", { value: "", text: t("conn.no-session", "No session") }));
  for (const k of ids) pick.append(el("option", { value: k, text: sessionLabel(S.model.infos[k]), selected: k === sid() }));
  pick.value = sid() ?? "";
}

function renderHeader() {
  const i = info();
  const c = connectionView(i, S.stream);
  const badge = $("conn");
  badge.className = `badge ${c.level}`;
  $("conn-text").textContent = c.detail ? `${c.label} - ${c.detail}` : c.label;
  const exact = S.model.exact;
  const sc = scoreView(i?.score, exact, S.model.prevScore);
  const hard = $("s-hard");
  hard.textContent = sc.hard;
  hard.className = sc.hardClass;
  $("s-mag").textContent = sc.magnitude;
  $("s-soft").textContent = sc.soft;
  $("s-exact").hidden = sc.exact;
  const tr = $("s-trend");
  tr.className = `trend ${sc.trend}`;
  tr.textContent = sc.trend === "better" ? `\u2193 ${t("score.better", "better")}` : sc.trend === "worse" ? `\u2191 ${t("score.worse", "worse")}` : `= ${t("score.same", "same")}`;
  tr.setAttribute("aria-label", sc.trend === "better" ? t("score.trend-better", "Trend: better") : sc.trend === "worse" ? t("score.trend-worse", "Trend: worse") : t("score.trend-same", "Trend: unchanged"));
  drawTrend();
  const st = controlsState(i, { selection: selectionCount() });
  for (const [id, key] of [["b-pause", "pause"], ["b-resume", "resume"]]) {
    $(id).disabled = !st[key].enabled;
    $(id).title = st[key].reason;
  }
  document.title = i ? `copperlint: ${i.board?.name ?? ""} HARD ${i.score?.hard ?? "-"}` : "copperlint";
}

function drawTrend() {
  const c = $("trend");
  const ctx = c.getContext("2d");
  const cs = getComputedStyle(document.documentElement);
  ctx.clearRect(0, 0, c.width, c.height);
  const series = trendSeries(S.history);
  c.setAttribute("aria-label", trendLabel(S.history));
  const line = (pts, colour) => {
    if (!pts.length) return;
    ctx.strokeStyle = colour;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    pts.forEach(([x, y], k) => {
      const px = 4 + x * (c.width - 8), py = c.height - 4 - y * (c.height - 8);
      if (k) ctx.lineTo(px, py);
      else ctx.moveTo(px, py);
    });
    ctx.stroke();
    const [x, y] = pts[pts.length - 1];
    ctx.fillStyle = colour;
    ctx.fillRect(4 + x * (c.width - 8) - 2, c.height - 4 - y * (c.height - 8) - 2, 4, 4);
  };
  line(series.soft, cs.getPropertyValue("--soft").trim() || "#e8b04a");
  line(series.hard, cs.getPropertyValue("--hard").trim() || "#ff6b6b");
}

// ---- rendering: violation table --------------------------------------------------------------------------

function filters() {
  return {
    tier: $("l-tier").value, rule: $("l-rule").value, prio: $("l-prio").value, ref: $("l-ref").value,
    onlySelected: $("l-only").checked, selectedRefs: S.model.selection.refs,
  };
}

function fillRuleFilter() {
  const sel = $("l-rule");
  const cur = sel.value;
  const rules = distinctRules(S.rows);
  sel.replaceChildren(el("option", { value: "", text: t("common.all", "all") }), ...rules.map((r) => el("option", { value: r, text: r })));
  sel.value = rules.includes(cur) ? cur : "";
}

function applyFilters(keepId) {
  S.shown = sortViolations(filterViolations(S.rows, filters()), S.sortKey, S.sortDir);
  const at = keepId ? S.shown.findIndex((v) => v.id === keepId) : -1;
  S.selected = at >= 0 ? at : S.shown.length ? 0 : -1;
  S.page = pageOf(Math.max(0, S.selected));
  renderTable();
  renderDetail();
}

function renderHead() {
  const tr = $("lhead");
  clear(tr);
  for (const col of COLUMNS) {
    const th = el("th", { scope: "col", tabindex: 0, text: col.label });
    if (S.sortKey === col.key) th.setAttribute("aria-sort", S.sortDir > 0 ? "ascending" : "descending");
    const act2 = () => {
      if (S.sortKey === col.key && S.sortDir > 0) S.sortDir = -1;
      else if (S.sortKey === col.key) S.sortKey = "default";
      else {
        S.sortKey = col.key;
        S.sortDir = 1;
      }
      renderHead();
      applyFilters(S.shown[S.selected]?.id);
    };
    th.addEventListener("click", act2);
    th.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        act2();
      }
    });
    tr.append(th);
  }
}

function renderTable() {
  const pages = Math.max(1, Math.ceil(S.shown.length / PAGE_SIZE));
  S.page = Math.min(S.page, pages - 1);
  const start = S.page * PAGE_SIZE;
  const body = $("lbody");
  clear(body);
  const inKicad = selectedRowIds(S.shown, S.model.selection.refs);
  S.shown.slice(start, start + PAGE_SIZE).forEach((v, k) => {
    const i = start + k;
    const tr = el("tr", { class: `row${inKicad.has(v.id) ? " kicad" : ""}`, id: `lrow-${i}`, role: "row", "aria-selected": i === S.selected });
    tr.append(
      el("td", {}, el("span", { class: `tier ${v.tier}`, text: v.tier })),
      el("td", { class: "mono", text: v.rule }), el("td", { text: v.priority || "-" }),
      el("td", { text: (v.refs || []).join(", ") }),
      el("td", { class: "num", text: typeof v.measured === "number" ? `${fmt(v.measured)} / ${fmt(v.limit)} ${v.unit || ""}` : "-" }),
      el("td", { class: "num", text: fmt(v.tier === "HARD" ? v.magnitude_mm : v.cost, 2) + (v.tier === "HARD" ? " mm" : "") }),
    );
    tr.addEventListener("click", () => {
      selectRow(i);
      body.focus();
    });
    tr.addEventListener("dblclick", () => sendSelect({ violation_id: v.id }));
    body.append(tr);
  });
  if (S.selected >= 0) body.setAttribute("aria-activedescendant", `lrow-${S.selected}`);
  else body.removeAttribute("aria-activedescendant");
  const note = S.reportTotal > S.rows.length ? ` ${t("list.report-holds", "(report holds {n})", { n: S.reportTotal })}` : "";
  $("l-count").textContent = t("list.count", "{shown} of {total} shown", { shown: S.shown.length, total: S.rows.length }) + note;
  $("l-page").textContent = t("list.page", "page {page} / {pages}", { page: S.page + 1, pages });
  $("l-prev").disabled = S.page === 0;
  $("l-next").disabled = S.page >= pages - 1;
  const empty = $("l-empty");
  empty.hidden = S.shown.length > 0;
  empty.textContent = S.rows.length ? t("list.none-match", "No violation matches the filters.") : info() ? t("list.none", "No violations in this report.") : t("ctl.no-session", "No session open");
}

function selectRow(i, { follow = true } = {}) {
  if (!S.shown.length) return;
  const was = S.shown[S.selected]?.id;
  S.selected = Math.max(0, Math.min(S.shown.length - 1, i));
  S.page = pageOf(S.selected);
  S.partSel = { ids: [], refs: [] };
  renderTable();
  renderDetail();
  renderHits();
  boardFollowSelection();
  $(`lrow-${S.selected}`)?.scrollIntoView({ block: "nearest" });
  const v = S.shown[S.selected];
  if (follow && $("l-auto").checked && v.id !== was && controlsState(info()).select.enabled) sendSelect({ violation_id: v.id }, false);
}

function onTableKey(e) {
  const keys = { ArrowDown: 1, ArrowUp: -1, PageDown: PAGE_SIZE, PageUp: -PAGE_SIZE };
  if (e.key in keys) selectRow(S.selected + keys[e.key]);
  else if (e.key === "Home") selectRow(0);
  else if (e.key === "End") selectRow(S.shown.length - 1);
  else if (e.key === "Enter") currentToKicad();
  else return;
  e.preventDefault();
}

// ---- select in KiCad -------------------------------------------------------------------------------------

function currentToKicad() {
  const v = S.shown[S.selected];
  if (S.partSel.ids.length) return sendSelect({ ids: S.partSel.ids });
  if (v) return sendSelect({ violation_id: v.id });
  return toast(t("list.nothing-to-select", "Nothing to select"));
}

function sendSelect(target, zoom = true) {
  const st = controlsState(info());
  if (!st.select.enabled) return toast(st.select.reason, true);
  return act("select", () => api.select(sid(), { ...target, zoom }));
}

function selectionCount() {
  const k = S.model.selection;
  return S.partSel.ids.length || k.ids.length || k.refs.length;
}

// ---- rendering: detail --------------------------------------------------------------------------------------

function renderDetail() {
  const root = $("p-detail");
  const v = S.shown[S.selected];
  clear(root);
  if (!v) {
    root.append(el("p", { class: "muted", text: t("detail.select", "Select a violation.") }));
    return;
  }
  root.append(el("h2", { text: `${v.tier} ${v.rule}` }), el("p", { text: v.hint || t("detail.no-hint", "(no hint)") }));
  const measured = typeof v.measured === "number" ? `${fmt(v.measured)} ${v.unit || ""}` : null;
  const limit = typeof v.limit === "number" ? `${fmt(v.limit)} ${v.unit || ""}` : null;
  root.append(dl([
    [t("detail.measured", "Measured"), measured], [t("detail.limit", "Limit"), limit], [t("detail.priority", "Priority"), v.priority],
    [t("detail.cost", "Cost"), typeof v.cost === "number" ? fmt(v.cost, 2) : null],
    [t("detail.magnitude", "Magnitude"), typeof v.magnitude_mm === "number" ? `${fmt(v.magnitude_mm)} mm` : null],
    [t("detail.refs", "Refs"), (v.refs || []).join(", ")], [t("detail.nets", "Nets"), (v.nets || []).join(", ")], [t("detail.pins", "Pins"), (v.pins || []).join(", ")],
    [t("detail.location", "Location"), v.at_mm ? `x ${fmt(v.at_mm[0])}, y ${fmt(v.at_mm[1])} mm${v.side ? ` (${v.side})` : ""}` : null],
    [t("detail.intent-entry", "Intent entry"), v.intent_entry], [t("detail.id", "Id"), v.id],
  ]));
  const st = controlsState(info());
  const btn = el("button", { type: "button", text: t("common.select-in-kicad", "Select in KiCad"), title: st.select.reason, disabled: !st.select.enabled });
  btn.addEventListener("click", () => sendSelect({ violation_id: v.id }));
  root.append(el("div", { class: "row-actions" }, btn));
  if (info()?.mode !== "report" || S.meta) {
    const img = el("img", {
      class: "focus-img", alt: t("detail.closeup-alt", "Close-up of {rule} on {where}", { rule: v.rule, where: (v.refs || []).join(", ") || t("detail.the-board", "the board") }),
      src: api.boardSvgUrl(sid(), { side: "both", focus: v.id, width: 640, v: (info()?.state_hash || "").slice(0, 12) }),
    });
    img.addEventListener("error", () => img.replaceWith(el("p", { class: "muted", text: t("detail.no-closeup", "No close-up for this violation.") })));
    root.append(img);
  }
  root.append(whyDetail(v));
  root.append(el("h2", { text: t("detail.fix-actions", "Fix actions") }));
  if (!v.fix?.length) root.append(el("p", { class: "muted", text: t("detail.no-fix", "No enumerated fix.") }));
  const buttons = info()?.mode === "report" ? [] : fixButtons(v);
  for (const f of v.fix || []) {
    root.append(el("pre", { text: `${f.tool}(${JSON.stringify(f.args)})` }));
    const mine = buttons.find((b) => b.tool === f.tool && JSON.stringify(b.args) === JSON.stringify(f.args));
    if (!mine) continue;
    const fix = el("button", { type: "button", class: "fix-btn", text: t("detail.fix-preview", "Preview this fix") });
    fix.addEventListener("click", () => previewFix(v, mine.index).catch((e) => toast(errorText(e), true)));
    root.append(el("div", { class: "row-actions" }, fix));
  }
  if (info()?.mode !== "report") {
    const row = el("div", { class: "row-actions" });
    if (v.tier === "HARD") {
      const allow = el("button", { type: "button", id: "detail-allow", text: t("detail.allow", "Allow by specification...") });
      allow.addEventListener("click", () => openAllow(v));
      row.append(allow);
    } else if (waiveTarget(v).ok) {
      const waive = el("button", { type: "button", id: "detail-waive", text: t("detail.waive", "Waive...") });
      waive.addEventListener("click", () => openWaive(v));
      row.append(waive);
    }
    if (row.childElementCount) root.append(el("h2", { text: t("detail.decide", "Your decision") }), row);
  }
}

// ---- rendering: pictures -----------------------------------------------------------------------------------
// The board picture is a stage moved and scaled by the view (zoom, pan) in pure.js. The layers on it (part tints and
// labels, finding marks, what the selected rule measured, hit boxes, assembly shapes) are drawn in the stage's own
// pixels from the same transform, so they follow every zoom and pan exactly.

const MARKS_KEY = "copperlint-board-marks";
const LEGEND_KEY = "copperlint-board-legend";
const B = {
  view: { z: 1, tx: 0, ty: 0 },
  size: { w: 0, h: 0 }, // the board at zoom 1
  key: "", // session, side and frame of the loaded picture: a new one starts fitted
  marks: true, // mark every part that has a finding
  byRef: new Map(), // ref -> findings on it (of S.shown)
  shownOf: null,
  hover: "",
  mx: null,
  my: null,
  over: false, // the pointer is over a button or the callout, not the board
  drag: null,
  raf: 0,
  hoverRaf: 0,
  cullTimer: 0,
};
const vpOf = () => ({ w: $("pic").clientWidth, h: $("pic").clientHeight });
const picWidth = () => B.size.w * B.view.z;

function svgEl(tag, attrs = {}, text = "") {
  const n = document.createElementNS($("pic-parts").namespaceURI, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
  if (text) n.textContent = text;
  return n;
}

async function updatePictures() {
  const id = sid();
  const img = $("board-img");
  const note = $("pic-note");
  if (!id) {
    // An image without a picture shows as a broken one, so it stays hidden until one has loaded.
    img.hidden = true;
    img.removeAttribute("src");
    S.meta = null;
    B.key = "";
    layoutBoard();
    note.hidden = false;
    note.textContent = t("board.empty", "No board open. Choose a session above or start one from KiCad to see the board here.");
    return;
  }
  const h = (info()?.state_hash || "").slice(0, 12);
  const side = $("b-side").value;
  img.alt = t("board.alt", "Board view with violation markers");
  img.onerror = () => {
    img.hidden = true;
    note.hidden = false;
    note.textContent = t("board.unavailable", "The board picture is not available for this session.");
    layoutBoard();
  };
  img.onload = () => {
    img.hidden = false;
    note.hidden = true;
    layoutBoard();
  };
  img.src = api.boardSvgUrl(id, { side, width: 1400, v: h });
  if (!B.key.startsWith(`${id}|${side}|`)) S.meta = null; // a new session or side: the old boxes would not fit
  const meta = await guarded(api.boardMeta(id, side, "intent"));
  if (meta && id === sid()) {
    S.meta = meta;
    layoutBoard();
  }
}

/** Size the stage for the viewport and the meta; a picture that is new starts fitted, a refreshed one keeps its view. */
function layoutBoard() {
  const meta = S.meta;
  const img = $("board-img");
  const vp = vpOf();
  const ok = !!meta && !img.hidden && vp.w > 0 && vp.h > 0;
  $("pic-stage").hidden = !ok;
  $("pic-tools").hidden = !ok;
  if (!ok) {
    B.size = { w: 0, h: 0 };
    renderHits();
    return;
  }
  const key = `${sid()}|${$("b-side").value}|${meta.frame.view_box.join(",")}`;
  const size = fitSize(meta, vp);
  const keep = key === B.key && B.size.w > 0 && B.view.z > 1;
  B.key = key;
  B.size = size;
  B.view = keep ? clampView(B.view, size, vp) : fitView(size, vp);
  applyView();
}

/** Move and scale the stage, then redraw the layers. */
function applyView() {
  B.raf = 0;
  const stage = $("pic-stage");
  const w = picWidth();
  const h = B.size.h * B.view.z;
  Object.assign(stage.style, { width: `${w}px`, height: `${h}px` });
  $("board-img").style.width = `${w}px`;
  moveStage();
  $("z-pct").textContent = `${Math.round(B.view.z * 100)}%`;
  $("pic").classList.toggle("zoomed", B.view.z > 1);
  hideHover();
  renderHits();
}

function moveStage() {
  $("pic-stage").style.transform = `translate(${B.view.tx}px, ${B.view.ty}px)`;
}

/** One redraw per frame however many wheel events arrive. */
function scheduleView(view) {
  B.view = view;
  if (!B.raf) B.raf = requestAnimationFrame(applyView);
}

function zoomBy(factor, px, py) {
  if (!S.meta || !B.size.w) return;
  const vp = vpOf();
  scheduleView(zoomAt(B.view, factor, px ?? vp.w / 2, py ?? vp.h / 2, B.size, vp));
}

function fitBoard() {
  if (S.meta && B.size.w) scheduleView(fitView(B.size, vpOf()));
}

/** A selected finding whose parts are off screen is brought into view; the zoom is left as it is. */
function boardFollowSelection() {
  const v = S.shown[S.selected];
  if (!v || !S.meta || !B.size.w) return;
  const by = new Map(S.meta.footprints.map((f) => [f.ref, f.bbox_mm]));
  const boxes = (v.refs || []).map((r) => by.get(r)).filter(Boolean);
  const next = panToBoxes(S.meta, B.view, B.size, vpOf(), boxes);
  if (next !== B.view) scheduleView(next);
}

function highlightRefs() {
  const v = S.shown[S.selected];
  return {
    focus: new Set(S.partSel.refs.length ? [] : v?.refs || []),
    parts: new Set(S.partSel.refs),
    kicad: new Set(S.model.selection.refs),
  };
}

function renderHits() {
  const layer = $("pic-hits");
  clear(layer);
  const pic = $("pic");
  pic.classList.toggle("pickable", !!S.meta);
  if (B.shownOf !== S.shown) {
    B.shownOf = S.shown;
    B.byRef = findingsByRef(S.shown);
  }
  renderShapes();
  renderMapLayer(S.meta, picWidth(), B.size.h * B.view.z);
  renderMapBar(S.meta && S.partSel.refs.length === 1 ? S.partSel.refs[0] : "");
  renderIntent(S.meta, picWidth(), B.size.h * B.view.z);
  renderParts();
  renderLint();
  renderCallout();
  if (!S.meta || !B.size.w) return;
  const width = picWidth();
  layer.style.width = `${width}px`;
  layer.style.height = `${B.size.h * B.view.z}px`;
  const h = highlightRefs();
  for (const f of S.meta.footprints) {
    const kind = h.parts.has(f.ref) ? "" : h.kicad.has(f.ref) ? "kicad" : h.focus.has(f.ref) ? "focus" : null;
    if (kind === null) continue;
    const b = boxOnPicture(S.meta, f.bbox_mm, width);
    const d = el("div", { class: `hit ${kind}`, title: f.ref });
    Object.assign(d.style, { left: `${b.left}px`, top: `${b.top}px`, width: `${b.width}px`, height: `${b.height}px` });
    layer.append(d);
  }
  drawGhosts(layer, S.meta, width);
  const env = asmPicEnv(width);
  if (env) drawAsmPic(layer, env);
}

function kindLabel(kind) {
  switch (kind) {
    case "ic": return t("board.kind.ic", "IC");
    case "cap": return t("board.kind.cap", "capacitor");
    case "res": return t("board.kind.res", "resistor");
    case "ind": return t("board.kind.ind", "inductor or ferrite");
    case "diode": return t("board.kind.diode", "diode");
    case "transistor": return t("board.kind.transistor", "transistor");
    case "xtal": return t("board.kind.xtal", "crystal");
    case "conn": return t("board.kind.conn", "connector");
    default: return t("board.kind.other", "part");
  }
}

/** Parts in view: a tint by kind, finding marks by worst tier, and a label where one fits. */
function renderParts() {
  const svg = $("pic-parts");
  clear(svg);
  if (!S.meta || !B.size.w) return;
  const vp = vpOf();
  svg.setAttribute("width", String(picWidth()));
  svg.setAttribute("height", String(B.size.h * B.view.z));
  const kinds = {};
  const marks = {};
  const labels = [];
  const rect = (x, y, w, h) => `M${x.toFixed(1)} ${y.toFixed(1)}h${w.toFixed(1)}v${h.toFixed(1)}h${(-w).toFixed(1)}z`;
  for (const { fp, box } of visibleParts(S.meta, B.view, B.size, vp, Math.max(vp.w, vp.h) / 2)) {
    const k = partKind(fp.ref);
    kinds[k] = (kinds[k] || "") + rect(box.left, box.top, box.width, box.height);
    const e = B.marks ? B.byRef.get(fp.ref) : null;
    if (e) {
      const w = Math.max(box.width, 7);
      const h = Math.max(box.height, 7);
      marks[e.tier] = (marks[e.tier] || "") + rect(box.left + (box.width - w) / 2, box.top + (box.height - h) / 2, w, h);
    }
    const lp = labelPlan(box, fp.ref, fp.value);
    if (lp) labels.push({ lp, cx: box.left + box.width / 2, cy: box.top + box.height / 2 });
  }
  for (const [k, d] of Object.entries(kinds)) svg.append(svgEl("path", { class: `k-${k}`, d }));
  for (const [tier, d] of Object.entries(marks)) svg.append(svgEl("path", { class: `mark ${tier}`, d }));
  for (const { lp, cx, cy } of labels) {
    svg.append(svgEl("text", { x: cx.toFixed(1), y: (lp.value ? cy - lp.fs * 0.55 : cy).toFixed(1), "font-size": lp.fs.toFixed(1) }, lp.ref));
    if (lp.value) svg.append(svgEl("text", { class: "val", x: cx.toFixed(1), y: (cy + lp.fs * 0.7).toFixed(1), "font-size": lp.vfs.toFixed(1) }, lp.value));
  }
}

const num = (x) => (typeof x === "number" ? fmt(x) : "-");

/** "2.4 mm vs limit 1.5 mm", from the finding's numbers. */
function measuredText(c) {
  const unit = c.unit && c.unit !== "none" ? ` ${c.unit}` : "";
  if (c.measured === null) return "";
  if (c.limit === null) return t("board.cond.measured", "measured {measured}{unit}", { measured: num(c.measured), unit });
  return t("board.cond.vs", "{measured}{unit} vs limit {limit}{unit}", { measured: num(c.measured), limit: num(c.limit), unit });
}

/** What the selected finding's rule measured, drawn on the picture from the numbers in the report. */
function renderLint() {
  const svg = $("pic-lint");
  clear(svg);
  const c = conditionOf(S.shown[S.selected], S.meta);
  if (!c || !B.size.w) return;
  const width = picWidth();
  const k = width / S.meta.frame.view_box[2]; // pixels per mm
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(B.size.h * B.view.z));
  const px = (p) => pointOnPicture(S.meta, p, width);
  const text = (x, y, s) => svg.append(svgEl("text", { x: x.toFixed(1), y: y.toFixed(1) }, s));
  const label = measuredText(c);
  if (c.kind === "gap") {
    const [x0, y0] = px(c.from);
    const [x1, y1] = px(c.to);
    svg.append(svgEl("line", { class: `cond dash ${c.tier}`, x1: x0, y1: y0, x2: x1, y2: y1 }));
    svg.append(svgEl("circle", { class: `dot ${c.tier}`, cx: x0, cy: y0, r: 3.5 }), svgEl("circle", { class: `dot ${c.tier}`, cx: x1, cy: y1, r: 3.5 }));
    if (label) text((x0 + x1) / 2, (y0 + y1) / 2 - 12, label);
  } else if (c.kind === "overlap") {
    const [x0, y0] = px([c.box[0], c.box[1]]);
    const [x1, y1] = px([c.box[2], c.box[3]]);
    const l = Math.min(x0, x1);
    const t0 = Math.min(y0, y1);
    const w = Math.max(Math.abs(x1 - x0), 4);
    const h = Math.max(Math.abs(y1 - y0), 4);
    svg.append(svgEl("rect", { class: "fillbox", x: l, y: t0, width: w, height: h }), svgEl("rect", { class: `cond ${c.tier}`, x: l, y: t0, width: w, height: h }));
    if (label) text(l + w / 2, t0 - 10, label);
  } else if (c.kind === "ring") {
    const [x, y] = px(c.at);
    svg.append(svgEl("circle", { class: `cond dash ${c.tier}`, cx: x, cy: y, r: Math.max(c.radius * k, 4) }), svgEl("circle", { class: `dot ${c.tier}`, cx: x, cy: y, r: 3.5 }));
    if (label) text(x, y - Math.max(c.radius * k, 4) - 10, label);
  } else if (c.kind === "point") {
    const [x, y] = px(c.at);
    svg.append(svgEl("circle", { class: `cond ${c.tier}`, cx: x, cy: y, r: 10 }));
    if (label) text(x, y - 22, label);
  }
}

/** The small panel on the picture for the selected finding: its words and numbers, and what is drawn for it. */
function renderCallout() {
  const box = $("pic-callout");
  const v = S.shown[S.selected];
  const c = S.meta && B.size.w ? conditionOf(v, S.meta) : null;
  box.hidden = !c;
  clear(box);
  if (!c) return;
  box.className = c.tier;
  box.append(el("div", { class: "c-head" }, el("span", { class: `tier ${c.tier}`, text: c.tier }), el("span", { class: "mono", text: c.rule }), el("span", { class: "muted", text: c.refs.join(", ") })));
  if (v.hint) box.append(el("p", { text: v.hint }));
  const bits = [measuredText(c)];
  if (c.need !== null) bits.push(t("board.cond.need", "{need} mm more needed", { need: num(c.need) }));
  const line = bits.filter(Boolean).join("; ");
  if (line) box.append(el("p", { text: line }));
  let how;
  switch (c.kind) {
    case "gap": how = t("board.cond.gap", "Dashed line: the gap between the closest edges of the two part boxes."); break;
    case "overlap": how = t("board.cond.overlap", "Shaded: where the part boxes overlap."); break;
    case "ring": how = t("board.cond.ring", "Dashed ring: the limit distance around the finding's location."); break;
    case "point": how = t("board.cond.point", "Circle: where the finding is."); break;
    default: how = t("board.cond.parts", "No shape for this rule: its parts are outlined.");
  }
  box.append(el("p", { class: "muted", text: how }));
}

function hideHover() {
  B.hover = "";
  $("pic-hover").hidden = true;
  $("pic-tip").hidden = true;
}

function tipLines(fp) {
  const i = partInfo(fp, B.byRef.get(fp.ref));
  const out = [];
  const what = [kindLabel(i.kind), i.value, i.pkg].filter(Boolean).join(" | ");
  if (what) out.push(what);
  const side = i.side === "bottom" ? t("board.side.bottom", "bottom side") : i.side === "top" ? t("board.side.top", "top side") : "";
  const lock = i.locked ? t("board.locked", "locked in KiCad") : "";
  const place = [side, lock].filter(Boolean).join(" | ");
  if (place) out.push(place);
  if (i.hard + i.soft + i.other === 0) out.push(t("board.tip.none", "No findings"));
  else {
    const counts = [i.hard ? `HARD ${i.hard}` : "", i.soft ? `SOFT ${i.soft}` : "", i.other ? `MANUAL ${i.other}` : ""].filter(Boolean).join(", ");
    const more = i.moreRules ? t("board.tip.more", "and {n} more", { n: i.moreRules }) : "";
    out.push(`${counts}: ${i.rules.join(", ")}${more ? ` ${more}` : ""}`);
  }
  return { ref: i.ref, lines: out };
}

/** The part under the pointer is outlined and described; one frame at most per pointer move burst. */
function updateHover() {
  B.hoverRaf = 0;
  const tip = $("pic-tip");
  if (!S.meta || !B.size.w || B.mx === null || B.over || B.drag) return hideHover();
  const r = $("pic").getBoundingClientRect();
  const px = B.mx - r.left;
  const py = B.my - r.top;
  const f = viewHit(S.meta, B.view, B.size, px, py)[0];
  if (!f) return hideHover();
  if (B.hover !== f.ref) {
    B.hover = f.ref;
    const b = boxOnPicture(S.meta, f.bbox_mm, picWidth());
    const hv = $("pic-hover");
    hv.hidden = false;
    Object.assign(hv.style, { left: `${b.left}px`, top: `${b.top}px`, width: `${b.width}px`, height: `${b.height}px` });
    const d = tipLines(f);
    clear(tip);
    tip.append(el("b", { text: d.ref }), ...d.lines.map((l) => el("span", { class: "t-line", text: l })));
    tip.hidden = false;
  }
  const vp = vpOf();
  const x = px + 14 + tip.offsetWidth > vp.w ? Math.max(0, px - 14 - tip.offsetWidth) : px + 14;
  const y = py + 14 + tip.offsetHeight > vp.h ? Math.max(0, py - 14 - tip.offsetHeight) : py + 14;
  Object.assign(tip.style, { left: `${x}px`, top: `${y}px` });
}

function onPicMove(e) {
  if (B.drag) return dragMove(e);
  B.mx = e.clientX;
  B.my = e.clientY;
  B.over = !!e.target.closest?.("#pic-tools, #pic-callout");
  if (!B.hoverRaf) B.hoverRaf = requestAnimationFrame(updateHover);
}

function dragMove(e) {
  const d = B.drag;
  const dx = e.clientX - d.x;
  const dy = e.clientY - d.y;
  if (!d.moved && Math.hypot(dx, dy) < DRAG_SLOP_PX) return;
  if (!d.moved) {
    d.moved = true;
    $("pic").classList.add("dragging");
    hideHover();
  }
  B.view = panBy({ ...B.view, tx: d.tx, ty: d.ty }, dx, dy, B.size, vpOf());
  moveStage();
  // Parts a long way off screen are not drawn; fill in the newly exposed ones now and then.
  if (!B.cullTimer) B.cullTimer = setTimeout(() => {
    B.cullTimer = 0;
    renderParts();
  }, 120);
}

function onPicDown(e) {
  if (e.button !== 0 || !S.meta || !B.size.w || e.target.closest?.("#pic-tools, #pic-callout")) return;
  // No default action: the browser would start dragging the picture itself and cancel this pointer.
  e.preventDefault();
  B.drag = { id: e.pointerId, x: e.clientX, y: e.clientY, tx: B.view.tx, ty: B.view.ty, moved: false };
  $("pic").focus({ preventScroll: true });
  try {
    $("pic").setPointerCapture(e.pointerId);
  } catch { /* the pointer is gone already */ }
}

function onPicUp(e) {
  const d = B.drag;
  if (!d || d.id !== e.pointerId) return;
  B.drag = null;
  $("pic").classList.remove("dragging");
  try {
    $("pic").releasePointerCapture(e.pointerId);
  } catch { /* already released */ }
  if (e.type === "pointercancel") return renderParts();
  if (d.moved) {
    clearTimeout(B.cullTimer);
    B.cullTimer = 0;
    renderParts();
  } else onPictureClick(e);
}

/** The part menu: a right click on a part. Nothing moves; each entry is a constraint under the person's name. */
function onPicMenu(e) {
  if (!S.meta || !B.size.w || info()?.mode === "report") return;
  const r = $("pic").getBoundingClientRect();
  const hit = viewHit(S.meta, B.view, B.size, e.clientX - r.left, e.clientY - r.top)[0];
  if (!hit) return closePartMenu();
  e.preventDefault();
  const part = S.meta.footprints.find((f) => f.ref === hit.ref) ?? hit;
  openPartMenu(part, e.clientX, e.clientY, {
    lock: async (p) => {
      await act("lock", () => api.lock(sid(), [p.id]));
    },
    parts: S.meta.footprints,
  });
}

function onPicWheel(e) {
  if (!S.meta || !B.size.w) return;
  e.preventDefault();
  const r = $("pic").getBoundingClientRect();
  const lines = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
  zoomBy(Math.exp(-e.deltaY * lines * 0.0016), e.clientX - r.left, e.clientY - r.top);
}

function onPicKey(e) {
  if (e.ctrlKey || e.altKey || e.metaKey || !S.meta || !B.size.w) return;
  const step = e.shiftKey ? 200 : 60;
  const pan = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[e.key];
  if (pan) scheduleView(panBy(B.view, pan[0], pan[1], B.size, vpOf()));
  else if (e.key === "+" || e.key === "=") zoomBy(1.5);
  else if (e.key === "-" || e.key === "_") zoomBy(1 / 1.5);
  else if (e.key === "0") fitBoard();
  else return;
  e.preventDefault();
  e.stopPropagation();
}

function onPictureClick(e) {
  if (!S.meta || !B.size.w) return;
  const r = $("pic").getBoundingClientRect();
  const hits = viewHit(S.meta, B.view, B.size, e.clientX - r.left, e.clientY - r.top);
  if (!hits.length) {
    S.partSel = { ids: [], refs: [] };
    renderAll();
    return;
  }
  const add = e.ctrlKey || e.shiftKey || e.metaKey;
  const known = new Set(S.partSel.refs);
  const pick = add && known.has(hits[0].ref) ? hits[1] || hits[0] : hits[0];
  S.partSel = add
    ? { ids: [...new Set([...S.partSel.ids, pick.id])], refs: [...new Set([...S.partSel.refs, pick.ref])] }
    : { ids: [pick.id], refs: [pick.ref] };
  // The list follows to the worst finding on the part (the list is sorted worst first, so the first match of the top tier).
  const tier = B.byRef.get(pick.ref)?.tier;
  const onPart = (v) => (v.refs || []).includes(pick.ref);
  const idx = S.shown.findIndex((v) => onPart(v) && v.tier === tier);
  if (idx >= 0 && !add) {
    S.selected = idx;
    S.page = pageOf(idx);
  }
  renderAll();
  if (controlsState(info()).select.enabled) sendSelect({ ids: S.partSel.ids });
}

function renderBoardBar() {
  const st = controlsState(info(), { selection: selectionCount() });
  const sel = $("b-select");
  sel.disabled = !st.select.enabled;
  sel.title = st.select.reason;
  const ov = $("b-overlay");
  const n = info()?.overlays?.count ?? 0;
  const on = n > 0;
  ov.textContent = on ? t("board.overlays.on", "Overlays: on ({n})", { n }) : t("board.overlays.off", "Overlays: off");
  ov.setAttribute("aria-pressed", String(on));
  ov.disabled = !st.overlayToggle.enabled;
  ov.title = st.overlayToggle.reason;
  const warn = $("b-warn");
  warn.hidden = n === 0;
  warn.textContent = n === 0 ? "" : info().overlays.layer
    ? t("board.warn.layer", "{n} copperlint marker(s) are on the board ({layer}) and are saved with it. Clear overlays before you save.", { n, layer: info().overlays.layer })
    : t("board.warn", "{n} copperlint marker(s) are on the board and are saved with it. Clear overlays before you save.", { n });
  const bits = [];
  if (S.model.busy) bits.push(t("board.busy", "busy: {what}", { what: S.model.busy }));
  if (S.model.selection.refs.length) bits.push(t("board.kicadsel", "KiCad selection: {refs}", { refs: S.model.selection.refs.join(", ") }));
  $("b-status").textContent = bits.join(" | ");
}

function initBoardView() {
  const pic = $("pic");
  try {
    B.marks = localStorage.getItem(MARKS_KEY) !== "0";
    $("b-legend").open = localStorage.getItem(LEGEND_KEY) !== "0";
  } catch { /* storage may be disabled */ }
  initIntentView(renderHits);
  $("b-marks").checked = B.marks;
  $("b-marks").addEventListener("change", (e) => {
    B.marks = e.target.checked;
    try {
      localStorage.setItem(MARKS_KEY, B.marks ? "1" : "0");
    } catch { /* storage may be disabled */ }
    renderParts();
  });
  $("b-legend").addEventListener("toggle", (e) => {
    try {
      localStorage.setItem(LEGEND_KEY, e.target.open ? "1" : "0");
    } catch { /* storage may be disabled */ }
  });
  pic.addEventListener("pointerdown", onPicDown);
  pic.addEventListener("dragstart", (e) => e.preventDefault());
  pic.addEventListener("pointermove", onPicMove);
  pic.addEventListener("pointerup", onPicUp);
  pic.addEventListener("pointercancel", onPicUp);
  pic.addEventListener("pointerleave", () => {
    B.mx = null;
    if (!B.drag) hideHover();
  });
  pic.addEventListener("wheel", onPicWheel, { passive: false });
  pic.addEventListener("contextmenu", onPicMenu);
  pic.addEventListener("keydown", onPicKey);
  $("z-in").addEventListener("click", () => zoomBy(1.5));
  $("z-out").addEventListener("click", () => zoomBy(1 / 1.5));
  $("z-fit").addEventListener("click", fitBoard);
  new ResizeObserver(() => layoutBoard()).observe(pic);
}

// ---- rendering: alerts -------------------------------------------------------------------------------------

function renderAlerts() {
  const root = $("alerts");
  const i = info();
  clear(root);
  if (S.stream === "lost") root.append(alertBox("warn", t("alert.stream-lost", "The event stream was lost; reconnecting. Values may be out of date.")));
  if (S.stream === "expired") root.append(alertBox("bad", t("alert.expired", "This window is no longer logged in to the daemon. Start again from KiCad or run copperlint app.")));
  if (S.stream === "gone") root.append(alertBox("bad", t("alert.gone", "The copperlint daemon stopped. Session state is kept on disk; start it again to continue.")));
  if (S.stream === "signed_out") root.append(alertBox("bad", t("alert.signed-out", "This window was signed out in Active logins. Start again from KiCad or run copperlint app.")));
  if (S.launch === "console") root.append(alertBox("info", t("alert.console-links", "Window links are printed on the daemon's console (copperlint serve --launch-url-on-console); copperlint opens no browser itself.")));
  for (const n of S.loginNotices) {
    const out = el("button", { type: "button", text: t("alert.sign-out", "Sign out") });
    const ok = el("button", { type: "button", text: t("alert.its-mine", "It is mine") });
    out.addEventListener("click", () => revokeLogin(n.id));
    ok.addEventListener("click", () => dropNotice(n.id));
    const box = alertBox("warn", n.text, out, ok);
    box.dataset.login = n.id;
    root.append(box);
  }
  if (!i) return;
  if (i.base_file_changed) root.append(alertBox("warn", t("alert.file-changed", "The board file changed on disk since this session read it.")));
  if (i.agents?.escalated) root.append(alertBox("warn", t("alert.escalated", "An agent was stopped after repeated non-improving steps or rollbacks. Resume agents to clear.")));
  if (i.txn && i.txn.state === "open") {
    const c = el("button", { type: "button", text: t("alert.commit", "Commit") });
    const r = el("button", { type: "button", text: t("alert.roll-back", "Roll back") });
    c.addEventListener("click", () => act("commit", () => api.commit(sid())));
    armed(r, t("armed.roll-back", "roll back"), () => act("rollback", () => api.rollback(sid())));
    root.append(alertBox("info", i.txn.steps === 1
      ? t("alert.txn-one", "Transaction {id} open ({owner}, 1 step). Writes by you wait until it ends.", { id: i.txn.id, owner: i.txn.owner })
      : t("alert.txn-many", "Transaction {id} open ({owner}, {steps} steps). Writes by you wait until it ends.", { id: i.txn.id, owner: i.txn.owner, steps: i.txn.steps }), c, r));
  }
  const bulk = bulkBanner(i);
  if (bulk) {
    const refs = el("details", { class: "bulk-refs" }, el("summary", { text: t("alert.which-parts", "Which parts") }),
      el("p", { class: "muted", text: bulk.refs.join(", ") + (bulk.more ? ` ${t("alert.and-more", "and {n} more", { n: bulk.more })}` : "") }));
    const hold = el("button", { type: "button", id: "bulk-hold", text: t("alert.hold-them", "Hold them") });
    const leave = el("button", { type: "button", id: "bulk-leave", text: t("alert.leave-movable", "Leave movable") });
    hold.addEventListener("click", () => act("bulk", () => api.bulkDecide(sid(), "hold")));
    leave.addEventListener("click", () => act("bulk", () => api.bulkDecide(sid(), "leave")));
    const box = alertBox("warn", bulk.text, hold, leave, bulk.refs.length ? refs : "");
    box.id = "bulk-banner";
    root.append(box);
  }
  const low = lowMovable(i);
  if (low) {
    const rel = el("button", { type: "button", id: "low-release", text: low.held === 1 ? t("alert.release-one", "Release all 1 hold") : t("alert.release-many", "Release all {n} holds", { n: low.held }), title: t("ctl.locks-stay", "KiCad locks stay; only copperlint's holds are released."), disabled: low.held === 0 });
    armed(rel, t("armed.release-all", "release all holds"), () => act("releaseAll", () => api.releaseAll(sid())));
    root.append(alertBox("warn", low.text, rel));
  }
  renderJobLines();
  for (const [n, label] of Object.entries(S.model.queued)) {
    const b = el("button", { type: "button", text: t("common.cancel", "Cancel") });
    b.addEventListener("click", () => act("cancel", () => api.cancelCommand(sid(), n)).then(() => delete S.model.queued[n]));
    root.append(alertBox("info", t("alert.queued", "Queued behind a busy KiCad: {label} (command {n}).", { label, n }), b));
  }
  S.model.checkpoints.forEach((cp) => {
    const note = el("input", { type: "text", "aria-label": t("alert.note", "Note (optional)"), placeholder: t("alert.note", "Note (optional)"), maxlength: 500 });
    const ok = el("button", { type: "button", text: t("alert.approve", "Approve") });
    const no = el("button", { type: "button", text: t("alert.reject", "Reject") });
    const decide = (decision) => async () => {
      const done = await act("checkpoint", () => api.checkpoint(sid(), cp.job, decision, note.value.trim() || undefined));
      if (done) {
        S.model.checkpoints.splice(S.model.checkpoints.indexOf(cp), 1);
        renderAlerts();
      }
    };
    ok.addEventListener("click", decide("approve"));
    no.addEventListener("click", decide("reject"));
    root.append(alertBox("info", t("alert.decision", "{actor} needs your decision ({kind}): {message}", { actor: cp.actor || t("ask.an-agent", "An agent"), kind: cp.kind, message: cp.message }), note, ok, no));
  });
}

// ---- running jobs: one line each, with progress and Cancel ---------------------------------------------------------

function renderJobLines() {
  const root = $("job-lines");
  const lines = jobLines(S.jobIds, S.jobViews);
  const keep = new Set(lines.map((v) => `job-${v.id}`));
  for (const old of [...root.children]) if (!keep.has(old.id)) old.remove();
  for (const v of lines) {
    let box = $(`job-${v.id}`);
    if (!box) {
      const bar = el("progress", { max: 1, "aria-label": t("job.progress", "Progress") });
      box = alertBox("info", "", bar);
      box.id = `job-${v.id}`;
      if (v.cancel) {
        const cancel = el("button", { type: "button", text: t("common.cancel", "Cancel"), title: t("job.cancel-title", "Stop this job; nothing is applied") });
        cancel.addEventListener("click", () => act("cancelJob", () => api.cancelJob(sid(), v.id)).then(pollJobs));
        box.append(cancel);
      }
      root.append(box);
    }
    const text = box.querySelector("span.grow");
    if (text.textContent !== v.text) text.textContent = v.text;
    const bar = box.querySelector("progress");
    if (v.fraction !== null) bar.value = v.fraction;
    else bar.removeAttribute("value");
  }
  if (S.jobIds.size && S.jobTimer === null) S.jobTimer = setInterval(pollJobs, 1500);
  if (!S.jobIds.size && S.jobTimer !== null) {
    clearInterval(S.jobTimer);
    S.jobTimer = null;
  }
}

async function pollJobs() {
  const id = sid();
  for (const job of [...S.jobIds]) {
    const v = await guarded(api.job(id, job));
    if (id !== sid()) return;
    if (!v || (v.status !== "running" && v.status !== "queued")) {
      S.jobIds.delete(job);
      delete S.jobViews[job];
      if (v) {
        noteJob(v);
        renderLog();
      }
    } else S.jobViews[job] = v;
  }
  renderJobLines();
}

function alertBox(level, text, ...controls) {
  return el("div", { class: `alert ${level}`, role: level === "bad" ? "alert" : "group" }, el("span", { class: "grow", text }), ...controls);
}

// ---- rendering: controls -----------------------------------------------------------------------------------

const C = {}; // control elements created once

function buildControls() {
  const root = $("p-controls");
  const group = (title, ...rows) => el("div", { class: "group" }, el("h3", { text: title }), ...rows);
  const row = (...kids) => el("div", { class: "row-actions" }, ...kids);
  const btn = (key, text, run, confirmLabel) => {
    const b = el("button", { type: "button", text });
    if (confirmLabel) armed(b, confirmLabel, run);
    else b.addEventListener("click", run);
    C[key] = b;
    return b;
  };
  C.layer = el("input", { id: "c-layer", type: "text", list: "c-layers", "aria-label": t("ctl.overlay-layer", "Overlay layer"), autocomplete: "off", spellcheck: "false" });
  C.layers = el("datalist", { id: "c-layers" });
  C.auto = el("input", { id: "c-auto", type: "checkbox", "aria-label": t("ctl.redraw-aria", "Redraw overlays after my edits") });
  C.auto.addEventListener("change", () => act("overlays", () => api.overlayAuto(sid(), C.auto.checked)));
  C.dest = el("input", { id: "c-dest", type: "text", "aria-label": t("ctl.export-folder", "Export folder (optional)"), placeholder: t("ctl.export-placeholder", "Export folder (optional, empty = default)"), autocomplete: "off", spellcheck: "false" });
  C.why = el("p", { class: "muted", id: "ctl-why" });
  C.holdsNote = el("p", { class: "muted", id: "c-holds-note" });
  C.revertSel = el("select", { "aria-label": t("ctl.checkpoint", "Checkpoint") });
  root.append(
    group(t("ctl.group.agents", "Agents"), row(
      btn("pause", t("ctl.pause", "Pause agents"), () => act("pause", () => api.pause(sid()))),
      btn("resume", t("ctl.resume", "Resume agents"), () => act("resume", () => api.resume(sid()))),
    ), row(
      btn("commit", t("ctl.commit", "Commit agent work"), () => act("commit", () => api.commit(sid()))),
      btn("rollback", t("ctl.rollback", "Roll back agent work"), () => act("rollback", () => api.rollback(sid())), t("armed.roll-back", "roll back")),
    )),
    group(t("ctl.group.board", "Board"), row(
      btn("lint", t("ctl.lint", "Lint now"), () => act("lint", () => api.lint(sid())).then(() => schedule("report", "history", "board"))),
      btn("drc", t("ctl.drc", "Run DRC"), () => act("drc", () => api.drc(sid()))),
    ), row(
      btn("lock", t("ctl.lock", "Lock selected"), () => act("lock", () => api.lock(sid(), selectionIds()))),
      btn("release", t("ctl.release", "Release holds"), () => act("release", () => api.release(sid(), selectionIds())), t("armed.release", "release holds")),
      btn("releaseAll", t("ctl.release-all", "Release all holds"), () => act("releaseAll", () => api.releaseAll(sid())), t("armed.release-all", "release all holds")),
    ), C.holdsNote, row(C.revertSel, btn("revert", t("ctl.revert", "Revert to checkpoint"), () => act("revert", () => api.revert(sid(), Number(C.revertSel.value))), t("armed.revert", "revert")))),
    group(t("ctl.group.overlays", "Overlays"), row(el("label", { class: "lbl" }, `${t("ctl.layer", "Layer")} `, C.layer), C.layers, btn("overlayLayer", t("ctl.set-layer", "Set layer"), () => act("layer", () => api.overlayLayer(sid(), C.layer.value.trim())))),
      row(btn("overlayRefresh", t("ctl.refresh-overlays", "Refresh overlays"), () => act("overlays", () => api.overlayRefresh(sid()))), btn("overlayClear", t("ctl.clear-overlays", "Clear overlays"), () => act("overlays", () => api.overlayClear(sid())))),
      el("label", { class: "lbl", title: t("ctl.redraw-title", "Each redraw is one more undo entry in KiCad: Ctrl+Z then undoes the redraw before your edit. Off by default.") }, C.auto, ` ${t("ctl.redraw", "Redraw overlays after my edits (adds undo entries)")}`)),
    group(t("ctl.group.offline", "Offline copy"), el("div", { class: "col" }, C.dest), row(
      btn("export", t("ctl.export", "Export copy"), async () => {
        const r = await act("export", () => api.exportCopy(sid(), C.dest.value.trim() || undefined));
        if (r?.path) toast(t("ctl.exported", "Exported to {path}", { path: r.path }));
      }),
      btn("reload", t("ctl.reload", "Reload from disk"), () => act("reload", () => api.reload(sid(), false))),
      btn("reloadDiscard", t("ctl.reload-discard", "Reload, discard my moves"), () => act("reload", () => api.reload(sid(), true)), t("armed.discard", "discard session moves")),
    )),
    group(t("ctl.group.session", "Session"), row(btn("close", t("ctl.close", "Close session"), () => closeSession(), t("armed.close", "close session")),
      btn("stop", t("ctl.stop", "Stop copperlint"), () => act("stop", () => api.shutdown()), t("armed.stop", "stop copperlint"))), C.why),
  );
}

function selectionIds() {
  const k = S.model.selection;
  return S.partSel.ids.length ? S.partSel.ids : k.ids;
}

function renderControls() {
  const i = info();
  const st = controlsState(i, { selection: selectionCount() });
  const why = [];
  const label = {
    select: t("common.select-in-kicad", "Select in KiCad"), lock: t("ctl.why.lock", "Lock"), revert: t("ctl.why.revert", "Revert"), overlayToggle: t("ctl.group.overlays", "Overlays"),
    export: t("ctl.why.export", "Export"), reload: t("ctl.why.reload", "Reload"), commit: t("alert.commit", "Commit"), release: t("ctl.release", "Release holds"), drc: t("ctl.why.drc", "DRC"),
  };
  for (const key of Object.keys(C)) {
    const s = st[key];
    if (s && C[key] instanceof HTMLButtonElement) {
      C[key].disabled = !s.enabled;
      C[key].title = s.reason;
    }
  }
  const held = i?.board?.held ?? 0;
  C.releaseAll.textContent = held === 1 ? t("alert.release-one", "Release all 1 hold") : held > 1 ? t("alert.release-many", "Release all {n} holds", { n: held }) : t("ctl.release-all", "Release all holds");
  C.holdsNote.textContent = t("ctl.locks-stay", "KiCad locks stay; only copperlint's holds are released.");
  if (C.reloadDiscard) {
    C.reloadDiscard.disabled = !st.reload.enabled;
    C.reloadDiscard.title = st.reload.reason;
  }
  C.layer.disabled = !st.overlayLayer.enabled;
  C.auto.disabled = !st.overlayLayer.enabled;
  C.auto.checked = !!i?.overlays?.auto;
  C.layer.placeholder = i?.overlays?.suggested ? t("ctl.layer-suggested", "{layer} (suggested, used if left empty)", { layer: i.overlays.suggested }) : "";
  C.dest.disabled = !st.export.enabled;
  C.close.disabled = !i;
  if (document.activeElement !== C.layer) C.layer.value = i?.overlays?.layer ?? "";
  const opts = overlayLayerOptions(i);
  const sig = opts.join(",");
  if (C.layers.dataset.sig !== sig) {
    C.layers.dataset.sig = sig;
    C.layers.replaceChildren(...opts.map((o) => el("option", { value: o })));
  }
  const cps = i?.checkpoints || [];
  const csig = JSON.stringify(cps);
  if (C.revertSel.dataset.sig !== csig) {
    C.revertSel.dataset.sig = csig;
    C.revertSel.replaceChildren(...cps.map((c) => el("option", { value: c.id, text: `#${c.id} ${c.label || ""} (HARD ${c.hard})` })));
    if (cps.length) C.revertSel.value = String(cps[cps.length - 1].id);
  }
  for (const [k, text] of Object.entries(label)) if (!st[k].enabled) why.push(`${text}: ${st[k].reason}`);
  C.why.textContent = why.length ? t("ctl.unavailable", "Unavailable now. {reasons}.", { reasons: why.join(". ") }) : "";
}

async function closeSession() {
  const id = sid();
  const ok = await act("close", () => api.closeSession(id));
  if (ok) {
    delete S.model.infos[id];
    S.model.active = Object.keys(S.model.infos).sort().at(-1) ?? null;
    history.replaceState(null, "", S.model.active ? `?session=${S.model.active}` : location.pathname);
    refreshAll();
  }
}

// ---- rendering: log, history, agents -------------------------------------------------------------------------

function renderLog() {
  const root = $("p-log");
  if (S.tab !== "log") return;
  const stick = root.scrollTop + root.clientHeight >= root.scrollHeight - 30;
  clear(root);
  root.setAttribute("role", "tabpanel");
  renderCapture(root);
  const line = (at, text, cls = "") => el("div", { class: `logline ${cls}` }, el("time", { text: (at || "").slice(11, 19) }), el("span", { text }));
  if (!S.earlier.length && !S.model.log.length) root.append(el("p", { class: "muted", text: t("log.empty", "Nothing logged yet.") }));
  for (const e of S.earlier) root.append(line(e.t, logEntryLine(e), "earlier"));
  if (S.earlier.length && S.model.log.length) root.append(el("p", { class: "muted", text: t("log.since", "Since this window opened:") }));
  for (const e of S.model.log) root.append(line(e.t, e.text));
  const jobs = whyJobs();
  if (jobs) root.append(jobs);
  if (stick) root.scrollTop = root.scrollHeight;
}

function renderHistory() {
  const root = $("p-history");
  if (S.tab !== "history") return;
  clear(root);
  if (!S.history.length) {
    root.append(el("p", { class: "muted", text: t("trend.none", "No history yet") + "." }));
    return;
  }
  const head = el("tr", {}, ...["#", t("history.source", "Source"), "HARD", "mm", t("history.soft", "Soft"), t("history.time", "Time")].map((h) => el("th", { text: h })));
  const body = el("tbody");
  for (const p of S.history.slice().reverse()) {
    body.append(el("tr", {}, el("td", { class: "num", text: String(p.seq) }), el("td", { text: p.source }),
      el("td", { class: "num", text: String(p.hard) }), el("td", { class: "num", text: fmt(p.hard_magnitude_mm, 2) }),
      el("td", { class: "num", text: fmt(p.soft_cost, 2) }), el("td", { class: "mono", text: (p.t || "").slice(11, 19) })));
    if (p.note) body.lastChild.setAttribute("title", p.note);
  }
  root.append(el("table", { class: "mini" }, el("thead", {}, head), body));
}

async function renderAgents() {
  const root = $("p-agents");
  const [doc, settings] = await Promise.all([guarded(api.mcpSessions()), guarded(api.settings())]);
  if (editingLimits()) return;
  clear(root);
  const connect = el("button", { type: "button", text: t("agents.connect", "Connect a coding agent...") });
  connect.addEventListener("click", () => openTool("agent_setup"));
  root.append(el("div", { class: "row-actions" }, connect));
  const i = info();
  root.append(el("p", { text: i?.agents?.paused ? t("agents.paused", "Agents are paused.") : i?.agents?.escalated ? t("agents.escalated", "An agent is escalated; resume to clear.") : t("agents.may-act", "Agents may act.") }));
  renderGovernance(root, settings);
  const list = doc?.mcp_sessions ?? [];
  if (!list.length) {
    root.append(el("p", { class: "muted", text: t("agents.none", "No agent has connected.") }));
    return;
  }
  const head = el("tr", {}, ...[t("agents.col.session", "Session"), t("agents.col.calls", "Calls"), t("agents.col.in", "Chars in"), t("agents.col.out", "Chars out"), t("agents.col.steps", "Steps"), t("agents.col.commits", "Commits/rollbacks"), t("agents.col.wall", "Wall")].map((h) => el("th", { text: h })));
  const body = el("tbody");
  for (const a of list) body.append(el("tr", {}, ...accountingRow(a).map((cell, k) => el("td", { class: k ? "num" : "mono", text: cell }))));
  root.append(el("table", { class: "mini" }, el("thead", {}, head), body));
}

// ---- rendering: flow (schematic to placed board) -------------------------------------------------------------

const NAME_KEY = "copperlint-name";

async function loadFlow() {
  const id = sid();
  const i = info();
  if (!id || !i || i.mode === "report") {
    S.flow = null;
    return;
  }
  const doc = await guarded(api.flow(id));
  if (id === sid()) {
    S.flow = doc;
    for (const j of Object.values(doc?.running || {})) if (j) S.jobIds.add(j);
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast(t("common.copied", "Copied"));
  } catch {
    toast(t("common.clipboard-refused", "The browser refused the clipboard; select the text and copy it"), true);
  }
}

function renderNext() {
  const box = $("flow-next");
  const v = flowView(S.flow);
  const text = flowNextText(S.flow);
  box.hidden = !text || S.tab === "flow";
  $("flow-next-text").textContent = text;
}

function flowStep(s) {
  const kind = { kicad: t("flow.kind.kicad", "In KiCad"), cli: t("flow.kind.cli", "Command line"), agent: t("flow.kind.agent", "Coding agent"), file: t("flow.kind.file", "Project file") }[s.kind] ?? s.kind;
  const box = el("div", { class: "flow-step" }, el("p", {}, el("strong", { text: s.label }), el("span", { class: "muted", text: ` (${kind})` })));
  if (s.text) box.append(el("p", { text: s.text }));
  if (s.kind === "agent") {
    const b = el("button", { type: "button", text: t("agents.connect", "Connect a coding agent...") });
    b.addEventListener("click", () => openTool("agent_setup"));
    box.append(el("div", { class: "row-actions" }, b));
  }
  if (s.copy) {
    const b = el("button", { type: "button", text: t("common.copy", "Copy"), "aria-label": t("flow.copy-aria", "Copy: {label}", { label: s.label }) });
    b.addEventListener("click", () => copyText(s.copy));
    box.append(el("div", { class: "row-actions" }, el("code", { class: "grow", text: s.copy }), b));
  }
  return box;
}

function flowButton(b) {
  const btn = el("button", { type: "button", text: b.label, title: b.reason });
  btn.disabled = !b.enabled;
  btn.addEventListener("click", () => {
    if (b.op === "place") previewPlace(b.args.mode || "improve", b.args.seed ?? 1).catch((e) => toast(errorText(e), true));
    else if (b.op === "drc") act("drc", () => api.drc(sid()));
    else if (b.op === "found_placement" && b.args.mode === "keep") useCurrentPlacement();
    else if (b.op === "signoff") openSignoff();
    else openTool(b.op);
  });
  return btn;
}

/** The "Start fresh" block: the switch that makes the found placement carry no intent. */
function freshBlock() {
  const v = freshView(S.flow);
  const btn = el("button", { type: "button", id: "fresh-switch", text: v.action, "aria-pressed": v.on ? "true" : "false" });
  btn.addEventListener("click", () => (v.on ? useCurrentPlacement() : openTool("found_placement")));
  const clearBtn = el("button", { type: "button", id: "clear-board", text: v.clear });
  clearBtn.addEventListener("click", () => openTool("clear_board"));
  return el("section", { class: `flow-fresh${v.on ? " on" : ""}`, id: "flow-fresh", "aria-labelledby": "fresh-title" },
    el("h3", { id: "fresh-title", text: v.title }),
    el("p", {}, el("strong", { text: v.state })),
    el("p", { class: "muted", text: v.hint }),
    el("div", { class: "row-actions" }, btn),
    el("p", { class: "muted", text: v.clearHint }),
    el("div", { class: "row-actions" }, clearBtn));
}

function renderFlow() {
  renderNext();
  const root = $("p-flow");
  if (S.tab !== "flow") return;
  const keep = root.scrollTop;
  clear(root);
  const i = info();
  if (!i || i.mode === "report") {
    root.append(el("p", { class: "muted", text: t("flow.needs-session", "The flow needs a board session: open a board live from KiCad or offline.") }));
    const saved = whyFlow(); // a saved report has no flow but still has its summary
    if (saved) root.append(saved);
    return;
  }
  const v = flowView(S.flow, { name: S.name, running: S.flow?.running || {} });
  if (!v) {
    root.append(el("p", { class: "muted", text: t("flow.reading", "Reading where the board stands...") }));
    return;
  }
  root.append(el("p", { class: "flow-lead", text: v.next }));
  const name = el("input", { id: "f-name", type: "text", value: S.name, placeholder: t("tools.name.placeholder", "Your name"), autocomplete: "name", spellcheck: "false", "aria-label": t("flow.name-aria", "Your name, recorded with the stages you skip") });
  name.addEventListener("change", () => {
    S.name = name.value.trim();
    try {
      localStorage.setItem(NAME_KEY, S.name);
    } catch { /* storage may be disabled */ }
    renderFlow();
  });
  root.append(el("label", { class: "flow-name lbl" }, `${t("flow.name-label", "Your name (recorded with skips and approvals)")} `, name));
  root.append(freshBlock());
  for (const s of v.stages) {
    const det = el("details", { class: `flow-stage ${s.level}${s.current ? " current" : ""}` },
      el("summary", {}, el("span", { class: `badge ${s.level}`, text: s.label }), el("span", { class: "flow-title", text: `${s.n}. ${s.title}` }),
        el("span", { class: "muted flow-sum", text: s.summary })));
    det.open = S.flowOpen[s.id] ?? s.current;
    det.addEventListener("toggle", () => {
      S.flowOpen[s.id] = det.open;
    });
    if (s.n === 1) det.append(factsBlock());
    if (s.needs) det.append(el("p", { class: "muted", text: s.needs }));
    if (s.skippedText) det.append(el("p", { class: "muted", text: s.skippedText }));
    const row = el("div", { class: "row-actions" }, ...s.buttons.map(flowButton));
    if (s.skip) {
      const sk = el("button", { type: "button", text: t("flow.skip", "Skip this stage"), title: s.skip.reason });
      sk.disabled = !s.skip.enabled;
      armed(sk, t("armed.skip", "skip"), () => act("skip", () => api.flowSkip(sid(), s.id, true, S.name, "")).then((f) => {
        if (f) S.flow = f;
        renderFlow();
      }));
      row.append(sk);
    }
    if (s.unskip) {
      const un = el("button", { type: "button", text: t("flow.unskip", "Take the skip back") });
      un.addEventListener("click", () => act("skip", () => api.flowSkip(sid(), s.id, false)).then((f) => {
        if (f) S.flow = f;
        renderFlow();
      }));
      row.append(un);
    }
    if (row.childElementCount) det.append(row);
    // With a button in the window, editing the file or typing a command is the other way, kept folded.
    const byHand = (st) => st.kind === "cli" || (st.kind === "file" && s.buttons.length > 0);
    for (const st of s.steps) if (!byHand(st)) det.append(flowStep(st));
    const cli = s.steps.filter(byHand);
    if (cli.length) {
      const more = el("details", { class: "flow-cli" }, el("summary", { text: s.buttons.length ? t("flow.other-ways", "Other ways (a terminal or the file)") : t("flow.from-terminal", "From a terminal") }));
      for (const st of cli) more.append(flowStep(st));
      det.append(more);
    }
    root.append(det);
  }
  const report = whyFlow();
  if (report) root.append(report);
  root.scrollTop = keep;
}

// ---- assembly: clusters staged beside the board, then placed step by step ------------------------------------------

const A = {
  summary: null, // copperlint get_assembly kind summary; null before the first read
  card: null,
  pages: [], // plan pages, first page first
  proposal: null, // preview of the proposal while there is no plan
  noPlan: false,
  tree: [],
  collapsed: new Set(),
  selected: "", // cluster id shown in the details block
  detail: null, // kind cluster view of the selected cluster
  chosen: null, // candidate index
  into: "",
  shapes: null, // {plan_hash, shapes} while the picture shows them
  shapesFocus: "",
  seen: "", // last escalation drawn in KiCad
  regionEdit: false, // regions on the picture can be dragged
  ghostKey: "", // the step whose ghosts were asked for (the picture is loaded once per step)
  editOk: false, // the person accepted that a slack change drops the review
  busy: false,
  loadedAt: 0,
  again: false,
  sig: "",
  slackTimer: null, // debounce of slack edits
  slackPending: new Map(), // "cluster|member" -> the edit not sent yet
  slackBusy: false, // the queue of slack edits is being sent
  dragging: false, // a slider is being dragged: the tab is not rebuilt under it
  error: "", // why the summary could not be read (not "no plan")
  parts: { slots: true, regions: true, bodies: true },
};
// Names this window to the daemon, so a hidden window does not hide a visible one.
const WINDOW_ID = Math.random().toString(36).slice(2, 12);
const ASM_BULK = ["slots", "regions", "bodies"];
/** The `parts` key of an overlay request: left out when no part is ticked (the daemon rejects an empty list). */
const partsKey = () => {
  const parts = ASM_BULK.filter((p) => A.parts[p]);
  return parts.length ? { parts } : {};
};

function asmActive() {
  const i = info();
  return !!i && i.mode !== "report";
}

/** Read the plan state. At most one reload per 500 ms; a call during a reload runs once more after it. */
async function loadAssembly(force = false) {
  const id = sid();
  if (!id || !asmActive()) {
    A.summary = A.card = null;
    A.pages = [];
    A.tree = [];
    return;
  }
  if (S.tab !== "asm" && !force) return;
  if (A.busy || Date.now() - A.loadedAt < 500) {
    if (!A.again) {
      A.again = true;
      setTimeout(() => {
        A.again = false;
        loadAssembly(force).then(renderAsm);
      }, 500);
    }
    return;
  }
  A.busy = true;
  try {
    let failure = "";
    const sum = await api.assembly(id, "summary").catch((e) => {
      if (e instanceof ApiError && e.code === "no_plan") return "none";
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) setStream("expired");
      failure = errorText(e);
      return null;
    });
    if (id !== sid()) return;
    A.error = failure;
    if (sum === "none") {
      A.noPlan = true;
      A.summary = A.card = null;
      A.pages = [];
      A.tree = [];
      A.detail = null;
      return;
    }
    if (!sum) return;
    A.noPlan = false;
    A.proposal = null;
    A.summary = sum;
    A.card = await guarded(api.assembly(id, "card"));
    const pages = [];
    let cursor;
    for (let n = 0; n < 20; n++) {
      const p = await guarded(api.assembly(id, "plan", { cursor }));
      if (!p) break;
      pages.push(p);
      cursor = p.page?.next_cursor;
      if (!cursor) break;
    }
    if (id !== sid()) return;
    if (pages.length) {
      A.pages = pages;
      A.tree = asmTree(pages, A.summary);
    }
    loadHandIndex();
    if (A.selected) A.detail = await guarded(api.assembly(id, "cluster", { cluster: A.selected }));
    if (A.shapes) await loadShapes();
  } catch (e) {
    toast(errorText(e), true);
  } finally {
    A.busy = false;
    A.loadedAt = Date.now();
  }
}

async function loadShapes() {
  const id = sid();
  const doc = await guarded(api.assemblyShapes(id, A.shapesFocus));
  if (doc && id === sid()) A.shapes = doc;
  renderHits();
}

function asmAct(kind, fn, after) {
  return act(kind, fn).then(async (res) => {
    if (res?.job && res.result === "running") trackJob(res.job, "assembly");
    A.loadedAt = 0;
    await loadAssembly(true); // also after a failed step (stale_step ...): the card on screen is out of date
    if (res !== null && after) after(res);
    renderAsm();
    return res;
  });
}

/** Show the line of a job right away (as its kind), before the first poll brings its progress. */
function trackJob(job, kind) {
  if (!job) return;
  S.jobIds.add(job);
  S.jobViews[job] ??= { job, kind, status: "running" };
  renderJobLines();
  pollJobs();
}

async function asmPlan(kind, body) {
  try {
    const res = await api.assemblyPlan(sid(), body);
    toast(resultText(kind, res));
    A.loadedAt = 0;
    await loadAssembly(true);
    renderAsm();
    return res;
  } catch (e) {
    if (e instanceof ApiError && e.code === "stale_plan") toast(t("asm.stale-plan", "The plan changed meanwhile; check it and set it again"), true);
    else toast(errorText(e), true);
    A.loadedAt = 0;
    await loadAssembly(true);
    renderAsm();
    return null;
  }
}

function hashTag(h) {
  return typeof h === "string" ? h.replace(/^sha256:/, "").slice(0, 8) : "";
}

function renderAsm() {
  const root = $("p-asm");
  if (S.tab !== "asm") return;
  if (A.slackTimer !== null || A.slackBusy || A.dragging) return; // do not rebuild under a slider that is being moved
  const sig = JSON.stringify([A.summary, A.card, A.pages.map((p) => p.clusters), A.proposal, A.noPlan, A.detail, [...A.collapsed], A.selected, A.chosen, A.into, A.perGroup, [...handIndex().values()].map((r) => [r.id, r.placement ?? null]), A.shapes !== null, A.regionEdit, A.editOk, A.parts, S.name, dismissedHash(), info()?.overlays?.layer ?? null, asmActive(), [...S.jobIds], A.error]);
  if (sig === A.sig) return;
  A.sig = sig;
  const keep = root.scrollTop;
  for (const id of ["asm-head", "asm-progress", "asm-step", "asm-tree", "asm-detail", "asm-overlays"]) clear($(id));
  clear($("asm-who"));
  if (!asmActive()) {
    $("asm-head").append(el("p", { class: "muted", text: t("asm.needs-session", "The assembly plan needs a board session: open a board live from KiCad or offline.") }));
    return;
  }
  if (A.noPlan) {
    renderAsmNoPlan();
    return;
  }
  if (!A.summary) {
    if (A.error) {
      const retry = el("button", { type: "button", id: "asm-retry", text: t("asm.retry", "Try again") });
      retry.addEventListener("click", () => {
        A.loadedAt = 0;
        loadAssembly(true).then(renderAsm);
      });
      $("asm-head").append(el("div", { class: "alert bad", role: "alert", id: "asm-error" }, el("span", { class: "grow", text: t("asm.read-failed", "The assembly plan could not be read: {error}", { error: A.error }) }), retry));
    } else $("asm-head").append(el("p", { class: "muted", text: t("asm.reading", "Reading the assembly plan...") }));
    return;
  }
  renderAsmHead();
  renderAsmProgress();
  renderAsmStep();
  renderAsmTree();
  renderAsmDetail();
  renderAsmOverlays();
  root.scrollTop = keep;
  if (A.shapes) renderHits();
}

function renderAsmNoPlan() {
  const head = $("asm-head");
  head.append(el("p", { text: t("asm.no-plan", "There is no assembly plan for this board yet. A plan groups parts into clusters that are built beside the board and then placed one by one.") }));
  const prev = el("button", { type: "button", id: "asm-preview", text: t("asm.preview", "Preview the proposal") });
  prev.addEventListener("click", async () => {
    const doc = await guarded(api.assembly(sid(), "proposal"));
    if (doc) {
      A.proposal = doc;
      A.sig = "";
      renderAsm();
    }
  });
  const make = el("button", { type: "button", id: "asm-make", text: t("asm.make", "Make a plan from the proposal") });
  make.addEventListener("click", () => asmPlan("asmPlan", { start: "proposal" }));
  head.append(el("div", { class: "row-actions" }, prev, make));
  const pr = A.proposal;
  if (pr) {
    const rows = pr.clusters || [];
    head.append(el("p", { id: "asm-proposal", text: t("asm.proposal", "The proposal has {clusters} cluster(s) and {loose} loose part(s). The first {n}:", { clusters: pr.page?.total ?? rows.length, loose: pr.loose ?? 0, n: rows.length }) }));
    const ul = el("ul", { class: "plain" });
    for (const r of rows.slice(0, 40)) ul.append(el("li", { text: t("asm.proposal-row", "{id}: {kind}{domain}, {n} part(s){seed}", { id: r.id, kind: r.kind, domain: r.domain ? `, ${r.domain}` : "", n: r.own, seed: r.seed_ref ? t("asm.seed", ", seed {ref}", { ref: r.seed_ref }) : "" }) }));
    head.append(ul);
  }
}

const asmReviewState = () => reviewOf(A.summary?.review).state;

function dismissedHash() {
  try {
    return localStorage.getItem(ASM_REVIEW_KEY) || "";
  } catch {
    return "";
  }
}

function renderAsmHead() {
  const head = $("asm-head");
  const h = A.pages[0] || {};
  const sm = A.summary;
  head.append(el("h3", { text: t("asm.plan", "Plan") }));
  head.append(el("p", {}, el("span", { class: "muted", text: `${t("asm.plan", "Plan")} ` }), el("code", { text: h.plan_path || "" }), " ", el("span", { class: "asm-hash", id: "asm-hash", title: sm.plan_hash, text: hashTag(sm.plan_hash) })));
  const ch = h.changed;
  if (ch) head.append(el("p", { class: "muted", id: "asm-changed", text: t("asm.changed", "Changed by {by} at {at}{tool}", { by: ch.by ?? "?", at: ch.at ?? "?", tool: ch.tool ? ` (${ch.tool})` : "" }) }));
  for (const w of h.warnings || []) head.append(el("p", { class: "asm-hint", text: `${w.code}: ${w.detail}` }));
  const rv = reviewView(sm, S.name, dismissedHash());
  head.append(el("p", {}, el("span", { class: `badge ${rv.level}`, id: "asm-review" }, el("span", { class: "dot", "aria-hidden": "true" }), el("span", { text: rv.badge }))));
  if (rv.offer) {
    const name = el("input", { id: "asm-name", type: "text", value: S.name, placeholder: t("tools.name.placeholder", "Your name"), autocomplete: "name", spellcheck: "false", "aria-label": t("asm.name-aria", "Your name, recorded with the review") });
    const mark = el("button", { type: "button", id: "asm-mark", text: t("asm.mark", "Mark reviewed"), disabled: !rv.mark.enabled, title: rv.mark.reason });
    const skip = el("button", { type: "button", id: "asm-skip-review", text: t("asm.skip-review", "Skip the review"), disabled: !rv.skip.enabled, title: rv.skip.reason });
    const later = el("button", { type: "button", id: "asm-later", text: t("asm.not-now", "Not now") });
    name.addEventListener("input", () => {
      S.name = name.value.trim();
      try {
        localStorage.setItem(NAME_KEY, S.name);
      } catch { /* storage may be disabled */ }
      mark.disabled = skip.disabled = !S.name;
      mark.title = skip.title = S.name ? "" : t("asm.review.need-name", "Type your name first");
    });
    const decide = (state) => () => asmAct("asmReview", () => api.assemblyReview(sid(), state, S.name));
    mark.addEventListener("click", decide("reviewed"));
    skip.addEventListener("click", decide("skipped"));
    later.addEventListener("click", () => {
      try {
        localStorage.setItem(ASM_REVIEW_KEY, rv.hash);
      } catch { /* storage may be disabled */ }
      A.sig = "";
      renderAsm();
    });
    head.append(el("div", { class: "alert info", id: "asm-offer" }, el("span", { class: "grow", text: rv.offerText }), name, mark, skip, later));
  }
}

function renderAsmProgress() {
  const box = $("asm-progress");
  box.append(el("h3", { text: t("job.progress", "Progress") }), el("p", { id: "asm-counts", text: asmProgressText(A.summary) }));
  const jobs = jobLines(S.jobIds, S.jobViews).filter((v) => S.jobViews[v.id]?.kind === "assembly");
  for (const v of jobs) box.append(el("p", { class: "muted", text: v.text }));
  if (A.card?.needs_person || A.summary.needs_person || S.model.infos[sid()]?.assembly?.needs_person) {
    const alert = el("div", { class: "alert bad", role: "alert", id: "asm-needs" }, el("span", { class: "grow", text: t("asm.needs-person", "This step takes a person's answer: copperlint failed there too often, or a region has no room for its parts. Decide it below, or take copperlint's pick as your answer.") }));
    const focus = stepCluster(A.card?.step_id);
    if (focus) {
      const layer = info()?.overlays?.layer;
      const show = el("button", { type: "button", id: "asm-needs-kicad", text: t("asm.show-kicad", "Show in KiCad"), disabled: !layer, title: layer ? t("asm.show-title", "Draw this cluster on the overlay layer (one undoable step)") : t("asm.show-need-layer", "Choose an overlay layer in the Controls tab first") });
      show.addEventListener("click", () => act("asmOverlays", () => api.assemblyOverlays(sid(), { show: true, parts: ["regions", "bodies"], focus })));
      alert.append(show);
    }
    box.append(alert);
  }
}

/** What the picture needs to draw the Assembly tab's ghosts, region handles and slack halo; null when none apply. */
function asmPicEnv(width) {
  if (S.tab !== "asm" || !asmActive() || !A.shapes?.shapes?.length || !S.meta || !A.summary) return null;
  const floor = A.card?.phase === "floor" && A.card.candidates?.length ? A.card : null;
  const step = floor ? A.card.cluster?.id ?? stepCluster(A.card.step_id) : "";
  const slackCluster = A.selected || step;
  const node = slackCluster ? asmNode(slackCluster) : null;
  return {
    meta: S.meta, width, shapes: A.shapes.shapes, planHash: A.summary.plan_hash,
    card: floor, step, chosen: A.chosen, regionEdit: A.regionEdit,
    slackCluster, slackMm: node ? node.slackShown : null,
    locked: asmLocked, onLocked: asmLockedToast,
    onChoose: (i) => {
      A.chosen = i;
      A.sig = "";
      renderAsm();
      previewStep({ answer: "choose", step_id: A.card.step_id, index: i, expected_plan_hash: A.card.plan_hash, expected_card: A.card.card_id }).catch((e) => toast(errorText(e), true));
    },
    onRegion: (body) => asmSaveRegion(body),
    onSlack: (cluster, mm) => {
      queueSlack(cluster, mm, null);
    },
  };
}

const asmLocked = () => asmReviewState() === "reviewed" && !A.editOk;
const asmLockedToast = () => toast(t("asm.region.reviewed", "This plan is reviewed: changing a region or slack drops the review. Press Edit anyway in the cluster details first."), true);

async function asmSaveRegion(body) {
  A.editOk = false;
  const res = await asmPlan("asmPlan", body);
  if (res && A.shapes) await loadShapes();
  A.sig = "";
  renderAsm();
}

/** A floor card with candidates draws ghosts: load the board picture's shapes once per step if its body is not there. */
function wantGhosts(v) {
  const id = v.cluster?.id;
  if (A.card?.phase !== "floor" || !id) return;
  const key = `${A.summary?.plan_hash}|${v.stepId}`;
  if (A.ghostKey === key || A.shapes?.shapes?.some((s) => s.kind === "body" && (s.cluster === id || s.id === id))) return;
  A.ghostKey = key;
  A.shapesFocus = id;
  loadShapes().then(() => {
    A.sig = "";
    renderAsm();
  });
}

function renderAsmStep() {
  const box = $("asm-step");
  box.className = "asm-card";
  box.append(el("h3", { text: t("asm.current", "Current step") }));
  const v = asmCardView(A.card, { chosen: A.chosen, into: A.into });
  if (!v) {
    box.append(el("p", { class: "muted", text: t("asm.no-step", "No step to show.") }));
    return;
  }
  if (!v.cluster && !v.phase) {
    box.append(el("p", { id: "asm-card-text", text: v.text }));
    return;
  }
  box.append(el("p", {}, el("b", { text: v.title }), el("span", { class: "muted", text: v.progress ? `  ${t("asm.progress-try", "({progress}, try {n})", { progress: v.progress, n: v.attempt })}` : "" })));
  if (v.needsPerson) box.append(el("div", { class: "alert bad", role: "alert", id: "asm-person", text: v.needsPersonText }));
  if (v.cluster) {
    const c = v.cluster;
    box.append(el("p", { text: t("asm.cluster-line", "{label} ({id}): {kind}{domain}, {parts} part(s){slack}", { label: c.label, id: c.id, kind: c.kind, domain: c.domain ? `, ${c.domain}` : "", parts: c.parts, slack: c.slackText ? t("asm.cluster-slack", ", slack {mm}", { mm: c.slackText }) : "" }) }));
    const mem = c.members.map((m) => `${m.ref}${m.value ? ` ${m.value}` : ""}`).join(", ");
    if (mem) box.append(el("p", { class: "muted", text: `${mem}${c.more ? ` ${t("alert.and-more", "and {n} more", { n: c.more })}` : ""}` }));
    if (c.extNets.length) box.append(el("p", { class: "muted", text: t("asm.ext-nets", "Connects out through: {nets}", { nets: c.extNets.join(", ") }) }));
  }
  if (v.local) box.append(el("p", { id: "asm-local", text: t("asm.local-score", "Local score: HARD {hard}, soft {soft}{rules}", { hard: v.local.hard, soft: fmt(v.local.soft, 2), rules: v.local.byRule.length ? ` (${v.local.byRule.map((r) => `${r.rule} ${r.n}`).join(", ")})` : "" }) }));
  if (v.held.length) box.append(el("p", { class: "asm-hint", text: t("asm.held-stay", "Held members that stay: {refs}", { refs: v.held.join(", ") }) }));
  if (v.copper.length) box.append(el("p", { class: "asm-hint", text: t("asm.copper-stay", "Stay where their tracks hold them (remove the tracks first to move them): {refs}", { refs: v.copper.join(", ") }) }));
  if (v.note) box.append(el("p", { class: "muted", text: v.note }));
  if (v.timeCapped) box.append(el("p", { class: "asm-hint", text: t("asm.time-capped", "The search stopped at its wall-clock safety stop, not at its work budget: this result depends on the machine's speed and load, so it is not reproducible. A retry may improve it.") }));
  if (v.candidates.length) {
    const table = el("table", { id: "asm-cands" }, el("thead", {}, el("tr", {}, ...["", "#", t("asm.cand.at", "At (mm)"), t("asm.cand.rot", "Rot"), "dHARD", "dSoft", t("asm.cand.new-hard", "New HARD"), t("asm.cand.over", "Over slack"), t("asm.cand.near", "Near")].map((h) => el("th", { text: h, scope: "col" })))));
    const tb = el("tbody");
    for (const c of v.candidates) {
      const radio = el("input", { type: "radio", name: "asm-cand", value: c.i, "aria-label": t("asm.candidate", "Candidate {n}", { n: c.i }), checked: c.chosen });
      radio.addEventListener("change", () => {
        A.chosen = c.i;
        A.sig = "";
        renderAsm();
      });
      const tr = el("tr", { class: c.chosen ? "chosen" : "", "data-cand": String(c.i) }, el("td", {}, radio), el("td", { text: `${c.i}${c.isDefault ? " *" : ""}` }), el("td", { text: c.at }), el("td", { text: c.rot }), el("td", { text: c.dHard }), el("td", { text: c.dSoft }), el("td", { text: String(c.newHard) }), el("td", { text: String(c.outOfSlack) }), el("td", { text: c.near }));
      tr.addEventListener("mouseenter", () => hoverCandidate(c.i, true));
      tr.addEventListener("mouseleave", () => hoverCandidate(c.i, false));
      tb.append(tr);
    }
    table.append(tb);
    wantGhosts(v);
    box.append(el("div", { class: "asm-scroll" }, table), el("p", { class: "muted", text: t("asm.pick-note", "* the pick copperlint would make") }));
  }
  const row = el("div", { class: "row-actions" });
  if (v.buttons.some((b) => b.answer === "merge_into")) {
    const sel = el("select", { id: "asm-into", "aria-label": t("asm.merge-aria", "Merge into") }, el("option", { value: "", text: t("asm.btn.merge", "Merge into...") }));
    const self = v.cluster?.id;
    for (const n of asmRows(A.tree)) if (n.id !== self && (n.status === "todo" || n.status === "staged")) sel.append(el("option", { value: n.id, text: `${n.id} ${n.label}`, selected: n.id === A.into }));
    sel.addEventListener("change", () => {
      A.into = sel.value;
      A.sig = "";
      renderAsm();
    });
    row.append(sel);
  }
  for (const b of v.buttons) {
    const btn = el("button", { type: "button", id: `asm-${b.answer}`, class: b.isDefault ? "default" : "", text: b.label, disabled: !b.enabled, title: b.reason || (b.isDefault ? t("asm.what-pick", "What copperlint would pick") : "") });
    btn.addEventListener("click", () => {
      A.chosen = null;
      A.into = "";
      if (b.body.answer === "accept" || b.body.answer === "choose") previewStep(b.body).catch((e) => toast(errorText(e), true));
      else asmAct("asmStep", () => api.assemblyStep(sid(), b.body)).catch(() => {});
    });
    row.append(btn);
  }
  if (v.personPick) {
    const pick = el("button", { type: "button", id: "asm-person-pick", class: "default", text: v.personPick.label, title: t("chat.run.decide-title", "Copperlint's pick for this step, sent as your answer") });
    pick.addEventListener("click", () => {
      A.chosen = null;
      A.into = "";
      if (v.personPick.body.answer === "accept" || v.personPick.body.answer === "choose") previewStep(v.personPick.body).catch((e) => toast(errorText(e), true));
      else asmAct("asmStep", () => api.assemblyStep(sid(), v.personPick.body)).catch(() => {});
    });
    row.append(pick);
  }
  box.append(row);
  if (v.auto) {
    const n = el("input", { id: "asm-auto-n", type: "number", min: v.auto.min, max: v.auto.max, step: 1, value: v.auto.def, "aria-label": t("asm.n-steps", "Number of steps") });
    const go = el("button", { type: "button", id: "asm-auto", text: t("asm.auto", "Let copperlint decide") });
    go.addEventListener("click", () => asmAct("asmStep", () => api.assemblyStep(sid(), asmAutoBody(n.value))));
    box.append(el("div", { class: "row-actions asm-auto" }, go, n, el("span", { class: "muted", text: t("asm.auto-note", "steps (1 to 1000), each committed through the HARD gate") })));
  }
}

function asmNode(id) {
  return asmRows(A.tree).find((n) => n.id === id);
}

/** The plan's groups with their own `placement` (from the hand index), for the placement ops. */
const asmGroups = () => asmRows(A.tree).map((n) => ({ id: n.id, parent: n.parent, placement: handIndex().get(n.id)?.placement ?? null }));

async function asmSetPlacement(ops) {
  if (!ops.length || !A.summary) return null;
  const res = await asmPlan("asmPlan", { ops, expected_plan_hash: A.summary.plan_hash });
  loadHandIndex();
  return res;
}

/** "AI places all" / "I place all" / "Per group": one choice above the tree (the last is only the column). */
function renderAsmWho() {
  const groups = asmGroups();
  const mode = A.perGroup && placementMode(groups) !== "group" ? "group" : placementMode(groups);
  const box = el("fieldset", { id: "asm-who-box", class: "asm-who" }, el("legend", { text: t("asm.who.legend", "Who places the parts") }));
  const choices = [["ai", t("asm.who.ai", "AI places all")], ["person", t("asm.who.person", "I place all")], ["group", t("asm.who.group", "Per group")]];
  for (const [value, text] of choices) {
    const input = el("input", { type: "radio", name: "asm-who", id: `asm-who-${value}`, value, checked: mode === value });
    input.addEventListener("change", () => {
      A.perGroup = value === "group";
      if (value === "group") {
        A.sig = "";
        renderAsm();
        return;
      }
      asmSetPlacement(placementAllOps(groups, value)).then(() => {
        A.sig = "";
        renderAsm();
      });
    });
    box.append(el("label", { class: "chk" }, input, el("span", { text }), " "));
  }
  if (mode === "group") box.append(el("span", { class: "muted", text: t("asm.who.hint", "Set a value in the Placement column of each group.") }));
  $("asm-who").append(box);
}

function renderAsmTree() {
  const root = $("asm-tree");
  clear($("asm-who"));
  if (asmRows(A.tree).length && handIndex().size) renderAsmWho();
  const rows = asmRows(A.tree, A.collapsed);
  if (!rows.length) {
    root.append(el("p", { class: "muted", text: t("asm.no-clusters", "The plan has no clusters.") }));
    return;
  }
  for (const n of rows) {
    const row = el("div", {
      class: `asm-row${A.selected === n.id ? " selected" : ""}`, role: "treeitem", id: `asm-c-${n.id}`, "aria-level": n.depth + 1,
      "aria-selected": String(A.selected === n.id), ...(n.children.length ? { "aria-expanded": String(!A.collapsed.has(n.id)) } : {}),
    });
    row.style.paddingLeft = `${n.depth * 14}px`;
    if (n.children.length) {
      const tog = el("button", { type: "button", text: A.collapsed.has(n.id) ? "+" : "-", "aria-label": A.collapsed.has(n.id) ? t("asm.row.expand", "Expand {id}", { id: n.id }) : t("asm.row.collapse", "Collapse {id}", { id: n.id }) });
      tog.addEventListener("click", () => {
        if (!A.collapsed.delete(n.id)) A.collapsed.add(n.id);
        A.sig = "";
        renderAsm();
      });
      row.append(tog);
    }
    const idb = el("button", { type: "button", class: "asm-id", text: n.id, "aria-label": t("asm.row.details-of", "Details of {id}", { id: n.id }) });
    idb.addEventListener("click", () => openCluster(n.id));
    row.append(el("span", { class: `asm-status ${n.status}`, text: asmStatusText(n.status) }), idb, el("span", { text: n.label }));
    const bits = [n.kind, n.domain, n.region, t("asm.row.parts", "{own}/{total} parts", { own: n.own, total: n.total }), n.localText, n.attempts ? t("asm.row.attempts", "{n} attempt(s)", { n: n.attempts }) : "", t("asm.row.slack", "slack {text}", { text: n.slackText })].filter(Boolean);
    row.append(el("span", { class: "asm-meta", text: bits.join(" | ") }));
    if (handIndex().size) row.append(placementSelect({
      own: asmGroups().find((g) => g.id === n.id)?.placement, eff: placementEff(asmGroups(), n.id), id: `asm-place-${n.id}`,
      label: t("hand.place.of", "Placement of {id}", { id: n.id }),
      onSet: (v) => asmSetPlacement(placementOps(asmGroups(), n.id, v), t("asm.who.set", "Placement of {id} set", { id: n.id })),
    }));
    const out = A.card?.candidates?.some((c) => c.out_of_slack) && stepOfCluster(n.id) ? t("asm.row.loosen", "loosen?") : "";
    if (out) row.append(el("span", { class: "asm-hint", text: out }));
    const mk = (text, run, aria, confirm) => {
      const b = el("button", { type: "button", text, "aria-label": aria });
      if (confirm) armed(b, confirm, run);
      else b.addEventListener("click", run);
      return b;
    };
    row.append(
      mk(t("asm.row.select", "Select"), () => selectCluster(n.id), t("asm.row.select-aria", "Select in KiCad {id}", { id: n.id })),
      mk(t("asm.row.show", "Show"), () => showCluster(n.id), t("asm.row.show-aria", "Show on the board {id}", { id: n.id })),
      mk(t("asm.row.details", "Details"), () => openCluster(n.id), t("asm.row.details-of", "Details of {id}", { id: n.id })),
    );
    if (n.status !== "todo") {
      row.append(mk(t("asm.row.redo", "Redo"), () => {
        if (asmReviewState() === "reviewed" && !A.editOk) {
          toast(t("asm.row.reviewed-redo", "This plan is reviewed: redoing a cluster drops the review. Press Edit anyway in the details, then Redo."), true);
          openCluster(n.id);
          return;
        }
        A.editOk = false;
        asmPlan("asmPlan", { ops: [{ op: "reset", cluster: n.id }], expected_plan_hash: A.summary.plan_hash });
      }, t("asm.row.redo-aria", "Redo {id}", { id: n.id }), t("armed.redo", "redo {id}", { id: n.id })));
    }
    root.append(row);
  }
}

const stepOfCluster = (id) => stepCluster(A.card?.step_id) === id;

const asmStatusText = (s) => ({
  todo: t("asm.status.todo", "todo"), staged: t("asm.status.staged", "staged"), placed: t("asm.status.placed", "placed"), skipped: t("asm.status.skipped", "skipped"),
})[s] ?? s;

async function openCluster(id) {
  A.selected = id;
  A.detail = await guarded(api.assembly(sid(), "cluster", { cluster: id }));
  A.sig = "";
  renderAsm();
}

async function selectCluster(id) {
  const doc = await guarded(api.assembly(sid(), "cluster", { cluster: id }));
  const refs = (doc?.members || []).map((m) => m.ref);
  if (!refs.length) {
    toast(t("asm.no-parts", "This cluster has no parts to select"), true);
    return;
  }
  act("select", () => api.select(sid(), { ids: [], refs, zoom: true }));
}

async function showCluster(id) {
  A.shapesFocus = id;
  await loadShapes();
  A.sig = "";
  renderAsm();
  if (info()?.overlays?.layer) act("asmOverlays", () => api.assemblyOverlays(sid(), { show: true, ...partsKey(), focus: id }));
}

/**
 * Slack edits wait 600 ms for a quiet moment, then go to the daemon one at a time: each carries the plan hash
 * the previous save returned, so a series of edits is not refused as stale. Nothing is rebuilt meanwhile.
 */
function queueSlack(cluster, value, member) {
  A.slackPending.set(`${cluster}|${member ?? ""}`, { cluster, value, member });
  clearTimeout(A.slackTimer);
  A.slackTimer = setTimeout(() => {
    A.slackTimer = null;
    drainSlack();
  }, 600);
}

async function drainSlack() {
  if (A.slackBusy) return;
  A.slackBusy = true;
  const sess = sid();
  let hash = A.summary?.plan_hash;
  let saved = 0;
  let failed = false;
  A.editOk = false;
  try {
    while (A.slackPending.size && sess === sid() && A.slackTimer === null) {
      const [key, e] = A.slackPending.entries().next().value;
      A.slackPending.delete(key);
      try {
        const res = await api.assemblyPlan(sess, slackOp(e.cluster, e.value, hash, e.member));
        hash = res.plan_hash_after ?? res.plan_hash ?? hash;
        saved += 1;
      } catch (err) {
        failed = true;
        A.slackPending.clear();
        toast(err instanceof ApiError && err.code === "stale_plan" ? t("asm.stale-plan", "The plan changed meanwhile; check it and set it again") : errorText(err), true);
      }
    }
  } finally {
    A.slackBusy = false;
  }
  if (saved && !failed) toast(saved === 1 ? t("result.plan-saved", "Plan saved") : t("asm.slack-saved", "Plan saved ({n} slack changes)", { n: saved }));
  A.sig = "";
  A.loadedAt = 0;
  await loadAssembly(true);
  renderAsm();
  if (A.slackPending.size && A.slackTimer === null) drainSlack();
}

function slackControl(label, current, node, member) {
  const compact = member !== null;
  const reviewed = asmReviewState() === "reviewed";
  const locked = reviewed && !A.editOk;
  const def = compact ? node.slackShown : node.defaultMm;
  const isDef = current === null;
  const shown = isDef ? (compact ? node.slackShown : node.slackShown) : current;
  const value = shown;
  const range = el("input", { type: "range", min: 0, max: 5, step: 0.1, value: Math.min(5, value), "aria-label": t("asm.slack.range", "{label} slack in mm", { label }), disabled: locked });
  const num = el("input", { type: "number", min: 0, max: 50, step: 0.1, value: Number(value).toFixed(1), "aria-label": t("asm.slack.number", "{label} slack, number", { label }), disabled: locked });
  const dflt = el("input", { type: "checkbox", checked: isDef, "aria-label": t("asm.slack.default-aria", "{label} slack: use the plan default", { label }), disabled: locked });
  const send = (v) => queueSlack(node.id, v, member);
  const endDrag = () => {
    A.dragging = false;
    renderAsm();
  };
  range.addEventListener("pointerdown", () => {
    A.dragging = true;
    window.addEventListener("pointerup", endDrag, { once: true });
    window.addEventListener("pointercancel", endDrag, { once: true });
  });
  range.addEventListener("input", () => {
    num.value = Number(range.value).toFixed(1);
    dflt.checked = false;
    send(range.value);
  });
  num.addEventListener("input", () => {
    if (num.value === "") return;
    dflt.checked = false;
    if (Number(num.value) <= 5) range.value = num.value;
    send(num.value);
  });
  dflt.addEventListener("change", () => send(dflt.checked ? null : num.value));
  return el("div", { class: "row-actions asm-slack" }, el("span", { text: label }), ...(compact ? [] : [range]), num, el("span", { class: "muted", text: "mm" }), el("label", { class: "chk" }, dflt, ` ${t("asm.slack.default", "default ({mm})", { mm: slackText(def) })}`));
}

/** The keyboard path of the region drag: x, y, width and height of the region that holds this cluster. */
function regionFieldsRow(node) {
  const shape = node.region ? A.shapes?.shapes?.find((s) => s.kind === "region" && s.id === node.region) : null;
  const row = el("div", { class: "row-actions asm-region-fields", id: "asm-region-fields" });
  if (!node.region) return row;
  const f = shape ? regionFields(shape) : null;
  if (!f) {
    row.append(el("span", { class: "muted", text: shape ? t("asm.region.not-rect", "Region {id} is not a plain rectangle: change it in the plan", { id: node.region }) : t("asm.region.need-pic", "Region {id}: show the board picture to edit it", { id: node.region }) }));
    return row;
  }
  const inputs = {};
  row.append(el("span", { text: t("asm.region.fields", "Region {id} (mm)", { id: node.region }) }));
  for (const [k, label] of [["x", "x"], ["y", "y"], ["w", t("asm.region.w", "width")], ["h", t("asm.region.h", "height")]]) {
    const inp = el("input", { type: "number", step: "0.1", value: String(f[k]), "aria-label": t("asm.region.field-aria", "Region {id} {name}", { id: node.region, name: label }) });
    inputs[k] = inp;
    inp.addEventListener("change", () => {
      if (asmLocked()) {
        inp.value = String(f[k]);
        asmLockedToast();
        return;
      }
      const op = regionFieldsOp(shape, Object.fromEntries(Object.entries(inputs).map(([n, i]) => [n, i.value])), A.summary.plan_hash);
      if (op) asmSaveRegion(op);
    });
    row.append(el("label", { class: "chk" }, `${label} `, inp));
  }
  return row;
}

function renderAsmDetail() {
  const box = $("asm-detail");
  const d = A.detail;
  const node = A.selected ? asmNode(A.selected) : null;
  if (!d || !node || d.cluster?.id !== A.selected) return;
  const c = d.cluster;
  box.append(el("h4", { text: `${c.id}${c.label ? `: ${c.label}` : ""}` }));
  box.append(el("p", { class: "muted", text: `${asmStatusText(c.status)}, ${c.kind}${c.domain ? `, ${c.domain}` : ""}${c.region ? t("asm.detail.region", ", region {region}", { region: c.region }) : ""}${c.origin ? t("asm.detail.origin", ", made by {origin}", { origin: c.origin }) : ""}${c.note ? `. ${c.note}` : ""}` }));
  const reviewed = asmReviewState() === "reviewed";
  if (reviewed && !A.editOk) {
    const ok = el("button", { type: "button", id: "asm-edit-ok", text: t("asm.edit-anyway", "Edit anyway") });
    ok.addEventListener("click", () => {
      A.editOk = true;
      A.sig = "";
      renderAsm();
    });
    box.append(el("div", { class: "alert warn" }, el("span", { class: "grow", text: t("asm.slack-drops", "Changing slack changes the plan and drops the review.") }), ok));
  }
  const ask = el("input", { type: "checkbox", id: "asm-ask-person", checked: !!node.ask, "aria-label": t("asm.ask.aria", "Ask a person at the floor step of {id}", { id: c.id }) });
  ask.addEventListener("change", () => asmPlan("asmPlan", askPersonOp(c.id, ask.checked, A.summary.plan_hash)));
  box.append(el("label", { class: "chk", title: t("asm.ask.title", "Auto stops at this cluster's floor step and waits for your answer. It only stops the run; the plan is not locked.") }, ask, ` ${t("asm.ask.label", "Ask a person at the floor step")}`));
  box.append(regionFieldsRow(node));
  box.append(el("p", { class: "muted", id: "asm-slack-help", text: t("asm.slack-help", "Slack: how far this cluster's parts may drift from their staged places in later stages") }));
  box.append(slackControl(t("asm.slack.cluster", "Cluster"), node.slackMm, node, null));
  if (d.members?.length) {
    const table = el("table", { class: "mini" }, el("thead", {}, el("tr", {}, ...[t("asm.col.part", "Part"), t("asm.col.tie", "Tie"), t("asm.col.via", "Via"), t("asm.col.slack", "Slack")].map((h) => el("th", { text: h, scope: "col" })))));
    const tb = el("tbody");
    for (const m of d.members) {
      const cell = el("td");
      cell.append(slackControl(m.ref, m.slack_mm ?? null, node, m.id ?? m.ref));
      tb.append(el("tr", {}, el("td", { text: m.ref }), el("td", { text: m.tie ?? "" }), el("td", { text: m.via ?? "" }), cell));
    }
    table.append(tb);
    box.append(table);
  }
  if (d.ties_lost?.length) box.append(el("p", { class: "asm-hint", text: t("asm.ties-lost", "Ties lost: {list}", { list: d.ties_lost.join(", ") }) }));
}

function renderAsmOverlays() {
  const box = $("asm-overlays");
  const layer = info()?.overlays?.layer;
  box.append(el("h3", { text: t("ctl.group.overlays", "Overlays") }));
  const row = el("div", { class: "row-actions" });
  for (const p of ASM_BULK) {
    const cb = el("input", { type: "checkbox", id: `asm-part-${p}`, checked: A.parts[p] });
    cb.addEventListener("change", () => {
      A.parts[p] = cb.checked;
    });
    row.append(el("label", { class: "chk" }, cb, ` ${{ slots: t("asm.part.slots", "slots"), regions: t("asm.part.regions", "regions"), bodies: t("asm.part.bodies", "bodies") }[p]}`));
  }
  const show = el("button", { type: "button", id: "asm-show-kicad", text: t("asm.show-kicad", "Show in KiCad"), disabled: !layer, title: layer ? t("asm.show-once", "One undoable step on the overlay layer") : t("asm.show-need-layer", "Choose an overlay layer in the Controls tab first") });
  show.addEventListener("click", () => act("asmOverlays", () => api.assemblyOverlays(sid(), { show: true, ...partsKey() })));
  const clr = el("button", { type: "button", id: "asm-clear-kicad", text: t("asm.clear-overlays", "Clear assembly overlays"), disabled: !layer });
  clr.addEventListener("click", () => act("asmOverlays", () => api.assemblyOverlays(sid(), { show: false })));
  const pic = el("button", { type: "button", id: "asm-pic", "aria-pressed": String(A.shapes !== null), text: A.shapes ? t("asm.hide-pic", "Hide on the board picture") : t("asm.show-pic", "Show on the board picture") });
  pic.addEventListener("click", async () => {
    if (A.shapes) {
      A.shapes = null;
      renderHits();
    } else {
      A.shapesFocus = "";
      await loadShapes();
    }
    A.sig = "";
    renderAsm();
  });
  const rg = el("button", { type: "button", id: "asm-region-edit", "aria-pressed": String(A.regionEdit), disabled: !A.shapes, title: A.shapes ? t("asm.region.edit-title", "Drag a region by its body, or a corner to reshape it; Esc cancels") : t("asm.region.edit-need", "Show the board picture first"), text: A.regionEdit ? t("asm.region.edit-off", "Stop editing regions on the picture") : t("asm.region.edit-on", "Edit regions on the picture") });
  rg.addEventListener("click", () => {
    A.regionEdit = !A.regionEdit;
    A.sig = "";
    renderAsm();
  });
  box.append(row, el("div", { class: "row-actions" }, show, clr, pic, rg));
  if (!layer) box.append(el("p", { class: "muted", text: t("asm.layer-note", "Drawing in KiCad needs an overlay layer; the picture works without.") }));
}

function renderShapes() {
  const svg = $("pic-shapes");
  clear(svg);
  if (!A.shapes || !S.meta || !B.size.w) return;
  const w = picWidth();
  svg.setAttribute("width", String(w));
  svg.setAttribute("height", String(B.size.h * B.view.z));
  for (const s of shapesOnPicture(S.meta, A.shapes.shapes, w)) {
    const poly = document.createElementNS(svg.namespaceURI, "polygon");
    poly.setAttribute("points", s.attr);
    poly.setAttribute("class", `${s.kind}${s.focus || (A.shapesFocus && s.cluster === A.shapesFocus) ? " focus" : ""}`);
    const t = document.createElementNS(svg.namespaceURI, "title");
    t.textContent = s.label;
    poly.append(t);
    svg.append(poly);
  }
}

/**
 * The assembly asks for a person: show the cluster on the board picture, once per step. Drawing in KiCad would
 * make an undo entry nobody asked for, so that stays the "Show in KiCad" button of the alert.
 */
function asmEscalate(d) {
  const e = asmEscalationFocus(d, A.seen);
  if (!e) return;
  A.seen = e.key;
  A.shapesFocus = e.focus;
  loadShapes().then(() => {
    A.sig = "";
    renderAsm();
  });
}

// ---- AI chat: a model the person picked, working through the copperlint tools ---------------------------------

const CHAT_KEY = "copperlint-chat";
const CH = {
  jobLines: {}, // job id -> the chat line that shows it
  id: null, // chat id (c1, ...) shown in the panel
  info: null, // the chat summary from the daemon
  list: [], // chats of the active board session
  count: 0, // items rendered
  calls: {}, // tool call id -> {name, args}
  poll: null,
  key: "", // API key typed in this page; never stored in the browser
  sent: [],
  sentAt: 0,
  sessionOf: null,
  presets: [], // services offered, from the daemon
  stages: [], // the flow stages, from the daemon
  stageRows: [], // the "Model per flow stage" table being edited
  sentStep: "", // the step whose requests the "What was sent" window lists; empty: all
  sending: false, // a message is on its way (a second Enter must not send it twice)
  waiting: null, // the latest needs_person item: the step the run waits at, for "Let copperlint decide"
  answering: false, // your answer to a waiting step is on its way
  personRows: [], // the answer buttons drawn on needs_person items: only the current wait's are enabled
};

function chatPrefs() {
  try {
    return JSON.parse(localStorage.getItem(CHAT_KEY) || "{}") || {};
  } catch {
    return {};
  }
}

function saveChatPrefs() {
  const p = {
    preset: $("chat-preset").value,
    endpoint: $("chat-endpoint").value.trim(),
    model: $("chat-model").value.trim(),
    role: $("chat-role").value,
    job_cap: Number($("chat-cap").value) || 120,
    think: $("chat-think").value,
    num_ctx: Number($("chat-ctx").value) || 16384,
    keyEnv: $("chat-keyenv").value.trim(),
    instructions: $("chat-instr").value,
    showDefault: $("chat-showdef").checked,
    maxSteps: $("chat-maxsteps").value,
    minConfidence: $("chat-minconf").value,
    useStages: $("chat-usestages").checked,
  };
  try {
    localStorage.setItem(CHAT_KEY, JSON.stringify(p));
  } catch { /* storage may be disabled */ }
}

const NO_PRESET = { id: "custom", label: "OpenAI-compatible server", provider: "openai", endpoint: "", key_env: "" };
const presetOf = (id) => CH.presets.find((p) => p.id === id) ?? CH.presets[0] ?? NO_PRESET;
const needsKey = (p) => p.key_env !== undefined;

function applyPreset(id, load = true) {
  const p = presetOf(id);
  $("chat-preset").value = p.id;
  $("chat-endpoint").value = p.endpoint;
  $("chat-keyenv").value = p.key_env ?? "";
  $("chat-model").value = p.model ?? "";
  if (p.roles && !p.roles.includes($("chat-role").value)) $("chat-role").value = p.roles[0];
  clear($("chat-models"));
  $("chat-http").checked = false;
  renderChatSetup();
  $("chat-models-note").textContent = "";
  void load; // models are fetched only when the person presses "Load models"
}

function renderChatSetup() {
  const p = presetOf($("chat-preset").value);
  $("chat-keyrow").hidden = !needsKey(p);
  $("chat-ctxrow").hidden = p.provider !== "ollama";
  $("chat-thinkrow").hidden = p.provider !== "ollama";
  $("chat-caprow").hidden = $("chat-role").value === "ask";
  $("chat-asmrow").hidden = $("chat-role").value !== "assembler";
  const ep = $("chat-endpoint").value.trim();
  const kind = ep ? endpointKind(ep) : "";
  $("chat-httprow").hidden = kind !== "http" && kind !== "name";
  const ollamaNote = p.provider === "ollama" && kind && kind !== "local" ? ` ${t("chat.where.ollama-note", "On that machine Ollama must listen beyond itself: set OLLAMA_HOST=0.0.0.0 and restart it.")}` : "";
  const where = {
    "": p.provider === "ollama" ? t("chat.where.ollama", "Enter the base URL of the Ollama server, for example its Tailscale address 100.x.y.z with port 11434.") : t("chat.where.enter", "Enter the server's base URL."),
    bad: t("chat.where.bad", "The endpoint must be an http or https URL."),
    local: t("chat.where.local", "The model runs on this machine; board data stays here."),
    tailnet: t("chat.where.tailnet", "Tailscale address: board data goes to {ep} inside your tailnet, which Tailscale encrypts, so http is fine.", { ep }),
    name: t("chat.where.name", "{ep}: a Tailscale MagicDNS name works over http (the daemon checks it resolves to a tailnet address). Any other host needs https or the box above.", { ep }),
    https: t("chat.where.https", "Board data (parts, positions, lint findings) is sent to {ep} over https.", { ep }),
    http: $("chat-http").checked ? t("chat.where.http-ok", "Board data is sent to {ep} over plain http, unencrypted.", { ep }) : t("chat.where.http-refused", "Plain http to another machine is refused unless you allow it above. Prefer https or the machine's Tailscale address."),
  }[kind];
  const roleNote = p.roles && !p.roles.includes($("chat-role").value) ? ` ${t("chat.where.decider-role", "A decision model answers only the assembler's steps: choose the Assembler role.")}` : "";
  $("chat-where").textContent = where + ollamaNote + roleNote;
}

function chatSettings() {
  const p = presetOf($("chat-preset").value);
  const s = {
    provider: p.provider,
    endpoint: $("chat-endpoint").value.trim(),
    model: $("chat-model").value.trim(),
    role: $("chat-role").value,
    instructions: $("chat-instr").value.trim(),
    stage_models: $("chat-usestages").checked,
  };
  if (!$("chat-httprow").hidden && $("chat-http").checked) s.allow_http = true;
  Object.assign(s, chatExtras({ role: s.role, provider: p.provider, jobCap: $("chat-cap").value, think: $("chat-think").value, showDefault: $("chat-showdef").checked, maxSteps: $("chat-maxsteps").value, minConfidence: $("chat-minconf").value }));
  if (p.provider === "ollama") s.num_ctx = Math.round(Number($("chat-ctx").value) || 16384);
  if (needsKey(p)) {
    CH.key = $("chat-key").value.trim();
    if (CH.key) s.api_key = CH.key;
    else if ($("chat-keyenv").value.trim()) s.api_key_env = $("chat-keyenv").value.trim();
  }
  return s;
}

async function loadModels(quiet = false) {
  const btn = $("chat-load");
  btn.disabled = true;
  $("chat-models-note").textContent = "";
  try {
    const doc = await api.chatModels(chatSettings());
    const list = $("chat-models");
    clear(list);
    for (const m of doc.models) list.append(el("option", { value: m }));
    if (!$("chat-model").value.trim() && doc.models.length) $("chat-model").value = doc.models[0];
    if (!quiet) toast(doc.models.length ? t("chat.models-found", "{n} models at {endpoint}", { n: doc.models.length, endpoint: doc.endpoint }) : t("chat.models-none", "No models at {endpoint}", { endpoint: doc.endpoint }));
  } catch (e) {
    $("chat-models-note").textContent = errorText(e);
    if (!quiet) toast(errorText(e), true);
  } finally {
    btn.disabled = false;
  }
}

function resetChatView() {
  CH.count = 0;
  CH.calls = {};
  CH.jobLines = {};
  CH.waiting = null;
  CH.personRows = [];
  clear($("chat-log"));
}

async function refreshChats() {
  const id = sid();
  if (CH.sessionOf !== id) {
    CH.sessionOf = id;
    CH.id = null;
    CH.info = null;
    resetChatView();
  }
  const doc = id ? await guarded(api.chats(id)) : null;
  CH.list = doc?.chats ?? [];
  if (CH.id && !CH.list.some((c) => c.chat === CH.id)) {
    CH.id = null;
    CH.info = null;
    resetChatView();
  }
  if (!CH.id && CH.list.length) CH.id = CH.list.at(-1).chat;
  if (CH.id) await chatSync();
  renderChat();
}

async function chatSync() {
  const cid = CH.id;
  if (!cid) return;
  let doc;
  try {
    doc = await api.chatView(cid, CH.count);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      CH.id = null;
      CH.info = null;
      resetChatView();
      renderChat();
      return;
    }
    return;
  }
  if (cid !== CH.id) return;
  CH.info = doc;
  const log = $("chat-log");
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  for (const item of doc.items) {
    if (item.n !== CH.count) continue;
    const line = chatJobTarget(item, CH.jobLines);
    if (line?.isConnected) {
      line.textContent = item.text; // the latest state of that job id, in the line already drawn
      line.dataset.status = item.status;
    } else {
      const node = chatItem(item);
      if (item.kind === "job" || item.kind === "job_end") CH.jobLines[item.job] = node;
      if (item.role === "step" && item.kind === "needs_person") CH.waiting = item;
      log.append(node);
    }
    CH.count += 1;
  }
  if (atEnd) log.scrollTop = log.scrollHeight;
  clearTimeout(CH.poll);
  CH.poll = doc.status !== "idle" ? setTimeout(chatSync, 1000) : null;
  refreshPersonRows();
  renderChat();
}

/** Enable the answer buttons of the card the run waits at only; every older card's stay disabled. */
function refreshPersonRows() {
  for (const row of CH.personRows) {
    const live = !CH.answering && personAnswersLive(row.item, CH.waiting, CH.info);
    for (const b of row.buttons) b.disabled = !live;
  }
}

function chatItem(m) {
  if (m.role === "user") return el("div", { class: "msg user", text: m.text });
  if (m.role === "step") return chatStepItem(m);
  if (m.role === "notice") {
    const extra = chatNoticeExtra(m);
    const box = el("div", { class: `msg notice${m.error ? " bad" : ""}${m.kind ? ` ${m.kind}` : ""}`, role: m.error ? "alert" : null, "data-kind": m.kind ?? null, text: m.text });
    if (extra) box.append(el("span", { class: "meta", text: extra }));
    return box;
  }
  if (m.role === "assistant") {
    for (const c of m.calls || []) CH.calls[c.id] = c;
    const box = el("div", { class: "msg ai" });
    if (m.text) box.append(m.text);
    else if (!m.calls?.length) box.append(el("span", { class: "muted", text: t("chat.no-reply", "(no reply)") }));
    else box.append(el("span", { class: "muted", text: t("chat.calls", "calls {names}", { names: m.calls.map((c) => c.name).join(", ") }) }));
    if (m.thinking) box.append(el("details", {}, el("summary", { text: t("chat.reasoning", "Reasoning") }), el("pre", { text: m.thinking })));
    return box;
  }
  const call = CH.calls[m.id] ?? { name: m.name, args: {} };
  let pretty = m.text;
  try {
    pretty = JSON.stringify(JSON.parse(m.text), null, 1);
  } catch { /* keep the raw text */ }
  const args = chatArgsText(call.args);
  return el(
    "details",
    { class: `tool${m.error ? " bad" : ""}` },
    el("summary", {}, el("span", { class: "tname", text: m.name }), args ? ` ${args}` : "", ` : ${chatResultText(m.text, m.error)}`),
    el("pre", { text: t("chat.arguments", "arguments {json}", { json: JSON.stringify(call.args, null, 1) }) }),
    el("pre", { text: pretty.length > 6000 ? `${pretty.slice(0, 6000)}\n...` : pretty }),
  );
}

/** A step of an assembler run: what was asked, who answered, and what came of it; or the step that waits for you. */
function chatStepItem(m) {
  const v = chatStepView(m);
  const box = el("div", { class: `msg step${v.kind === "needs_person" ? " needs" : ""}`, "data-kind": v.kind, "data-step": v.stepId });
  box.append(el("b", { text: v.title }));
  if (v.kind === "needs_person") box.append(el("span", { class: "meta", text: `  ${t("chat.waits-for-you", "waits for you")}` }));
  else if (v.byText) box.append(el("span", { class: "meta", text: `  ${v.byText}` }));
  if (v.text) box.append(el("div", { text: v.text }));
  if (v.menu.length) {
    const ol = el("ol", { start: String(v.menu[0].i) });
    for (const x of v.menu) ol.append(el("li", { class: x.chosen ? "chosen" : "", value: x.i, text: `${x.text}${x.isDefault ? ` ${t("chat.menu-default", "(default)")}` : ""}${x.chosen ? ` ${t("chat.menu-chosen", "<- chosen")}` : ""}` }));
    box.append(ol);
  }
  const facts = [v.result && t("chat.result", "result: {result}", { result: v.result }), v.hard, v.local, v.invalid ? t("chat.invalid", "{n} invalid answer(s)", { n: v.invalid }) : ""].filter(Boolean);
  if (facts.length) box.append(el("div", { class: "meta", text: facts.join(" | ") }));
  if (v.reply) box.append(el("details", {}, el("summary", { text: t("chat.model-reply", "The model's reply") }), el("pre", { text: v.reply })));
  const answers = personAnswers(m);
  if (answers.length) {
    const row = el("div", { class: "row-actions person-answers", role: "group", "aria-label": t("chat.answer-aria", "Your answer to step {step}", { step: v.stepId }) });
    const buttons = answers.map((a) => el("button", { type: "button", class: a.isDefault ? "default" : "", text: a.label, title: a.isDefault ? t("chat.pick-title", "Copperlint's pick, sent as your answer") : t("chat.answer-title", "Your answer to this step"), "data-answer": a.body.answer }));
    buttons.forEach((btn, k) => btn.addEventListener("click", () => answerWaiting(answers[k].body, "resume", buttons)));
    // drawn disabled: refreshPersonRows enables them when this is the card the run waits at
    for (const b of buttons) b.disabled = true;
    row.append(...buttons);
    box.append(row);
    CH.personRows.push({ item: m, buttons });
  }
  if (v.stepId && m.kind === "step") {
    const sent = el("button", { type: "button", class: "link", text: t("chat.sent-step", "What was sent for this step") });
    sent.addEventListener("click", () => showSent(0, v.stepId));
    box.append(sent);
  }
  return box;
}

/** Run buttons and the step-log link of an assembler chat; rebuilt only when what they offer changes. */
function renderRun() {
  const box = $("chat-run");
  const list = chatRunButtons(CH.info);
  const link = $("chat-steps");
  link.hidden = !(CH.id && CH.info?.role === "assembler");
  if (!link.hidden) link.href = `/api/v1/chats/${CH.id}/steps.jsonl`;
  box.hidden = !list.length;
  const sig = JSON.stringify([CH.id, list.map((b) => b.action)]);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.replaceChildren(...list.map((b) => {
    const btn = el("button", { type: "button", text: b.label, title: b.title, "data-run": b.action });
    btn.addEventListener("click", async () => {
      if (b.person) {
        // the run waits for you: copperlint's pick for that step goes out as your answer, then the run goes on
        const body = personAnswersLive(CH.waiting, CH.waiting, CH.info) ? personDefault(CH.waiting) : null;
        if (body) return answerWaiting(body, b.action === "decide" ? "resume" : "decide_rest", [btn]);
        toast(t("chat.not-current", "The step on screen is not the one the run waits at. Press Resume to show the current step."), true);
        return;
      }
      btn.disabled = true;
      try {
        await api.chatRun(CH.id, b.action);
      } catch (e) {
        toast(errorText(e), true);
      }
      await chatSync();
    });
    return btn;
  }));
}

/**
 * Your answer to the step an assembler chat waits at: sent to the window-only step route as yours (the window's
 * login; the chat and its model never hold it), then the chat is told to go on (`then`: resume or decide_rest).
 * A card that is out of date (the board, the plan or the step changed since it was shown) is refused by the daemon;
 * the chat then reads the card again and shows the current one (`refresh`: no step is taken).
 */
async function answerWaiting(body, then, buttons) {
  const cid = CH.id;
  const session = CH.info?.session ?? sid();
  if (!cid || !session || CH.answering) return;
  CH.answering = true;
  for (const b of buttons) b.disabled = true;
  try {
    const res = await api.assemblyStep(session, body);
    toast(resultText("asmStep", res));
    try {
      await api.chatRun(cid, then);
    } catch (e) {
      toast(errorText(e), true);
    }
  } catch (e) {
    const err = personAnswerError(e);
    toast(err.text, true);
    if (!err.stale) for (const b of buttons) b.disabled = false; // a card's own buttons: refreshPersonRows decides
    else {
      try {
        await api.chatRun(cid, "refresh");
      } catch (e2) {
        toast(errorText(e2), true);
      }
    }
  } finally {
    CH.answering = false;
  }
  if (S.tab === "asm") {
    A.loadedAt = 0;
    loadAssembly(true).then(renderAsm);
  }
  await chatSync();
}

function renderChat() {
  const pick = $("chat-pick");
  clear(pick);
  if (!CH.list.length) pick.append(el("option", { value: "", text: t("chat.none-yet", "(none yet)") }));
  for (const c of CH.list) pick.append(el("option", { value: c.chat, text: `${c.chat}: ${c.title} (${c.model})` }));
  pick.value = CH.id ?? "";
  const i = CH.info;
  const busy = !!i && i.status !== "idle";
  $("chat-close").disabled = !CH.id;
  $("chat-text").disabled = !CH.id || busy;
  $("chat-send").disabled = !CH.id || busy;
  $("chat-stop").hidden = !busy;
  $("chat-sent").disabled = !CH.id || !i?.usage?.requests;
  $("chat-start").disabled = !sid();
  const st = $("chat-status");
  st.textContent = !sid() ? t("chat.open-board", "Open a board first.") : !i ? "" : busy ? (i.status === "stopping" ? t("chat.stopping", "stopping") : t("chat.working", "working")) : `${i.role}, ${i.model}`;
  st.classList.toggle("chat-working", busy);
  const via = { local: t("chat.via-local", "on this machine"), tailnet: t("chat.via-tailnet", "{endpoint} (Tailscale)", { endpoint: i?.endpoint }), http: t("chat.via-http", "{endpoint} (plain http)", { endpoint: i?.endpoint }) }[i?.transport] ?? i?.endpoint;
  $("chat-usage").textContent = i ? t("chat.usage", "{via} | usage {in} in, {out} out, {requests} requests", { via, in: i.usage.in, out: i.usage.out, requests: i.usage.requests }) : "";
  if (!CH.id && !$("chat-setup").open) $("chat-setup").open = true;
  renderQuick();
  renderRun();
  for (const b of $("chat-quick").querySelectorAll("button")) b.disabled = busy || (!CH.id && !b.dataset.start);
}

/** Quick-action buttons for the flow's current stage; rebuilt only when stage, role or report mode changes. */
function renderQuick() {
  const quick = $("chat-quick");
  const role = CH.id ? (CH.info?.role ?? null) : null;
  const list = chatQuick(S.flow, role, { report: info()?.mode === "report" });
  const sig = JSON.stringify(list.map((q) => [q.id, q.label]));
  if (quick.dataset.sig === sig) return;
  quick.dataset.sig = sig;
  quick.replaceChildren(...list.map((q) => {
    const b = el("button", { type: "button", title: q.title, text: q.label, "data-quick": q.id, "data-writes": q.writes ? "1" : null, "data-start": q.start });
    b.addEventListener("click", () => {
      if (q.start) {
        const opt = [...$("chat-role").options].find((o) => o.value === q.start);
        if (opt) $("chat-role").value = q.start;
        $("chat-setup").open = true;
        $("chat-model").focus();
      } else sendChat(q.text);
    });
    return b;
  }));
}

async function startChat() {
  const id = sid();
  if (!id) return toast(t("chat.open-board", "Open a board first."), true);
  const s = chatSettings();
  if (!s.model) return toast(t("chat.choose-model", "Choose a model first (Load models lists what the server has)."), true);
  saveChatPrefs();
  $("chat-start").disabled = true;
  try {
    const doc = await api.chatCreate(id, s);
    CH.id = doc.chat;
    CH.info = doc;
    resetChatView();
    $("chat-setup").open = false;
    await refreshChats();
    $("chat-text").focus();
  } catch (e) {
    toast(errorText(e), true);
  } finally {
    renderChat();
  }
}

async function sendChat(text) {
  const msg = (text ?? $("chat-text").value).trim();
  if (!msg || !CH.id || CH.sending || (CH.info && CH.info.status !== "idle")) return;
  CH.sending = true;
  if (text === undefined) $("chat-text").value = "";
  try {
    const cid = CH.id;
    const out = await api.chatSend(cid, msg);
    if (out.confirm_required) {
      if (!(await confirmSend(out))) {
        if (text === undefined && !$("chat-text").value) $("chat-text").value = msg;
        return;
      }
      await api.chatSend(cid, msg, true);
    }
    await chatSync();
  } catch (e) {
    if (text === undefined && !$("chat-text").value) $("chat-text").value = msg;
    toast(errorText(e), true);
  } finally {
    CH.sending = false;
  }
}

async function showSent(step = 0, stepId = undefined) {
  if (!CH.id) return;
  if (stepId !== undefined) CH.sentStep = stepId;
  if (step === 0) {
    const doc = await guarded(api.chatSent(CH.id, CH.sentStep || undefined));
    CH.sent = doc?.requests ?? [];
    CH.sentAt = CH.sent.length - 1;
  } else {
    CH.sentAt = Math.max(0, Math.min(CH.sent.length - 1, CH.sentAt + step));
  }
  const r = CH.sent[CH.sentAt];
  $("sent-note").textContent = r
    ? t("chat.sent-note", "Request {request} of this chat ({n} of the last {total} kept) to {url}. Headers sent: {headers} (values not shown).", { request: r.request, n: CH.sentAt + 1, total: CH.sent.length, url: r.url, headers: r.headers.join(", ") })
    : t("chat.sent-none", "Nothing was sent yet.");
  $("sent-body").textContent = r ? JSON.stringify(r.body, null, 1) : "";
  $("sent-prev").disabled = CH.sentAt <= 0;
  $("sent-next").disabled = CH.sentAt >= CH.sent.length - 1;
  if (!$("sent-dlg").open) $("sent-dlg").showModal();
}

async function buildChat() {
  wireChat();
  const doc = await guarded(api.chatPresets());
  CH.presets = doc?.presets ?? [];
  const roleSel = $("chat-role");
  const keep = roleSel.value;
  clear(roleSel);
  for (const r of chatRoleOptions(doc?.roles)) roleSel.append(el("option", { value: r.value, text: r.label }));
  roleSel.value = [...roleSel.options].some((o) => o.value === keep) ? keep : roleSel.options[0].value;
  const sel = $("chat-preset");
  for (const p of CH.presets) sel.append(el("option", { value: p.id, text: p.label }));
  const prefs = chatPrefs();
  applyPreset(prefs.preset ?? "ollama", false);
  if (prefs.endpoint) $("chat-endpoint").value = prefs.endpoint;
  if (prefs.model) $("chat-model").value = prefs.model;
  if (prefs.role) $("chat-role").value = prefs.role;
  if (prefs.num_ctx) $("chat-ctx").value = String(prefs.num_ctx);
  if (prefs.job_cap) $("chat-cap").value = String(prefs.job_cap);
  if (prefs.think) $("chat-think").value = prefs.think;
  if (prefs.keyEnv !== undefined && needsKey(presetOf(sel.value))) $("chat-keyenv").value = prefs.keyEnv;
  if (prefs.instructions) $("chat-instr").value = prefs.instructions;
  if (prefs.showDefault === false) $("chat-showdef").checked = false;
  if (prefs.maxSteps) $("chat-maxsteps").value = String(prefs.maxSteps);
  if (prefs.minConfidence) $("chat-minconf").value = String(prefs.minConfidence);
  if (prefs.useStages === false) $("chat-usestages").checked = false;
  renderChatSetup();
  CH.stages = doc?.stages ?? [];
  await loadStageModels();
}

// ---- model per flow stage (window setting chat.stage_models) ---------------------------------------------

async function loadStageModels() {
  let table = {};
  try {
    const doc = await api.settings();
    table = doc.settings?.find((s) => s.key === "chat.stage_models")?.value ?? {};
  } catch { /* an older daemon, or not the window's login: the table stays empty */ }
  CH.stageRows = stageModelRows(table, CH.stages, CH.presets);
  renderStageRows();
}

function renderStageRows() {
  const box = clear($("chat-stage-rows"));
  $("chat-stages").hidden = !CH.stages.length;
  for (const r of CH.stageRows) {
    const listId = `chat-stage-models-${r.stage}`;
    const sel = el("select", { "aria-label": t("chat.stage-service", "Service for {stage}", { stage: r.name }) },
      el("option", { value: "", text: t("chat.stage-own", "The chat's own model") }),
      ...CH.presets.filter((p) => presetFitsStage(p, r.stage)).map((p) => el("option", { value: p.id, text: p.label })));
    sel.value = r.preset;
    const ep = el("input", { type: "text", autocomplete: "off", spellcheck: "false", "aria-label": t("chat.stage-endpoint", "Endpoint for {stage}", { stage: r.name }) });
    ep.value = r.endpoint;
    const model = el("input", { type: "text", list: listId, autocomplete: "off", spellcheck: "false", "aria-label": t("chat.stage-model", "Model for {stage}", { stage: r.name }) });
    model.value = r.model;
    const ctx = el("input", { type: "number", min: "2048", max: "1048576", step: "1024", placeholder: "num_ctx", "aria-label": t("chat.stage-ctx", "Context length for {stage}", { stage: r.name }) });
    ctx.value = r.numCtx;
    const load = el("button", { type: "button", text: t("chat.load-models", "Load models") });
    const more = el("div", { class: "chat-stage-more" }, ep, model, ctx, load, el("datalist", { id: listId }));
    const show = () => {
      const p = CH.presets.find((x) => x.id === sel.value);
      more.hidden = !p;
      ctx.hidden = !p || p.provider !== "ollama";
    };
    sel.addEventListener("change", () => {
      const p = CH.presets.find((x) => x.id === sel.value);
      r.preset = sel.value;
      r.endpoint = ep.value = p ? p.endpoint || "" : "";
      r.model = model.value = p ? p.model || "" : "";
      show();
    });
    ep.addEventListener("input", () => { r.endpoint = ep.value; });
    model.addEventListener("input", () => { r.model = model.value; });
    ctx.addEventListener("input", () => { r.numCtx = ctx.value; });
    load.addEventListener("click", async () => {
      const entry = stageModelTable([{ ...r, model: "-" }], CH.presets)[r.stage];
      if (!entry) return;
      load.disabled = true;
      try {
        const doc = await api.chatModels({ ...entry, model: "" });
        const list = $(listId);
        clear(list);
        for (const m of doc.models) list.append(el("option", { value: m }));
        toast(doc.models.length ? t("chat.models-found", "{n} models at {endpoint}", { n: doc.models.length, endpoint: doc.endpoint }) : t("chat.models-none", "No models at {endpoint}", { endpoint: doc.endpoint }));
      } catch (e) {
        toast(errorText(e), true);
      } finally {
        load.disabled = false;
      }
    });
    show();
    ep.placeholder = t("chat.endpoint", "Endpoint");
    model.placeholder = t("chat.model", "Model");
    box.append(el("div", { class: "chat-stage" }, el("div", { class: "chat-stage-head" }, el("span", { text: r.name }), sel), more));
  }
}

async function saveStageModels() {
  const btn = $("chat-stages-save");
  btn.disabled = true;
  try {
    const doc = await api.settingsSet({ "chat.stage_models": stageModelTable(CH.stageRows, CH.presets) });
    const table = doc.settings?.find((s) => s.key === "chat.stage_models")?.value ?? {};
    CH.stageRows = stageModelRows(table, CH.stages, CH.presets);
    renderStageRows();
    toast(t("chat.stages-saved", "Stage models saved: {n} stages have their own model.", { n: Object.keys(table).length }));
  } catch (e) {
    toast(errorText(e), true);
  } finally {
    btn.disabled = false;
  }
}

function wireChat() {
  const sel = $("chat-preset");
  const quick = $("chat-quick");
  renderQuick();
  sel.addEventListener("change", () => applyPreset(sel.value));
  $("chat-endpoint").addEventListener("input", renderChatSetup);
  $("chat-http").addEventListener("change", renderChatSetup);
  $("chat-load").addEventListener("click", () => loadModels(false));
  $("chat-role").addEventListener("change", renderChatSetup);
  $("chat-start").addEventListener("click", startChat);
  $("chat-stages-save").addEventListener("click", saveStageModels);
  $("chat-new").addEventListener("click", () => {
    $("chat-setup").open = true;
    $("chat-model").focus();
  });
  $("chat-close").addEventListener("click", async () => {
    if (!CH.id) return;
    try {
      await api.chatClose(CH.id);
    } catch (e) {
      toast(errorText(e), true);
    }
    CH.id = null;
    CH.info = null;
    resetChatView();
    refreshChats();
  });
  $("chat-pick").addEventListener("change", (e) => {
    CH.id = e.target.value || null;
    CH.info = null;
    resetChatView();
    refreshChats();
  });
  $("chat-send").addEventListener("click", () => sendChat());
  $("chat-stop").addEventListener("click", async () => {
    if (CH.id) await api.chatStop(CH.id).catch((e) => toast(errorText(e), true));
    chatSync();
  });
  $("chat-text").addEventListener("keydown", (e) => {
    // isComposing / 229: the Enter that ends a Korean or Japanese IME composition must not send
    if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    sendChat();
  });
  $("chat-sent").addEventListener("click", () => showSent(0, ""));
  $("sent-prev").addEventListener("click", () => showSent(-1));
  $("sent-next").addEventListener("click", () => showSent(1));
  $("sent-close").addEventListener("click", () => $("sent-dlg").close());
}

// ---- tabs ----------------------------------------------------------------------------------------------------

const TABS = ["flow", "asm", "plan", "hand", "var", "detail", "log", "history", "controls", "agents", "chat"];
// digits 1-8 keep the tabs they had before the Plan tab; 9 opens it
const DIGIT_TABS = [...TABS.filter((n) => n !== "plan" && n !== "hand" && n !== "var"), "plan"];

function setTab(name, focus = false) {
  S.tab = name;
  for (const t of TABS) {
    const btn = $(`tab-${t}`);
    btn.setAttribute("aria-selected", String(t === name));
    btn.tabIndex = t === name ? 0 : -1;
    $(`p-${t}`).hidden = t !== name;
  }
  if (focus) $(`tab-${name}`).focus();
  clearInterval(S.accountingTimer);
  if (name === "agents") {
    renderAgents();
    S.accountingTimer = setInterval(renderAgents, 10000);
  }
  if (name === "log") reloadCapture();
  if (name === "chat") refreshChats();
  if (name === "asm") loadAssembly(true).then(renderAsm);
  if (name === "var") loadVariants(true);
  renderVariants();
  renderPlan();
  renderHand();
  renderLog();
  renderHistory();
  renderFlow();
}

// ---- sessions dialog -----------------------------------------------------------------------------------------

let instTimer = null;

async function refreshInstances() {
  const doc = await guarded(api.instances());
  const list = $("inst-list");
  clear(list);
  if (!doc) return;
  for (const inst of doc.instances) {
    const b = el("button", { type: "button", text: inst.session ? t("new.switch", "Switch") : t("new.attach", "Attach") });
    b.addEventListener("click", async () => {
      const r = await guarded(api.openSession({ mode: "live", kicad_socket: inst.socket }).catch((e) => {
        toast(errorText(e), true);
        return null;
      }));
      if (r) adopt(r);
    });
    list.append(el("li", {}, el("span", { class: "grow", text: `${inst.board_name || t("new.no-board", "(no board)")}${inst.kicad_version ? `, KiCad ${inst.kicad_version}` : ""}${inst.board_path ? ` - ${inst.board_path}` : ""}` }), b));
  }
  $("inst-note").textContent = doc.instances.length ? (doc.probing ? t("new.more", "Looking for more...") : "") : doc.probing ? t("new.looking", "Looking for KiCad windows...") : t("new.none", "No running KiCad with the API enabled was found. Enable it in KiCad: Preferences, Plugins.");
  if (doc.probing && $("new-dlg").open) instTimer = setTimeout(refreshInstances, 1500);
}

function openNewDialog() {
  const d = $("new-dlg");
  if (d.open) return;
  d.showModal();
  clearTimeout(instTimer);
  refreshInstances();
}

function adopt(info2) {
  S.model.infos[info2.session] = info2;
  S.model.active = info2.session;
  history.replaceState(null, "", `?session=${info2.session}`);
  if ($("new-dlg").open) $("new-dlg").close();
  refreshAll();
}

async function openByPath(mode, field) {
  const v = $(field).value.trim();
  if (!v) return toast(t("new.need-path", "Enter an absolute path first."), true);
  const body = mode === "offline" ? { mode, board_path: v } : { mode, report_path: v };
  try {
    adopt(await api.openSession(body));
  } catch (e) {
    toast(errorText(e), true);
  }
}

// ---- active logins -------------------------------------------------------------------------------------------

function dropNotice(id) {
  S.loginNotices = S.loginNotices.filter((n) => n.id !== id);
  renderAlerts();
}

async function revokeLogin(id) {
  try {
    const r = await api.revokeLogin(id);
    dropNotice(id);
    if (r.this) return signedOut();
    toast(t("logins.signed-out", "Login {id} signed out", { id }));
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) dropNotice(id);
    toast(errorText(e), true);
  }
  if ($("logins-dlg").open) renderLogins();
}

function signedOut() {
  S.events?.close();
  stopProbe();
  S.stream = "signed_out";
  if ($("logins-dlg").open) $("logins-dlg").close();
  renderHeader();
  renderAlerts();
}

async function renderLogins() {
  const body = $("logins-body");
  let doc;
  try {
    doc = await api.logins();
  } catch (e) {
    $("logins-note").textContent = errorText(e);
    return;
  }
  clear(body);
  for (const row of loginRows(doc.logins, S.login)) {
    const tr = el("tr", { class: row.mine ? "mine" : null }, ...row.cells.map((cell, k) => el("td", { class: k === 0 ? "mono" : k === 4 ? "num" : null, text: cell })));
    const b = el("button", { type: "button", text: row.mine ? t("logins.sign-out-this", "Sign out this window") : t("alert.sign-out", "Sign out") });
    if (row.mine) armed(b, t("armed.sign-out-this", "sign out this window"), () => revokeLogin(row.id));
    else b.addEventListener("click", () => revokeLogin(row.id));
    tr.append(el("td", {}, b));
    body.append(tr);
  }
  const n = doc.logins.length;
  $("logins-note").textContent = n === 1 ? t("logins.count-one", "1 login.") : t("logins.count-many", "{n} logins.", { n });
}

function openLogins() {
  const d = $("logins-dlg");
  if (d.open) return;
  $("link-url").hidden = true;
  $("link-copy").hidden = true;
  $("link-url").value = "";
  d.showModal();
  renderLogins();
}

async function makeLink() {
  try {
    const r = await api.launchLink(sid());
    const box = $("link-url");
    box.value = r.url;
    box.hidden = false;
    $("link-copy").hidden = false;
    box.focus();
    box.select();
    renderLogins();
  } catch (e) {
    toast(errorText(e), true);
  }
}

function onLoginEvent(type, data) {
  if (type === "login") {
    const n = loginNotice(data, S.login);
    if (n && !S.loginNotices.some((x) => x.id === n.id)) S.loginNotices.push(n);
  } else if (type === "login_revoked") {
    if (data.login === S.login) return signedOut();
    S.loginNotices = S.loginNotices.filter((x) => x.id !== data.login);
  }
  if ($("logins-dlg").open) renderLogins();
}

// ---- event stream ----------------------------------------------------------------------------------------------

function setStream(state) {
  if (S.stream === state || S.stream === "signed_out") return;
  S.stream = state === "open" ? "open" : state;
  if (state === "lost" || state === "connecting") startProbe();
  else if (state === "open") stopProbe();
  renderHeader();
  renderAlerts();
}

function startProbe() {
  if (S.probe) return;
  S.health = 0;
  S.probe = setInterval(async () => {
    try {
      await api.health();
      S.health = 0;
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) setStream("expired");
      else if (!(e instanceof ApiError) && ++S.health >= 2) setStream("gone");
    }
  }, 3000);
}

function stopProbe() {
  clearInterval(S.probe);
  S.probe = null;
}

function onEvent(type, data) {
  if (S.stream === "signed_out") return;
  if (type === "login" || type === "login_revoked") onLoginEvent(type, data);
  if (type === "chat") {
    if (data.session === sid() && (data.chat === CH.id || !CH.list.some((c) => c.chat === data.chat))) {
      if (data.chat === CH.id) chatSync();
      else if (S.tab === "chat") refreshChats();
    }
    return;
  }
  const effects = reduce(S.model, type, data, new Date().toISOString());
  if (type === "assembly" && data.session === sid()) asmEscalate(data);
  planEvent(type, data);
  handEvent(type, data);
  if (type === "selection" && data.session === sid()) {
    applyFilters(S.shown[S.selected]?.id);
  }
  for (const e of effects) {
    if (e.startsWith("toast:")) toast(e.slice(6));
    else if (e === "close") setStream("gone");
    else schedule(e);
  }
  if (type === "job" && data.session === sid()) {
    if (data.status === "running" || data.status === "queued") {
      trackJob(data.job, data.kind);
    } else {
      S.jobIds.delete(data.job);
      delete S.jobViews[data.job];
      if (data.kind === "place") fetchJob(sid(), data.job);
    }
  }
  if (type === "job" && data.session === sid() && !S.jobsSeen[data.job + data.status]) {
    S.jobsSeen[data.job + data.status] = true;
    toast(t("toast.job", "{kind} {status}", { kind: data.kind, status: data.status }));
  }
  if (type === "hello") {
    for (const k of data.sessions || []) if (!S.model.infos[k]) schedule("all");
  }
  renderAll();
}

// ---- wiring --------------------------------------------------------------------------------------------------------

function wire() {
  $("session-pick").addEventListener("change", (e) => {
    S.model.active = e.target.value || null;
    history.replaceState(null, "", S.model.active ? `?session=${S.model.active}` : location.pathname);
    refreshAll();
  });
  $("new-session").addEventListener("click", openNewDialog);
  $("n-close").addEventListener("click", () => $("new-dlg").close());
  $("new-dlg").addEventListener("close", () => clearTimeout(instTimer));
  $("n-open-board").addEventListener("click", () => openByPath("offline", "n-board"));
  $("n-open-report").addEventListener("click", () => openByPath("report", "n-report"));
  $("b-pause").addEventListener("click", () => act("pause", () => api.pause(sid())));
  $("b-resume").addEventListener("click", () => act("resume", () => api.resume(sid())));
  $("b-select").addEventListener("click", currentToKicad);
  $("b-overlay").addEventListener("click", () => {
    const i = info();
    if (!i) return;
    if ((i.overlays?.count ?? 0) > 0) return act("overlays", () => api.overlayClear(sid()));
    if (!i.overlays?.layer && !i.overlays?.suggested) {
      setTab("controls", true);
      return toast(t("board.no-layer", "No overlay layer is enabled. Enable a user layer such as User.1 in KiCad (File > Board Setup > Board Editor Layers), then choose it here."), true);
    }
    return act("overlays", () => api.overlayRefresh(sid()));
  });
  $("b-side").addEventListener("change", updatePictures);
  initBoardView();
  for (const id of ["l-tier", "l-rule", "l-prio", "l-only"]) $(id).addEventListener("change", () => applyFilters(S.shown[S.selected]?.id));
  $("l-ref").addEventListener("input", () => applyFilters(S.shown[S.selected]?.id));
  $("l-auto").addEventListener("change", (e) => {
    try {
      localStorage.setItem(FOLLOW_KEY, e.target.checked ? "1" : "0");
    } catch { /* storage may be disabled */ }
  });
  $("lbody").addEventListener("keydown", onTableKey);
  $("l-prev").addEventListener("click", () => selectRow((S.page - 1) * PAGE_SIZE));
  $("l-next").addEventListener("click", () => selectRow((S.page + 1) * PAGE_SIZE));
  $("theme-btn2").addEventListener("click", () => $("theme-btn").click());
  const keys = [
    ["/", t("keys.focus-ref", "Focus the ref filter")], ["j / k", t("keys.next-prev", "Next / previous violation")], ["Enter or s", t("keys.select", "Select the violation in KiCad and zoom")],
    ["l", t("keys.lint", "Lint now")], ["p", t("keys.pause", "Pause or resume agents")], ["1 - 9", t("keys.tabs", "Flow, Assembly, Detail, Action log, History, Controls, Agents, AI chat, Plan")], ["0", t("keys.hand", "Hand placement")],
    ["a", t("keys.logins", "Active logins")], ["?", t("keys.this-list", "This list")], ["Esc", t("keys.close", "Close a dialog")],
  ];
  $("help-list").append(...keys.flatMap(([k, d]) => [el("dt", { text: k }), el("dd", { text: d })]));
  $("flow-open").addEventListener("click", () => setTab("flow", true));
  $("help-btn").addEventListener("click", () => $("help-dlg").showModal());
  $("logins-btn").addEventListener("click", openLogins);
  $("logins-close").addEventListener("click", () => $("logins-dlg").close());
  $("link-make").addEventListener("click", makeLink);
  $("link-copy").addEventListener("click", () => copyText($("link-url").value));
  $("settings-btn").addEventListener("click", () => openSettings());
  $("settings-close").addEventListener("click", () => $("settings-dlg").close());
  $("help-close").addEventListener("click", () => $("help-dlg").close());
  const tabs = $("tabs");
  tabs.addEventListener("click", (e) => {
    const tab = e.target.closest("[role=tab]");
    if (tab) setTab(tab.id.slice(4));
  });
  tabs.addEventListener("keydown", (e) => {
    const at = TABS.indexOf(S.tab);
    const next = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: TABS.length - 1 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    setTab(TABS[(next + TABS.length) % TABS.length], true);
  });
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || document.querySelector("dialog[open]")) return;
    if (/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || "")) return;
    const k = e.key;
    if (k === "/") $("l-ref").focus();
    else if (k === "j") selectRow(S.selected + 1);
    else if (k === "k") selectRow(S.selected - 1);
    else if (k === "s") currentToKicad();
    else if (k === "l") C.lint.click();
    else if (k === "p") (info()?.agents?.paused ? $("b-resume") : $("b-pause")).click();
    else if (k === "?") $("help-dlg").showModal();
    else if (k === "a") openLogins();
    else if (/^[1-9]$/.test(k)) setTab(DIGIT_TABS[Number(k) - 1]);
    else if (k === "0") setTab("hand");
    else return;
    e.preventDefault();
  });
  document.addEventListener("visibilitychange", () => {
    if (sid()) api.visibility(!document.hidden, sid(), WINDOW_ID).catch(() => {});
  });
  // a ping while visible: the daemon forgets a window that stops pinging (closed without a "hidden")
  setInterval(() => {
    if (sid() && !document.hidden) api.visibility(true, sid(), WINDOW_ID).catch(() => {});
  }, 30000);
}

/** Called by app.js with the bootstrap document when the daemon accepted the login. */
export async function start(boot, { fetchImpl } = {}) {
  S.csrf = boot.csrf;
  S.login = boot.login ?? null;
  S.launch = boot.launch ?? "browser";
  if (fetchImpl) api = createApi({ fetchImpl, getCsrf: () => S.csrf });
  initPending({ api: () => api, sid, info, act, toast, changed: async () => { await loadState(); renderAll(); await renderAgents(); } });
  for (const s of boot.sessions) S.model.infos[s.session] = s;
  S.model.active = sessionFromSearch(location.search) ?? boot.active ?? Object.keys(S.model.infos).sort().at(-1) ?? null;
  if (!S.model.infos[S.model.active]) S.model.active = boot.active ?? null;
  try {
    $("l-auto").checked = localStorage.getItem(FOLLOW_KEY) === "1";
    S.name = localStorage.getItem(NAME_KEY) || "";
  } catch { /* ignore */ }
  document.documentElement.dataset.live = "1";
  $("topbar").hidden = true;
  $("drop").hidden = true;
  $("live").hidden = false;
  buildControls();
  buildChat();
  initTools({
    api,
    sid,
    name: () => S.name,
    setName: (n) => {
      S.name = n;
      try {
        localStorage.setItem(NAME_KEY, n);
      } catch { /* storage may be disabled */ }
    },
    toast,
    errorText,
    copyText,
    refresh: () => schedule("flow", "state"),
  });
  initSignoff({
    api: () => api,
    sid,
    name: () => S.name,
    setName: (n) => {
      S.name = n;
      try {
        localStorage.setItem(NAME_KEY, n);
      } catch { /* storage may be disabled */ }
    },
    toast,
    refresh: () => schedule("flow", "state"),
  });
  initHand({ api, sid, info, toast, setTab, tree: { mountTree, fetchTree }, checkText });
  onHandIndex(() => {
    if (S.tab === "asm") renderAsm();
  });
  initVariants({ api: () => api, sid, info, toast, meta: () => S.meta });
  initPlaceMap({ api: () => api, sid, hash: () => info()?.state_hash || "", toast, redraw: () => renderHits() });
  initPlan({ api, sid, info, toast, act, guarded, setTab, selection: () => S.model.selection });
  initFacts({
    api: () => api,
    sid,
    name: () => S.name,
    setName: (n) => {
      S.name = n;
      try {
        localStorage.setItem(NAME_KEY, n);
      } catch { /* storage may be disabled */ }
    },
    toast,
    errorText,
    redraw: () => renderFlow(),
  });
  initWhy({ api, sid, guarded, redrawLog: renderLog, openReview: () => openTool("review_all") });
  initCapture({
    api: () => api,
    sid,
    name: () => S.name,
    setName: (n) => {
      S.name = n;
      try {
        localStorage.setItem(NAME_KEY, n);
      } catch { /* storage may be disabled */ }
    },
    toast,
    errorText,
    openAllow,
    refresh: () => schedule("all"),
  });
  initPreview({
    api: () => api,
    sid,
    info,
    name: () => S.name,
    setName: (n) => {
      S.name = n;
      try {
        localStorage.setItem(NAME_KEY, n);
      } catch { /* storage may be disabled */ }
    },
    toast,
    errorText,
    redraw: () => renderHits(),
    report: () => S.reportMeta,
    refresh: async () => {
      A.loadedAt = 0;
      schedule("all");
      if (asmActive()) await loadAssembly(true);
      renderAsm();
    },
  });
  renderHead();
  wire();
  const fromHash = location.hash.slice(1);
  setTab(TABS.includes(fromHash) ? fromHash : "detail");
  S.events = openEvents({
    onEvent,
    onState: (s) => setStream(s),
    onResync: () => schedule("all"),
  });
  await refreshAll();
  if (sid()) api.visibility(!document.hidden, sid(), WINDOW_ID).catch(() => {});
}
