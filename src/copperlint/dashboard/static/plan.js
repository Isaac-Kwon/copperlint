// The Plan tab (read only): the plan and its parts as one tree, and the parts in no group. DOM code only; rows,
// filtering, grouping and picking live in pure.js. `mountTree` is the tree on its own, for other panes too.
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import {
  errorText, planAncestors, planCounts, planGroupParts, planMatch, planPick, planPool, planRowId, planSelectionText,
  planTreeRows,
} from "./pure.js";

const originText = (o) => ({
  planner: t("plan.origin.planner", "AI planner"), proposer: t("plan.origin.proposer", "proposer"),
  person: t("plan.origin.person", "person"), fill: t("plan.origin.fill", "fill"),
})[o] ?? o;

const statusText = (s) => ({
  todo: t("asm.status.todo", "todo"), staged: t("asm.status.staged", "staged"), placed: t("asm.status.placed", "placed"), skipped: t("asm.status.skipped", "skipped"),
})[s] ?? s;

/** A plan-check code (`big_leaf`, `misplaced:2`, `cut>in`) as text. */
export function checkText(code) {
  const [name, n] = String(code).split(":");
  const text = ({
    wide_root: t("plan.check.wide-root", "wide top group"), big_leaf: t("plan.check.big-leaf", "big group"),
    big_block: t("plan.check.big-block", "big block"), over_region: t("plan.check.over-region", "larger than its region"),
    lone: t("plan.check.lone", "single part"), deep: t("plan.check.deep", "nested deep"),
    "cut>in": t("plan.check.cut-in", "more nets cut than kept inside"), apart: t("plan.check.apart", "parts placed apart"),
    misplaced: t("plan.check.misplaced", "parts that fit another group"),
  })[name] ?? name;
  return n ? `${text} (${n})` : text;
}

const span = (cls, text, extra = {}) => (text === undefined || text === null || text === "" ? null : el("span", { class: cls, text, ...extra }));

function groupCells(row) {
  const codes = row.check ?? [];
  const texts = codes.map(checkText).join(", ");
  const warnings = codes.length === 1 ? t("plan.tree.warning-one", "1 warning: {codes}", { codes: texts }) : t("plan.tree.warnings", "{n} warnings: {codes}", { n: codes.length, codes: texts });
  const details = Object.entries(row.check_items ?? {}).map(([code, items]) => `${checkText(code)}: ${items.join("; ")}`).join(" | ");
  return [
    span(`plan-badge origin-${row.origin}`, row.origin ? originText(row.origin) : ""),
    span("plan-id", row.id),
    span("plan-label", row.label),
    span("plan-meta", row.kind),
    span("plan-meta", row.domain),
    span(row.region ? "plan-meta" : "plan-meta inherited", row.region ?? row.region_eff),
    span("plan-meta", t("plan.tree.parts", "{own}/{total} parts", { own: row.own ?? 0, total: row.total ?? row.own ?? 0 })),
    span(`asm-status ${row.status}`, row.status ? statusText(row.status) : ""),
    codes.length ? span("plan-warn", warnings) : null,
    row.expanded && details ? span("plan-detail", details) : null,
  ];
}

function partCells(row, sheetName) {
  const tie = row.reason || (row.via ? t("plan.tree.via", "{tie} via {via}", { tie: row.tie ?? "", via: row.via }) : row.tie);
  const why = typeof row.ok === "string"
    ? t("plan.tree.on-purpose-why", "left out on purpose: {reason}", { reason: row.ok })
    : t("plan.tree.on-purpose", "left out on purpose");
  return [
    span("plan-id", row.ref),
    span("plan-label", row.value),
    span("plan-meta", row.fp),
    span("plan-meta", row.sheet ? sheetName(row.sheet) : ""),
    span("plan-meta", tie),
    row.seed ? span("plan-mark", t("plan.tree.seed", "seed")) : null,
    row.held ? span("plan-mark", t("plan.tree.held", "held")) : null,
    row.locked ? span("plan-mark", t("plan.tree.locked", "locked")) : null,
    row.ok ? span("plan-mark ok", why) : null,
  ];
}

/** Keys of the window that must not fire while the focus is in a tree. */
const WINDOW_KEYS = /^[jkslpa?/0-9]$/;

