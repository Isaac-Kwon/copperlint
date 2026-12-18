// The Plan tab: the plan and its parts as one tree, the parts in no group, and editing by draft and Save. DOM code
// only; rows, filtering, grouping, picking and ops live in pure.js, the draft in plandraft.js. `mountTree` is the
// tree on its own, for other panes too.
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import { handColumns, handIndex, handTarget, loadHandIndex, mountPane, onHandIndex, placementColumn } from "./hand.js";
import { createPlanDraft, DRAFT_ASK_SAVE } from "./plandraft.js";
import {
  errorText, PLAN_DOMAINS, PLAN_KINDS, planAncestors, planCounts, planDissolveOps, planEditOps, planFirstRef,
  planGroupParts, planMatch, planMergeOps, planMoveOps, planNewGroupOps, planNewId, planOrderOps, placementEff, placementOps, planPick, planPool,
  planRowId, planSelectionText, planSheetSelects, planSubtree, planTreeRows, planUnassignOps, planUnmarkOps,
} from "./pure.js";
import { closeSheetMenu, drawSch, followsSelection, initSch, openSheetMenu } from "./plansch.js";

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

/** The rows being dragged, shared by every tree and the drop zones around them. */
let DRAG = null;

/** Let `node` take the dragged rows; `drop(picks)` gets them. */
export function dropZone(node, drop) {
  const off = () => {
    node.classList.remove("plan-drop");
    node.removeAttribute("aria-dropeffect");
  };
  node.addEventListener("dragover", (e) => {
    if (!DRAG) return;
    e.preventDefault();
    node.classList.add("plan-drop");
    node.setAttribute("aria-dropeffect", "move");
  });
  node.addEventListener("dragleave", off);
  node.addEventListener("drop", (e) => {
    off();
    if (!DRAG) return;
    e.preventDefault();
    const picks = DRAG;
    DRAG = null;
    drop(picks);
  });
}