/**
 * A tree of plan rows in `container`. `opts`: idPrefix, label, rows() (never fetched here), columns, showParts,
 * collapsed (a Set the caller owns), filter(row), reveal() (true: show kept rows even in closed groups), pickable,
 * onPick(picks, {additive}), onRowClick(row, event), onRowActivate(row), onKey(event, row) (first; true = handled),
 * sheetName(id). `opts` is read again at every update().
 */
export function mountTree(container, opts) {
  let picked = new Set();
  let anchor = null;
  let focusId = null;
  let items = [];
  const rowOf = new Map(); // element -> visible row
  const nodeOf = new Map(); // row id -> element

  container.setAttribute("role", "tree");
  container.setAttribute("aria-multiselectable", "true");
  container.setAttribute("aria-label", opts.label ?? "");

  const sheetName = (id) => opts.sheetName?.(id) ?? id;
  const split = () => {
    const out = { clusters: [], parts: [] };
    for (const r of opts.rows()) {
      const id = planRowId(r);
      if (!picked.has(id)) continue;
      if (r.t === "c") out.clusters.push(id);
      else if (r.t === "p") out.parts.push(id);
    }
    return out;
  };

  function rowNode(row) {
    const kind = row.t === "c" ? "c" : row.t === "p" ? "p" : "h";
    const node = el("div", {
      class: `plan-row plan-${kind}${picked.has(row.rid) ? " picked" : ""}${row.ok ? " dim" : ""}`,
      role: "treeitem", id: `${opts.idPrefix}-${kind}-${row.rid}`, tabindex: row.rid === focusId ? 0 : -1,
      "aria-level": row.level, "aria-setsize": row.setsize, "aria-posinset": row.posinset,
      "aria-selected": String(picked.has(row.rid)), "aria-expanded": row.expandable ? String(row.expanded) : null,
    });
    node.style.paddingLeft = `${(row.level - 1) * 14 + 2}px`;
    node.append(el("span", { class: "plan-toggle", "data-toggle": row.expandable, "aria-hidden": "true", text: row.expandable ? (row.expanded ? "-" : "+") : "" }));
    const cells = row.t === "c" ? groupCells(row) : row.t === "p" ? partCells(row, sheetName) : [span("plan-label", row.label), span("plan-meta", `(${row.n})`)];
    node.append(...cells.filter(Boolean));
    for (const col of opts.columns ?? []) {
      if (row.t === "h" || (row.t === "p" && !col.parts)) continue;
      node.append(el("span", { class: "plan-col", "data-col": col.id, title: col.header }, col.cell(row)));
    }
    return node;
  }

  function update() {
    const active = document.activeElement;
    const hadFocus = !!active && container.contains(active);
    items = planTreeRows(opts.rows(), {
      collapsed: opts.reveal?.() ? new Set() : opts.collapsed, showParts: opts.showParts !== false, filter: opts.filter,
    });
    if (!items.some((r) => r.rid === focusId)) focusId = items[0]?.rid ?? null;
    rowOf.clear();
    nodeOf.clear();
    const nodes = items.map((row) => {
      const node = rowNode(row);
      rowOf.set(node, row);
      nodeOf.set(row.rid, node);
      return node;
    });
    clear(container).append(...nodes);
    if (hadFocus) nodeOf.get(focusId)?.focus();
  }

  function focus(id) {
    if (!nodeOf.has(id)) return;
    nodeOf.get(focusId)?.setAttribute("tabindex", "-1");
    focusId = id;
    nodeOf.get(id).setAttribute("tabindex", "0");
    nodeOf.get(id).focus();
  }

  const changed = (additive) => {
    update();
    opts.onPick?.(split(), { additive });
  };

  function pick(row, mods) {
    if (!opts.pickable || row.t === "h") return;
    const visible = items.filter((r) => r.t !== "h").map((r) => r.rid);
    ({ picks: picked, anchor } = planPick(picked, row.rid, mods, visible, anchor));
    changed(!!mods.ctrl);
  }

  function setOpen(row, open) {
    if (open) opts.collapsed.delete(row.rid);
    else opts.collapsed.add(row.rid);
    update();
  }

  /** The row an event happened in, and what was hit inside it. */
  function hit(event) {
    let toggle = false;
    let control = false;
    for (let n = event.target; n && n !== container; n = n.parentNode) {
      const row = rowOf.get(n);
      if (row) return { row, toggle, control };
      if (n.getAttribute?.("data-toggle") === "") toggle = true;
      if (/^(BUTTON|INPUT|SELECT|TEXTAREA|A)$/.test(n.tagName ?? "")) control = true;
    }
    return null;
  }

  function onClick(event) {
    const h = hit(event);
    if (!h || h.control) return;
    focus(h.row.rid);
    if (h.toggle || h.row.t === "h") {
      if (h.row.expandable) setOpen(h.row, !h.row.expanded);
      return;
    }
    pick(h.row, { shift: event.shiftKey, ctrl: event.ctrlKey || event.metaKey });
    opts.onRowClick?.(h.row, event);
  }

  function onDblClick(event) {
    const h = hit(event);
    if (h && !h.control && !h.toggle && h.row.t !== "h") opts.onRowActivate?.(h.row);
  }

  function onKeyDown(event) {
    const h = hit(event);
    if (!h || h.control) return;
    const at = items.findIndex((r) => r.rid === h.row.rid);
    if (at < 0) return;
    const row = items[at];
    const done = () => {
      event.preventDefault();
      event.stopPropagation();
    };
    if (opts.onKey?.(event, row)) {
      done();
      return;
    }
    const ctrl = event.ctrlKey || event.metaKey;
    const go = (to) => {
      const next = items[Math.max(0, Math.min(items.length - 1, to))];
      focus(next.rid);
      if (event.shiftKey && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
        anchor ??= row.rid;
        pick(next, { shift: true });
      }
    };
    switch (event.key) {
      case "ArrowUp": go(at - 1); break;
      case "ArrowDown": go(at + 1); break;
      case "Home": go(0); break;
      case "End": go(items.length - 1); break;
      case "ArrowRight":
        if (row.expandable && !row.expanded) setOpen(row, true);
        else if (row.expanded) go(at + 1);
        break;
      case "ArrowLeft":
        if (row.expanded && !opts.reveal?.()) setOpen(row, false);
        else if (row.pid !== null) focus(row.pid);
        break;
      case "*":
        for (const r of items) if (r.pid === row.pid && r.expandable) opts.collapsed.delete(r.rid);
        update();
        break;
      case " ":
        pick(row, { shift: event.shiftKey, ctrl });
        break;
      case "Enter":
        if (row.t !== "h") opts.onRowActivate?.(row);
        else if (row.expandable) setOpen(row, !row.expanded);
        break;
      case "Escape":
        picked = new Set();
        changed(false);
        break;
      default:
        if (ctrl && !event.altKey && event.key.toLowerCase() === "a") {
          if (opts.pickable) {
            picked = new Set(items.filter((r) => r.t === "p").map((r) => r.rid));
            changed(false);
          }
          break;
        }
        if (!ctrl && !event.altKey && WINDOW_KEYS.test(event.key)) event.stopPropagation();
        return;
    }
    done();
  }

  const handlers = [["click", onClick], ["dblclick", onDblClick], ["keydown", onKeyDown]];
  for (const [type, fn] of handlers) container.addEventListener(type, fn);
  update();
  return {
    update,
    focus,
    picks: split,
    setPicks(picks) {
      picked = new Set([...(picks?.clusters ?? []), ...(picks?.parts ?? [])]);
      anchor = null;
      update();
    },
    destroy() {
      for (const [type, fn] of handlers) container.removeEventListener(type, fn);
      clear(container);
    },
  };
}