/**
 * A tree of plan rows in `container`. `opts`: idPrefix, label, rows() (never fetched here), columns, showParts,
 * collapsed (a Set the caller owns), filter(row), reveal() (true: show kept rows even in closed groups), pickable,
 * onPick(picks, {additive}), onRowClick(row, event), onRowActivate(row), onKey(event, row) (first; true = handled),
 * draggable, dragPicks(row) (what a drag of this row carries), onDrop(picks, {cluster}) on a group row,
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
      draggable: opts.draggable && row.t !== "h" ? "true" : null,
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

  function onDragStart(event) {
    const h = hit(event);
    if (!opts.draggable || !h || h.row.t === "h") return;
    const { rid, t: type } = h.row;
    const alone = type === "c" ? { clusters: [rid], parts: [] } : { clusters: [], parts: [rid] };
    DRAG = opts.dragPicks?.(h.row) ?? (picked.has(rid) ? split() : alone);
    event.dataTransfer?.setData("text/plain", rid);
  }

  const dropRow = (event) => {
    const h = DRAG && opts.onDrop ? hit(event) : null;
    return h?.row.t === "c" ? h.row : null;
  };
  const unmarkDrop = () => {
    for (const node of nodeOf.values()) {
      node.classList?.remove("plan-drop");
      node.removeAttribute?.("aria-dropeffect");
    }
  };

  function onDragOver(event) {
    const row = dropRow(event);
    unmarkDrop();
    if (!row) return;
    event.preventDefault();
    nodeOf.get(row.rid).classList?.add("plan-drop");
    nodeOf.get(row.rid).setAttribute("aria-dropeffect", "move");
  }

  function onDrop(event) {
    const row = dropRow(event);
    unmarkDrop();
    if (!row) return;
    event.preventDefault();
    const picks = DRAG;
    DRAG = null;
    opts.onDrop(picks, { cluster: row.rid });
  }

  const onDragEnd = () => {
    DRAG = null;
    unmarkDrop();
  };

  const handlers = [
    ["click", onClick], ["dblclick", onDblClick], ["keydown", onKeyDown], ["dragstart", onDragStart],
    ["dragover", onDragOver], ["drop", onDrop], ["dragend", onDragEnd],
  ];
  for (const [type, fn] of handlers) container.addEventListener(type, fn);
  update();
  return {
    update,
    focus,
    focused: () => focusId,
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
  draft: null,
  note: "",
  busy: false,
  placing: false,
  hand: null,
  handCid: null,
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
  $("plan-actions").hidden = !P.head?.plan_hash;
  const one = picks.clusters.length === 1 && !picks.parts.length;
  const any = picks.parts.length > 0 || picks.clusters.length > 0;
  const off = {
    "plan-new": !any, "plan-move": !any, "plan-edit": !one, "plan-merge": !one, "plan-dissolve": !one, "plan-up": !one,
    "plan-down": !one, "plan-to-pool": !picks.parts.length, "plan-mark": !picks.parts.length, "plan-unmark": !picks.parts.length,
  };
  for (const [id, disabled] of Object.entries(off)) $(id).disabled = disabled;
}

function drawDraft() {
  const d = P.draft;
  $("tab-plan").textContent = d?.stored() ? `${t("tabs.plan", "Plan")} •` : t("tabs.plan", "Plan");
  const show = boardSession() && !!d && (d.canUndo() || d.canRedo());
  $("plan-draftbar").hidden = !show;
  if (!show) return;
  const n = d.opCount();
  const held = d.held().length;
  const by = d.reviewLost();
  $("plan-draft-text").textContent = [
    n === 1 ? t("plan.draft.one", "1 unsaved edit") : t("plan.draft.count", "{n} unsaved edits", { n }),
    by ? t("plan.draft.review", "Saving drops the review by {by}.", { by }) : "",
    held ? t("plan.draft.held", "Steps that do not apply to the plan as it is now: {n}. Resolve or undo them to save.", { n: held }) : "",
    n > DRAFT_ASK_SAVE ? t("plan.draft.long", "The draft is long: save it before going on.") : "",
  ].filter(Boolean).join(" ");
  $("plan-undo").disabled = !d.canUndo();
  $("plan-redo").disabled = !d.canRedo();
  $("plan-save").disabled = !n || held > 0;
  $("plan-discard").disabled = !n && !d.canRedo();
  $("plan-conflicts").hidden = !held;
}

function buildPool() {
  P.poolRows = planPool(P.rows, P.head?.sheets ?? [], { by: P.poolBy, text: P.poolFilter });
}

function draw() {
  const ok = boardSession();
  $("plan-nosession").hidden = ok;
  for (const id of ["plan-bar", "plan-body"]) $(id).hidden = !ok;
  $("plan-start").hidden = !ok || !P.head || !!P.head.plan_hash;
  $("plan-replace").hidden = !P.head?.plan_hash;
  $("plan-msg").textContent = P.error || (ok && !P.head ? t("plan.msg.loading", "Loading...") : P.note);
  $("plan-counts").textContent = planCounts(P.head);
  buildPool();
  P.tree.update();
  P.pool.update();
  $("plan-tree-empty").hidden = !P.head || P.rows.some((r) => r.t === "c");
  $("plan-pool-empty").hidden = !P.head || P.poolRows.length > 0;
  drawBar();
  drawDraft();
  drawSch();
}

/** Show what the draft shows: the stored tree, or the dry run of the edits on it. */
function sync() {
  const view = P.draft?.view();
  Object.assign(P, { head: view?.head ?? null, rows: view?.rows ?? [] });
  draw();
}

const draftKey = (id) => `copperlint-plan-draft:${id}`;

function draftStore(id) {
  return {
    load() {
      try {
        return JSON.parse(globalThis.sessionStorage.getItem(draftKey(id)));
      } catch {
        return null;
      }
    },
    save(d) {
      try {
        if (d && (d.steps.length || d.undone.length)) globalThis.sessionStorage.setItem(draftKey(id), JSON.stringify(d));
        else globalThis.sessionStorage.removeItem(draftKey(id));
      } catch {
        // no storage or no room: the draft lives as long as the page
      }
    },
  };
}

function newDraft(id) {
  const draft = createPlanDraft({
    send: (body) => P.deps.api.assemblyPlan(id, body),
    readTree: () => fetchTree(P.deps.api, id),
    store: draftStore(id),
    resolve: (items) => (draft === P.draft ? askStale(items) : Promise.resolve(null)),
    onChange: () => {
      if (draft === P.draft) sync();
    },
  });
  return draft;
}

function reset(id) {
  if (P.draft?.dirty()) askKeep(P.sid);
  Object.assign(P, { sid: id, head: null, rows: [], poolRows: [], source: "here", takenAt: "", kicadAt: "", dirty: true, loadedAt: 0, error: "", note: "" });
  P.draft = id ? newDraft(id) : null;
  P.collapsed.clear();
  P.poolCollapsed.clear();
  P.handCid = null;
  P.hand?.open(null);
  P.tree.setPicks(null);
  P.pool.setPicks(null);
  closeSheetMenu();
  drawDraft();
}

/** Read the tree when it is out of date: one read at a time, at most one per 500 ms, only with the tab open. */
async function load() {
  if (!P.dirty || P.loading || P.timer !== null || !P.open || !P.draft || !boardSession()) return;
  const wait = 500 - (Date.now() - P.loadedAt);
  if (wait > 0) {
    P.timer = setTimeout(() => {
      P.timer = null;
      load();
    }, wait);
    return;
  }
  const draft = P.draft;
  P.loading = true;
  P.dirty = false;
  try {
    P.error = "";
    await draft.refresh();
  } catch (e) {
    if (draft === P.draft) P.error = errorText(e);
    if (e?.status === 401 || e?.status === 403) await P.deps.guarded(Promise.reject(e));
  } finally {
    P.loading = false;
    P.loadedAt = Date.now();
  }
  if (draft === P.draft) sync();
  load(); // an event may have arrived during the read
}

/** Called by the window after a tab change and after every redraw; cheap when nothing changed. */
export function renderPlan() {
  if (!P.deps) return;
  const id = P.deps.sid();
  if (id !== P.sid) reset(id);
  if ($("p-plan").hidden) {
    P.open = false;
    return;
  }
  if (!P.open) P.dirty = true;
  P.open = true;
  const sig = `${id} ${P.deps.info()?.mode ?? ""} ${P.deps.info()?.kicad?.schematic_open}`;
  if (sig !== P.drawn) {
    P.drawn = sig;
    draw();
  }
  load();
}

export function planEvent(type, data) {
  if (!P.deps) return;
  if (P.placing && P.deps && data?.session === P.deps.sid() && ["state", "txn", "assembly", "user_changes"].includes(type)) P.hand?.refresh();
  if (type === "resync" || (type === "assembly" && data.session === P.deps.sid())) {
    P.dirty = true;
    load();
  } else if (type === "selection" && data.session === P.deps.sid() && data.origin !== "ui") {
    P.kicadAt = clock();
    if (followsSelection(data)) pickFromKiCad(data.ids ?? []);
  } else if (type === "connection" && data.session === P.deps.sid()) {
    drawSch();
  }
}

// ---- dialogs ----------------------------------------------------------------------------------------------------

/**
 * A modal form. `submit()` gives an error text to keep it open, or nothing to close it. Resolves true when
 * submitted, false when dismissed. `armed`: the button asks once more.
 */
function dialog(id, title, body, { ok, submit = async () => null, armed = false, cancel } = {}) {
  document.getElementById(id)?.remove();
  const error = el("p", { class: "finding warning", role: "alert" });
  const go = el("button", { type: "submit", text: ok });
  const no = el("button", { type: "button", text: cancel ?? t("plan.dlg.cancel", "Cancel") });
  const form = el("form", {}, el("h3", { id: `${id}-title`, text: title }), ...body, error, el("div", { class: "row-actions" }, go, no));
  const dlg = el("dialog", { id, class: "plan-dlg", "aria-labelledby": `${id}-title` }, form);
  document.body.append(dlg);
  return new Promise((resolve) => {
    let done = false;
    let sure = !armed;
    const end = (value) => {
      if (done) return;
      done = true;
      dlg.close();
      dlg.remove();
      resolve(value);
    };
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!sure) {
        sure = true;
        go.textContent = t("common.confirm", "Confirm: {label}", { label: ok });
        return;
      }
      go.disabled = true;
      const text = await submit();
      go.disabled = false;
      if (text) error.textContent = text;
      else end(true);
    });
    no.addEventListener("click", () => end(false));
    dlg.addEventListener("close", () => end(false));
    dlg.showModal();
  });
}

const field = (label, control) => el("label", { class: "col" }, label, control);
const check = (id, label, on) => {
  const box = el("input", { type: "checkbox", id });
  box.checked = on;
  return { input: box, node: el("label", { class: "chk" }, box, ` ${label}`) };
};
function choose(id, options, value) {
  const node = el("select", { id }, ...options.map(([v, text]) => el("option", { value: v, text })));
  node.value = value ?? "";
  return node;
}
function input(id, value = "", extra = {}) {
  const node = el("input", { id, type: "text", autocomplete: "off", ...extra });
  node.value = value;
  return node;
}
const groupRows = () => P.rows.filter((r) => r.t === "c");
const groupName = (r) => (r.label ? `${r.id} (${r.label})` : r.id);
const groupOptions = (none, without = new Set()) => [["", none], ...groupRows().filter((r) => !without.has(r.id)).map((r) => [r.id, groupName(r)])];
const kindOptions = () => PLAN_KINDS.map((k) => [k, k]);
const domainOptions = () => [["", t("plan.dlg.none", "none")], ...PLAN_DOMAINS.map((k) => [k, k])];

// ---- gestures ---------------------------------------------------------------------------------------------------

const errorOf = (res) => {
  if (!res?.error) return null;
  if (res.code === "draft_full") return t("plan.msg.full", "The draft is full: save it first.");
  if (res.code === "draft_held") return t("plan.msg.held", "Some steps do not apply: resolve or undo them first.");
  return res.error;
};