/** Every page of the tree view: {head, rows}. An expired cursor starts again from the first page, once. */
export async function fetchTree(api, id) {
  for (let attempt = 0; ; attempt++) {
    try {
      let head = null;
      const rows = [];
      let cursor;
      do {
        const doc = await api.assembly(id, "tree", { cursor });
        const { rows: chunk, page, ...rest } = doc;
        head ??= rest;
        rows.push(...(chunk ?? []));
        cursor = page?.next_cursor;
      } while (cursor);
      return { head, rows };
    } catch (e) {
      if (e?.code !== "cursor_expired" || attempt > 0) throw e;
    }
  }
}

// ---- the tab --------------------------------------------------------------------------------------------------

const P = {
  deps: null,
  tree: null,
  pool: null,
  treeOpts: null,
  sid: null,
  head: null,
  rows: [],
  poolRows: [],
  collapsed: new Set(),
  poolCollapsed: new Set(),
  filter: "",
  poolFilter: "",
  poolBy: "sheet",
  source: "here",
  takenAt: "",
  kicadAt: "",
  open: false,
  dirty: true,
  loading: false,
  timer: null,
  loadedAt: 0,
  error: "",
  drawn: "",
};

const clock = () => new Date().toTimeString().slice(0, 8);
const sheetName = (id) => (P.head?.sheets ?? []).find((s) => s.sheet === id)?.name || id;
const boardSession = () => !!P.deps.info() && P.deps.info().mode !== "report";
const live = () => P.deps.info()?.mode === "live";