function say(text) {
  P.note = text ?? "";
  $("plan-msg").textContent = P.note;
}

/** Run a draft call. Gives the error text of a failure (also shown), else null. */
async function run(call) {
  try {
    const text = errorOf(await call());
    say(text);
    return text;
  } catch (e) {
    say(errorText(e));
    return errorText(e);
  }
}

/** One draft step. `make(rows)` gives its ops on the tree as it is when its turn comes. */
const step = (label, make) => run(() => P.draft.gesture((rows) => ({ label, ops: make(rows) })));

const counted = (picks) => planSelectionText({ source: "here", parts: picks.parts.length, groups: picks.clusters.length });

/** The picks, or the row a key was pressed on when it is not one of them. */
function picksFor(row) {
  const picks = allPicks();
  if (!row || row.t === "h") return picks;
  const id = planRowId(row);
  if (picks.parts.includes(id) || picks.clusters.includes(id)) return picks;
  return row.t === "c" ? { clusters: [id], parts: [] } : { clusters: [], parts: [id] };
}

function move(picks, to) {
  const label = to === null
    ? t("plan.draft.to-top", "Move to the pool or the top level: {what}", { what: counted(picks) })
    : t("plan.draft.move", "Move into {group}: {what}", { group: to, what: counted(picks) });
  return step(label, (rows) => planMoveOps(rows, picks, to));
}

function newGroup(picks) {
  if (!P.head?.plan_hash || (!picks.parts.length && !picks.clusters.length)) return;
  const focused = P.tree.focused();
  const parent = groupRows().some((r) => r.id === focused) && !picks.clusters.includes(focused) ? focused : "";
  const first = planFirstRef(P.rows, picks);
  const label = input("plan-new-label", "", { maxlength: 60 });
  const id = input("plan-new-id", "", { maxlength: 48, placeholder: planNewId(P.rows, "", first) });
  label.addEventListener("input", () => {
    id.placeholder = planNewId(P.rows, label.value, first);
  });
  const kind = choose("plan-new-kind", kindOptions(), "block");
  const domain = choose("plan-new-domain", domainOptions());
  const without = new Set(picks.clusters.flatMap((c) => [...planSubtree(P.rows, c)]));
  const under = choose("plan-new-parent", groupOptions(t("plan.dlg.top", "top level"), without), without.has(parent) ? "" : parent);
  dialog("plan-new-dlg", t("plan.dlg.new", "New group"), [
    el("p", { class: "muted", text: counted(picks) }),
    field(t("plan.dlg.label", "Label"), label), field(t("plan.dlg.id", "Id"), id), field(t("plan.dlg.kind", "Kind"), kind),
    field(t("plan.dlg.domain", "Domain"), domain), field(t("plan.dlg.parent", "Under"), under),
  ], {
    ok: t("plan.dlg.create", "Create"),
    submit: () => {
      const gid = id.value.trim() || id.placeholder;
      return step(t("plan.draft.new", "New group {group}", { group: gid }), (rows) => planNewGroupOps(rows, {
        id: gid, label: label.value.trim(), kind: kind.value, domain: domain.value || null, parent: under.value || null,
      }, picks));
    },
  });
}

function moveDialog(picks) {
  if (!P.head?.plan_hash || (!picks.parts.length && !picks.clusters.length)) return;
  const without = new Set(picks.clusters.flatMap((c) => [...planSubtree(P.rows, c)]));
  const to = choose("plan-move-to", groupOptions(t("plan.dlg.pool-or-top", "the pool (parts), the top level (groups)"), without));
  dialog("plan-move-dlg", t("plan.dlg.move", "Move to..."), [el("p", { class: "muted", text: counted(picks) }), field(t("plan.dlg.target", "Target"), to)], {
    ok: t("plan.dlg.move-go", "Move"),
    submit: () => move(picks, to.value || null),
  });
}

async function editDialog(id) {
  const row = groupRows().find((r) => r.id === id);
  if (!row) return;
  let regions = [];
  try {
    const doc = await P.deps.api.assemblyShapes(P.sid, null);
    regions = (doc.shapes ?? []).filter((s) => s.kind === "region").map((s) => s.id);
  } catch {
    // without the region list the current one stays
  }
  if (row.region) regions.push(row.region);
  const label = input("plan-edit-label", row.label ?? "", { maxlength: 60 });
  const kind = choose("plan-edit-kind", kindOptions(), row.kind);
  const domain = choose("plan-edit-domain", domainOptions(), row.domain);
  const region = choose("plan-edit-region", [["", t("plan.dlg.none", "none")], ...[...new Set(regions)].map((r) => [r, r])], row.region);
  const slack = input("plan-edit-slack", row.slack_mm ?? "", { type: "number", min: 0, max: 50, step: 0.1 });
  const note = input("plan-edit-note", "", { maxlength: 200, placeholder: t("plan.dlg.note-keep", "empty: keep the note") });
  dialog("plan-edit-dlg", t("plan.dlg.edit", "Edit {group}", { group: id }), [
    field(t("plan.dlg.label", "Label"), label), field(t("plan.dlg.kind", "Kind"), kind), field(t("plan.dlg.domain", "Domain"), domain),
    field(t("plan.dlg.region", "Region"), region), field(t("plan.dlg.slack", "Slack in mm (empty: the plan default)"), slack),
    field(t("plan.dlg.note", "Note"), note),
  ], {
    ok: t("plan.dlg.apply", "Apply"),
    submit: () => step(t("plan.draft.edit", "Edit {group}", { group: id }), (rows) => {
      const now = rows.find((r) => r.t === "c" && r.id === id);
      return now ? planEditOps(now, {
        label: label.value.trim(), kind: kind.value, domain: domain.value || null, region: region.value || null,
        slack_mm: slack.value === "" ? null : Number(slack.value), note: note.value.trim(),
      }) : [];
    }),
  });
}

function mergeDialog(id) {
  if (!groupRows().some((r) => r.id === id)) return;
  const none = t("plan.dlg.choose", "choose a group");
  const into = choose("plan-merge-into", groupOptions(none, planSubtree(P.rows, id)));
  dialog("plan-merge-dlg", t("plan.dlg.merge", "Merge {group} into...", { group: id }), [field(t("plan.dlg.target", "Target"), into)], {
    ok: t("plan.dlg.merge-go", "Merge"),
    submit: async () => (into.value
      ? step(t("plan.draft.merge", "Merge {group} into {target}", { group: id, target: into.value }), () => planMergeOps(id, into.value))
      : none),
  });
}

function dissolveDialog(id) {
  if (!groupRows().some((r) => r.id === id)) return;
  const to = choose("plan-dissolve-to", [["parent", t("plan.dlg.to-parent", "to the group above")], ["loose", t("plan.dlg.to-pool", "to the pool")]], "parent");
  dialog("plan-dissolve-dlg", t("plan.dlg.dissolve", "Dissolve {group}", { group: id }), [field(t("plan.dlg.members-to", "Its parts go"), to)], {
    ok: t("plan.dlg.dissolve-go", "Dissolve"),
    armed: true,
    submit: () => step(t("plan.draft.dissolve", "Dissolve {group}", { group: id }), () => planDissolveOps(id, to.value)),
  });
}

function markDialog(parts) {
  if (!P.head?.plan_hash || !parts.length) return;
  const what = counted({ parts, clusters: [] });
  const reason = input("plan-mark-reason", "", { maxlength: 200 });
  dialog("plan-mark-dlg", t("plan.dlg.mark", "Not in any group, on purpose"), [el("p", { class: "muted", text: what }), field(t("plan.dlg.reason", "Reason"), reason)], {
    ok: t("plan.dlg.apply", "Apply"),
    submit: () => step(t("plan.draft.mark", "Leave out on purpose: {what}", { what }), (rows) => planUnassignOps(rows, parts, reason.value.trim())),
  });
}

const unmark = (parts) => step(t("plan.draft.unmark", "Remove the on-purpose mark: {what}", { what: counted({ parts, clusters: [] }) }), (rows) => planUnmarkOps(rows, parts));
const toPool = (parts) => step(t("plan.draft.to-pool", "To the pool: {what}", { what: counted({ parts, clusters: [] }) }), (rows) => planMoveOps(rows, { clusters: [], parts }, null));
const reorder = (id, by) => step(t("plan.draft.order", "Reorder {group}", { group: id }), (rows) => planOrderOps(rows, id, by));

/** True when the draft was written. */
async function save() {
  let res = null;
  await run(async () => (res = await P.draft.save()));
  if (res?.n) P.deps.toast(t("plan.msg.saved", "Plan saved ({n} edits)", { n: res.n }));
  else if (res?.stale) say(t("plan.msg.stale", "The plan changed: nothing was saved. Check the draft and save again."));
  return !!res?.n;
}

async function resolveHeld() {
  const items = P.draft.steps().map((s, index) => ({ index, label: s.label, error: s.error })).filter((x) => x.error);
  const choice = await askStale(items);
  if (choice) await run(() => P.draft.drop(choice.drop));
}