function allPicks() {
  const a = P.tree.picks();
  const b = P.pool.picks();
  return { clusters: a.clusters, parts: [...a.parts, ...b.parts] };
}

function drawBar() {
  const picks = allPicks();
  $("plan-bar-text").textContent = planSelectionText({ source: P.source, parts: picks.parts.length, groups: picks.clusters.length, at: P.takenAt });
  $("plan-clear").disabled = !picks.parts.length && !picks.clusters.length;
  $("plan-take").hidden = !live();
}

function buildPool() {
  P.poolRows = planPool(P.rows, P.head?.sheets ?? [], { by: P.poolBy, text: P.poolFilter });
}

function draw() {
  const ok = boardSession();
  $("plan-nosession").hidden = ok;
  for (const id of ["plan-bar", "plan-body"]) $(id).hidden = !ok;
  $("plan-start").hidden = !ok || !P.head || !!P.head.plan_hash;
  $("plan-msg").textContent = P.error || (ok && !P.head ? t("plan.msg.loading", "Loading...") : "");
  $("plan-counts").textContent = planCounts(P.head);
  buildPool();
  P.tree.update();
  P.pool.update();
  $("plan-tree-empty").hidden = !P.head || P.rows.some((r) => r.t === "c");
  $("plan-pool-empty").hidden = !P.head || P.poolRows.length > 0;
  drawBar();
}

function reset(id) {
  Object.assign(P, { sid: id, head: null, rows: [], poolRows: [], source: "here", takenAt: "", kicadAt: "", dirty: true, loadedAt: 0, error: "" });
  P.collapsed.clear();
  P.poolCollapsed.clear();
  P.tree.setPicks(null);
  P.pool.setPicks(null);
}

/** Read the tree when it is out of date: one read at a time, at most one per 500 ms, only with the tab open. */
async function load() {
  if (!P.dirty || P.loading || P.timer !== null || !P.open || !boardSession()) return;
  const wait = 500 - (Date.now() - P.loadedAt);
  if (wait > 0) {
    P.timer = setTimeout(() => {
      P.timer = null;
      load();
    }, wait);
    return;
  }
  const id = P.sid;
  P.loading = true;
  P.dirty = false;
  try {
    const doc = await fetchTree(P.deps.api, id);
    if (id === P.sid) Object.assign(P, { head: doc.head, rows: doc.rows, error: "" });
  } catch (e) {
    if (id === P.sid) P.error = errorText(e);
    if (e?.status === 401 || e?.status === 403) await P.deps.guarded(Promise.reject(e));
  } finally {
    P.loading = false;
    P.loadedAt = Date.now();
  }
  draw();
  load(); // an event may have arrived during the read
}

/** Called by the window after a tab change and after every redraw; cheap when nothing changed. */
export function renderPlan() {
  if (!P.deps) return;
  if ($("p-plan").hidden) {
    P.open = false;
    return;
  }
  const id = P.deps.sid();
  if (id !== P.sid) reset(id);
  if (!P.open) P.dirty = true;
  P.open = true;
  const sig = `${id} ${P.deps.info()?.mode ?? ""}`;
  if (sig !== P.drawn) {
    P.drawn = sig;
    draw();
  }
  load();
}