/** The draft keys, in a tree or anywhere else in the tab. */
function draftKeys(event) {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || !P.draft) return false;
  const key = event.key.toLowerCase();
  if (key === "z" && !event.shiftKey) run(() => P.draft.undo());
  else if (key === "y" || (key === "z" && event.shiftKey)) run(() => P.draft.redo());
  else if (key === "s") save();
  else return false;
  return true;
}

function treeKey(event, row) {
  if (draftKeys(event)) return true;
  if (!P.head?.plan_hash || event.ctrlKey || event.metaKey) return false;
  const group = row.t === "c" ? row.id : null;
  if (event.altKey) {
    if (!group || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return false;
    reorder(group, event.key === "ArrowUp" ? -1 : 1);
    return true;
  }
  if (event.key === "n") newGroup(picksFor(row));
  else if (event.key === "m") moveDialog(picksFor(row));
  else if (event.key === "F2" && group) editDialog(group);
  else if (event.key === "Delete" && group) dissolveDialog(group);
  else if (event.key === "Delete" && row.t === "p") toPool(picksFor(row).parts);
  else return false;
  return true;
}

// ---- stale plan, session change, starts ---------------------------------------------------------------------------

/** The steps a change of the stored plan concerns. Dismissing keeps them all. */
async function askStale(items) {
  const rows = items.map((item) => {
    const choice = choose(`plan-stale-${item.index}`, [["keep", t("plan.stale.keep", "Keep")], ["drop", t("plan.stale.drop", "Drop")]], item.error ? "drop" : "keep");
    const why = item.error
      ? t("plan.stale.conflict", "Does not apply: {error}", { error: item.error })
      : t("plan.stale.changed", "Applies, but a group it concerns changed meanwhile.");
    return { item, choice, node: el("li", {}, field(item.label, choice), el("p", { class: item.error ? "finding warning" : "muted", text: why })) };
  });
  const ok = await dialog("plan-stale-dlg", t("plan.stale.title", "The plan changed while you were editing"), [el("ul", {}, ...rows.map((r) => r.node))], {
    ok: t("plan.dlg.apply", "Apply"), cancel: t("plan.stale.keep-all", "Keep all"),
  });
  return ok ? { drop: new Set(rows.filter((r) => r.choice.value === "drop").map((r) => r.item.index)) } : null;
}

async function askKeep(id) {
  const discard = await dialog("plan-keep-dlg", t("plan.draft.other-title", "Unsaved plan edits"), [
    el("p", { text: t("plan.draft.other", "The board you left has unsaved plan edits. They are kept for it unless you discard them.") }),
  ], { ok: t("plan.draft.discard", "Discard"), cancel: t("plan.draft.keep", "Keep") });
  if (discard) draftStore(id).save(null);
}

const startChoices = () => [
  ["empty", t("plan.start.empty", "Start empty")],
  ["sheets", t("plan.start.sheets", "One group per schematic sheet")],
  ["proposal", t("plan.start.proposal", "Start from the automatic proposal")],
];

function keptText(kept) {
  if (!kept) return "";
  if (kept.overridden) return t("plan.replace.overridden", "Groups of people replaced: {list}", { list: kept.overridden.join(", ") });
  return t("plan.replace.kept", "Groups of people kept: {list}. Parts no longer grouped because of them: {n}.", { list: (kept.clusters ?? []).join(", "), n: (kept.loosened ?? []).length });
}

const startBody = (start, fill, extra = {}) => ({
  start, ...(start === "sheets" ? { fill } : {}), auto_seed: true, check: true, view: "tree", ...extra,
});

/** A start writes at once. Gives an error text, or null. */
async function writeStart(body) {
  const draft = P.draft;
  try {
    const out = await P.deps.api.assemblyPlan(P.sid, body);
    await draft.setBase(out.tree);
    say([t("plan.start.done", "Plan written."), keptText(out.kept_person)].filter(Boolean).join(" "));
    return null;
  } catch (e) {
    say(errorText(e));
    P.dirty = true;
    load();
    return errorText(e);
  }
}

async function start(kind) {
  if (P.busy) return;
  P.busy = true;
  await writeStart(startBody(kind, $("plan-start-fill").checked));
  P.busy = false;
}

async function replaceDialog() {
  if (P.draft.dirty()) {
    const answer = choose("plan-first", [["save", t("plan.draft.save", "Save")], ["discard", t("plan.draft.discard", "Discard")]], "save");
    const go = await dialog("plan-first-dlg", t("plan.replace.first", "Save or discard the unsaved edits first"), [answer], { ok: t("plan.replace.continue", "Continue") });
    if (!go) return;
    if (answer.value === "discard") await P.draft.discard();
    else if (!(await save())) return;
  }
  const persons = groupRows().filter((r) => r.origin === "person").length;
  const kind = choose("plan-replace-start", startChoices(), "empty");
  const fill = check("plan-replace-fill", t("plan.start.fill", "Let copperlint form small groups inside each sheet (decaps, regulator parts)"), true);
  const keep = check("plan-keep-person", t("plan.replace.keep", "Keep the groups people made or edited ({n})", { n: persons }), true);
  const effect = el("p", { class: "muted", role: "status" });
  const hash = P.head.doc_hash;
  const request = (extra) => startBody(kind.value, fill.input.checked, { replace: true, expected_doc_hash: hash, override_person: !keep.input.checked, ...extra });
  let asked = 0;
  const preview = async () => {
    const mine = ++asked;
    fill.node.hidden = kind.value !== "sheets";
    effect.textContent = t("plan.msg.loading", "Loading...");
    try {
      const out = await P.deps.api.assemblyPlan(P.sid, request({ dry_run: true }));
      if (mine !== asked) return;
      effect.textContent = [
        t("plan.replace.effect", "Groups added: {added}, removed: {removed}, changed: {changed}.", {
          added: out.diff?.added?.length ?? 0, removed: out.diff?.removed?.length ?? 0, changed: out.diff?.changed?.length ?? 0,
        }),
        keptText(out.kept_person),
      ].filter(Boolean).join(" ");
    } catch (e) {
      if (mine === asked) effect.textContent = errorText(e);
    }
  };
  for (const node of [kind, fill.input, keep.input]) node.addEventListener("change", preview);
  preview();
  await dialog("plan-replace-dlg", t("plan.replace.title", "Replace the plan"), [field(t("plan.replace.start", "New plan"), kind), fill.node, keep.node, effect], {
    ok: t("plan.replace.go", "Replace"), armed: true, submit: () => writeStart(request()),
  });
}

/** Replace the picks with the parts of `selected` (KiCad's) and open the groups that hold them. */
function pickFromKiCad(selected) {
  const wanted = new Set(selected);
  const found = P.rows.filter((r) => r.t === "p" && wanted.has(planRowId(r)));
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

function takeSelection() {
  const selected = P.deps.selection()?.ids ?? [];
  if (!P.rows.some((r) => r.t === "p" && selected.includes(planRowId(r)))) {
    P.deps.toast(t("plan.msg.no-selection", "No part of this plan is selected in KiCad"), true);
    return;
  }
  pickFromKiCad(selected);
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
  const send = (list) => P.deps.act("select", () => P.deps.api.select(P.deps.sid(), { ids: list, refs: [], zoom: true }));
  const sheets = row.t === "c" ? planSheetSelects(P.rows, ids) : [];
  closeSheetMenu();
  if (sheets.length) openSheetMenu(ids, sheets, sheetName, send);
  else send(ids);
}

/** A button that asks once more before it runs. */
function armButton(button, fn) {
  let timer = null;
  let label = "";
  button.addEventListener("click", () => {
    if (timer === null) {
      label = button.textContent;
      button.textContent = t("common.confirm", "Confirm: {label}", { label });
      timer = setTimeout(() => {
        timer = null;
        button.textContent = label;
      }, 4000);
      return;
    }
    clearTimeout(timer);
    timer = null;
    button.textContent = label;
    fn();
  });
}

const PLACING_KEY = "copperlint-plan-placement";

const planGroupsOf = () => P.rows.filter((r) => r.t === "c").map((r) => ({ id: r.id, parent: r.parent ?? null, placement: r.placement ?? null }));

/** The editable placement column shown while the pane is off; an edit is one step of the plan draft. */
const editColumn = () => placementColumn(
  (id, value) => step(t("plan.draft.placement", "Placement of {group}", { group: id }), () => placementOps(planGroupsOf(), id, value)),
  (id) => placementEff(planGroupsOf(), id),
);

function groupOfPart(key) {
  const row = P.rows.find((r) => r.t === "p" && planRowId(r) === key);
  return row?.in ? handTarget(handIndex(), row).cid : null;
}

async function placeRowClick(row) {
  const target = row.t === "h" ? null : handTarget(handIndex(), row);
  if (!target || !P.hand) return;
  P.handCid = target.cid;
  const pane = P.hand;
  await pane.open(target.cid);
  if (target.part && P.hand === pane && P.handCid === target.cid) pane.pickPart(target.part);
}

/** Show or hide the placement pane beside the tree; the tree is updated, never mounted again. */
function setPlacing(on) {
  P.placing = on;
  try {
    sessionStorage.setItem(PLACING_KEY, on ? "1" : "0");
  } catch { /* storage may be disabled */ }
  $("plan-placement").checked = on;
  for (const id of ["plan-body", "plan-right"]) $(id).classList.toggle("placing", on);
  $("plan-phand").hidden = !on;
  P.hand?.destroy();
  P.hand = null;
  P.treeOpts.columns = on ? handColumns() : [editColumn()];
  P.treeOpts.onRowClick = on ? placeRowClick : undefined;
  if (on) {
    P.hand = mountPane($("plan-phand"), {
      idPrefix: "phand", api: P.deps.api, sid: P.deps.sid, info: P.deps.info, toast: P.deps.toast,
      groupRow: (cid) => P.rows.find((r) => r.t === "c" && r.id === cid), checkText, groupOf: groupOfPart, readOnly: true,
      onPickPart: (key) => {
        for (const g of planAncestors(P.rows, new Set([key]))) P.collapsed.delete(g);
        P.tree.setPicks({ parts: [key] });
        P.tree.focus(key);
        P.source = "here";
        drawBar();
      },
    });
    if (P.handCid) P.hand.open(P.handCid);
    loadHandIndex();
  }
  P.tree.update();
}

/** `deps`: api, sid(), info(), toast, act, guarded, setTab, selection(). Called once. */
export function initPlan(deps) {
  P.deps = deps;
  initSch({ info: deps.info });
  const onPick = (other) => (_picks, { additive }) => {
    if (!additive) other().setPicks(null);
    P.source = "here";
    drawBar();
  };
  const common = {
    pickable: true, onRowActivate: selectRow, sheetName, onKey: treeKey, draggable: true,
    dragPicks: (row) => picksFor(row),
  };
  P.treeOpts = {
    ...common, idPrefix: "plan", label: t("plan.tree.label", "Plan"), rows: () => P.rows, showParts: true, collapsed: P.collapsed,
    filter: (row) => planMatch(row, P.filter, sheetName), reveal: () => P.filter.trim() !== "", onPick: onPick(() => P.pool),
    onDrop: (picks, target) => move(picks, target.cluster),
  };
  P.treeOpts.columns = [editColumn()];
  P.tree = mountTree($("plan-tree"), P.treeOpts);
  P.pool = mountTree($("plan-pool"), {
    ...common, idPrefix: "pool", label: t("plan.pool.title", "Not in any group"), rows: () => P.poolRows, collapsed: P.poolCollapsed,
    reveal: () => P.poolFilter.trim() !== "", onPick: onPick(() => P.tree),
  });
  onHandIndex(() => {
    if (P.placing) P.tree.update();
  });
  $("plan-placement").addEventListener("change", (e) => setPlacing(e.target.checked));
  let remembered = false;
  try {
    remembered = sessionStorage.getItem(PLACING_KEY) === "1";
  } catch { /* storage may be disabled */ }
  if (remembered) setPlacing(true);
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
  const only = () => allPicks().clusters[0];
  const parts = () => allPicks().parts;
  const buttons = {
    "plan-new": () => newGroup(allPicks()),
    "plan-move": () => moveDialog(allPicks()),
    "plan-edit": () => editDialog(only()),
    "plan-merge": () => mergeDialog(only()),
    "plan-dissolve": () => dissolveDialog(only()),
    "plan-up": () => reorder(only(), -1),
    "plan-down": () => reorder(only(), 1),
    "plan-to-pool": () => toPool(parts()),
    "plan-mark": () => markDialog(parts()),
    "plan-unmark": () => unmark(parts()),
    "plan-undo": () => run(() => P.draft.undo()),
    "plan-redo": () => run(() => P.draft.redo()),
    "plan-save": save,
    "plan-conflicts": resolveHeld,
    "plan-replace": replaceDialog,
    "plan-start-empty": () => start("empty"),
    "plan-start-sheets": () => start("sheets"),
    "plan-start-proposal": () => start("proposal"),
    "plan-start-ai": () => deps.setTab("chat", true),
  };
  for (const [id, fn] of Object.entries(buttons)) $(id).addEventListener("click", fn);
  armButton($("plan-discard"), () => run(() => P.draft.discard()));
  dropZone($("plan-tree-top"), (picks) => move({ clusters: picks.clusters, parts: [] }, null));
  dropZone($("plan-right"), (picks) => {
    if (picks.parts.length && !P.placing) toPool(picks.parts);
  });
  $("p-plan").addEventListener("keydown", (e) => {
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target?.tagName ?? "") || !draftKeys(e)) return;
    e.preventDefault();
    e.stopPropagation();
  });
  globalThis.addEventListener?.("beforeunload", (e) => {
    if (!P.draft?.dirty()) return;
    e.preventDefault();
    e.returnValue = "";
  });
  $("asm-to-plan-go").addEventListener("click", () => deps.setTab("plan", true));
}