export function planEvent(type, data) {
  if (!P.deps) return;
  if (type === "resync" || (type === "assembly" && data.session === P.deps.sid())) {
    P.dirty = true;
    load();
  } else if (type === "selection" && data.session === P.deps.sid() && data.origin !== "ui") {
    P.kicadAt = clock();
  }
}

/** Replace the picks with the parts selected in KiCad and open the groups that hold them. */
function takeSelection() {
  const wanted = new Set(P.deps.selection()?.ids ?? []);
  const found = P.rows.filter((r) => r.t === "p" && wanted.has(planRowId(r)));
  if (!found.length) {
    P.deps.toast(t("plan.msg.no-selection", "No part of this plan is selected in KiCad"), true);
    return;
  }
  const ids = new Set(found.map(planRowId));
  P.treeOpts.showParts = true;
  P.filter = $("plan-filter").value = "";
  P.poolFilter = $("plan-pool-filter").value = "";
  buildPool();
  for (const g of planAncestors(P.rows, ids)) P.collapsed.delete(g);
  for (const g of planAncestors(P.poolRows, ids)) P.poolCollapsed.delete(g);
  P.source = "kicad";
  P.takenAt = P.kicadAt || clock();
  P.tree.setPicks({ parts: found.filter((r) => r.in).map(planRowId) });
  P.pool.setPicks({ parts: found.filter((r) => !r.in).map(planRowId) });
  drawBar();
}

function selectRow(row) {
  if (!live()) {
    P.deps.toast(t("plan.msg.needs-live", "Selecting needs a board open live from KiCad"), true);
    return;
  }
  const ids = row.t === "p" ? [planRowId(row)] : planGroupParts(P.rows, row.rid);
  if (!ids.length) {
    P.deps.toast(t("plan.msg.no-parts", "This group has no parts to select"), true);
    return;
  }
  P.deps.act("select", () => P.deps.api.select(P.deps.sid(), { ids, refs: [], zoom: true }));
}

/** `deps`: api, sid(), info(), toast, act, guarded, setTab, selection(). Called once. */
export function initPlan(deps) {
  P.deps = deps;
  const onPick = (other) => (_picks, { additive }) => {
    if (!additive) other().setPicks(null);
    P.source = "here";
    drawBar();
  };
  const common = { pickable: true, onRowActivate: selectRow, sheetName };
  P.treeOpts = {
    ...common, idPrefix: "plan", label: t("plan.tree.label", "Plan"), rows: () => P.rows, showParts: true, collapsed: P.collapsed,
    filter: (row) => planMatch(row, P.filter, sheetName), reveal: () => P.filter.trim() !== "", onPick: onPick(() => P.pool),
  };
  P.tree = mountTree($("plan-tree"), P.treeOpts);
  P.pool = mountTree($("plan-pool"), {
    ...common, idPrefix: "pool", label: t("plan.pool.title", "Not in any group"), rows: () => P.poolRows, collapsed: P.poolCollapsed,
    reveal: () => P.poolFilter.trim() !== "", onPick: onPick(() => P.tree),
  });
  $("plan-collapse").addEventListener("click", () => {
    P.treeOpts.showParts = false;
    P.tree.update();
  });
  $("plan-expand").addEventListener("click", () => {
    P.treeOpts.showParts = true;
    P.collapsed.clear();
    P.tree.update();
  });
  $("plan-filter").addEventListener("input", (e) => {
    P.filter = e.target.value;
    P.tree.update();
  });
  $("plan-pool-filter").addEventListener("input", (e) => {
    P.poolFilter = e.target.value;
    draw();
  });
  $("plan-pool-by").addEventListener("change", (e) => {
    P.poolBy = e.target.value;
    P.poolCollapsed.clear();
    draw();
  });
  $("plan-take").addEventListener("click", takeSelection);
  $("plan-clear").addEventListener("click", () => {
    P.tree.setPicks(null);
    P.pool.setPicks(null);
    P.source = "here";
    drawBar();
  });
  $("plan-start-go").addEventListener("click", () => deps.setTab("asm", true));
  $("asm-to-plan-go").addEventListener("click", () => deps.setTab("plan", true));
}
