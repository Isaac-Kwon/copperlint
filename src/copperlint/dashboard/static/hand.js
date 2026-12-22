// The placement pane (read only) and the Hand tab. The pane shows one group of the assembly plan on the board picture:
// zoomed to the group, the other parts dimmed, the group's ratsnest and arrows to pads outside it, its findings and
// local score. The pane lives beside the Plan tab's tree (toggle "Placement") and in the Hand tab; both use the tree
// component of plan.js (`mountTree`, handed in by `initHand`), so this module does not import plan.js. Pure parts
// are in pure.js (handTreeOrder, handZoomBox, handDimSet, handRatsnest, handExtArrows ...).
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import { fetchMap, mapLegendEl, mapNodes } from "./placemap.js";
import {
  HAND_GRIDS_NM, PLACEMENT_VALUES, HAND_GRID_DEFAULT, HAND_MAX_ACTIONS, boxOnPicture, fpPolygon, ghostBoxes, handActions, handAlign, handBaseOf, handBin,
  handBoardBox, handBoxAt, handCarry, handDimSet, handDistribute, handDraftParse, handExtArrows, handGhosts, handNewDraft, handNormRot,
  handPoses, handPushStep, handRatsnest, handRebase, handRedo, handRootState, handRotate, handRowCol, handSamePose, handSelected,
  handSnap, handStale, mapCellCentre, mapStale, handStepPick, handTreeOrder, handUndo, handZoomBox, handZoomStage, pictureToBoard, pointOnPicture,
} from "./pure.js";

const NS = ["http:", "", "www.w3.org", "2000", "svg"].join("/"); // the SVG element namespace, not a request
const REFRESH_MS = 500;
const ZOOM_STEP = 1.25;
const BIN_MAX_DIM = 600;

const svg = (tag, attrs = {}, ...kids) => {
  const node = document.createElementNS ? document.createElementNS(NS, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null && v !== false) node.setAttribute(k, String(v));
  for (const k of kids) if (k) node.append(k);
  return node;
};
const title = (text) => {
  const node = svg("title");
  node.textContent = text;
  return node;
};

// ---- the hand index (shared by both hosts) ---------------------------------------------------------------------

const X = {
  deps: null,
  sid: null,
  head: null,
  byId: new Map(),
  loading: false,
  settled: false,
  dirty: false,
  error: "",
  listeners: new Set(),
  panes: new Set(),
  wasWaiting: false,
  rows: [],
  collapsed: new Set(),
  tree: null,
  pane: null,
  treeHead: null,
  timer: null,
};

/** The index rows by group id of the last read (`GET assembly?kind=hand`). */
export const handIndex = () => X.byId;
/** Called after every read of the index; returns the function that removes the listener. */
export function onHandIndex(fn) {
  X.listeners.add(fn);
  return () => X.listeners.delete(fn);
}

function setIndex(doc) {
  X.head = doc;
  X.byId = new Map((doc?.rows ?? []).map((r) => [r.id, r]));
}

/** Read the index again (at most one read at a time; a request made meanwhile reads once more). */
export async function loadHandIndex() {
  if (!X.deps) return;
  if (X.loading) {
    X.dirty = true;
    return;
  }
  X.loading = true;
  const id = X.deps.sid();
  let current = true;
  try {
    const doc = id && X.deps.info()?.mode !== "report" ? await X.deps.api.assembly(id, "hand") : null;
    current = id === X.deps.sid();
    if (current) {
      X.error = "";
      X.settled = true;
      setIndex(doc);
    }
  } catch (e) {
    current = id === X.deps.sid();
    if (current) {
      setIndex(null);
      X.settled = true;
      X.error = e?.code === "no_plan" ? "no_plan" : String(e?.message ?? e);
    }
  } finally {
    X.loading = false;
  }
  // A read for another session (it changed while this one ran) is dropped, but the read asked for meanwhile still
  // runs: returning here once left the Hand tab on "no assembly plan yet" until the next poll.
  if (!current) X.dirty = true;
  else for (const fn of [...X.listeners]) fn();
  if (X.dirty) {
    X.dirty = false;
    loadHandIndex();
  }
}

/** Index rows with a hand root still to place or started. */
export const handOpenRoots = () => (X.head?.rows ?? []).filter((r) => ["todo", "started"].includes(handRootState(r)));

const stateText = (s) => ({
  todo: t("hand.state.todo", "to do"),
  started: t("hand.state.started", "in progress"),
  done: t("hand.state.done", "done"),
}[s] ?? "");
const placementText = (p) => ({
  ai: t("hand.place.ai", "AI"),
  person: t("hand.place.person", "person"),
  "person_inside": t("hand.place.person-inside", "person, inside"),
}[p] ?? p ?? "");

/** The group a click on a tree row opens: a group inside a hand group opens its hand root, a part opens its group. */
export function handTarget(index, row) {
  const cid = row.t === "c" ? row.id : row.t === "p" ? row.in ?? null : null;
  if (!cid) return null;
  const ix = index.get(cid);
  return { cid: ix?.root ?? cid, part: row.t === "p" ? row.key ?? row.sid : null };
}

/**
 * The `placement` select of one group (own value; "inherit" shows the effective one). `onSet(value)` is called with
 * "", "ai", "person" or "person_inside". Key and click events stay here so the tree does not take them.
 */
export function placementSelect({ own, eff, onSet, label, id }) {
  const sel = el("select", { class: "placement-select", "aria-label": label, ...(id ? { id } : {}) });
  const names = { "": t("hand.place.inherit", "inherit ({eff})", { eff: placementText(eff ?? "ai") }), ai: placementText("ai"), person: placementText("person"), person_inside: placementText("person_inside") };
  for (const v of PLACEMENT_VALUES) sel.append(el("option", { value: v, text: names[v], selected: v === (own ?? "") }));
  for (const ev of ["click", "dblclick", "keydown", "mousedown", "pointerdown", "dragstart"]) sel.addEventListener(ev, (e) => e.stopPropagation());
  sel.addEventListener("change", () => onSet(sel.value));
  return sel;
}

/** The editable `placement` column of the Plan tree (groups only); `set(id, value)` makes the edit, `effOf(id)` gives the effective value. */
export function placementColumn(set, effOf = () => "ai") {
  return {
    id: "placement", header: t("hand.col.placement", "Placement"),
    cell: (row) => placementSelect({
      own: row.placement, eff: effOf(row.id), label: t("hand.place.of", "Placement of {id}", { id: row.id }),
      onSet: (v) => set(row.id, v),
    }),
  };
}

/** Extra columns of the tree (groups only), read from the hand index. */
export function handColumns(index = handIndex) {
  const cell = (fn) => (row) => (row.t === "c" ? fn(index().get(row.id), row) : null);
  return [
    {
      id: "placement", header: t("hand.col.placement", "Placement"),
      cell: cell((ix) => {
        if (!ix) return null;
        const node = el("span", { class: ix.placement ? "plan-meta" : "plan-meta inherited", text: placementText(ix.eff) });
        return node;
      }),
    },
    { id: "placed", header: t("hand.col.placed", "Placed"), cell: cell((ix) => (ix ? `${ix.on_board}/${ix.total}` : null)) },
    {
      id: "hard", header: t("hand.col.hard", "HARD"),
      cell: cell((ix) => (ix ? el("span", { class: ix.hard > 0 ? "hand-hard" : "plan-meta", text: String(ix.hard) }) : null)),
    },
    {
      id: "hand", header: t("hand.col.hand", "Hand"),
      cell: cell((ix) => {
        if (!ix) return null;
        const s = handRootState(ix);
        if (s) return stateText(s);
        return ix.root ? t("hand.state.in", "in {root}", { root: ix.root }) : null;
      }),
    },
  ];
}

// ---- the view model of the pane (pure) -------------------------------------------------------------------------

/**
 * Everything the pane draws for one group. `detail`: the hand detail; `meta`: board-meta; `shapes`: the group's overlay
 * shapes; `st`: {vp: {w, h}, mode: "group" | "board", scale, picked: Set(keys), kicad: Set(keys), outline}.
 */
export function handViewModel(detail, meta, shapes, st) {
  if (!detail || !meta) return null;
  const members = (detail.rows ?? []).filter((r) => r.t === "m");
  const nets = (detail.rows ?? []).filter((r) => r.t === "n");
  const box = st.mode === "board" ? handBoardBox(meta) : handZoomBox(detail, meta, shapes);
  const base = handZoomStage(meta, box, st.vp);
  const s = st.scale ?? 1;
  const width = base.width * s;
  const stage = {
    width, left: st.vp.w / 2 - (st.vp.w / 2 - base.left) * s + (st.pan?.x ?? 0), top: st.vp.h / 2 - (st.vp.h / 2 - base.top) * s + (st.pan?.y ?? 0),
  };
  const [, , vw, vh] = meta.frame.view_box;
  stage.height = (width * vh) / vw;
  const a = pictureToBoard(meta, -stage.left, -stage.top, width);
  const b = pictureToBoard(meta, st.vp.w - stage.left, st.vp.h - stage.top, width);
  const view = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])];
  const keys = new Set(members.map((m) => m.key ?? m.sid));
  const bad = new Set([...(detail.findings ?? []).flatMap((f) => f.refs ?? []), ...(st.bad ?? [])]);
  return {
    cid: detail.cluster, stage, view, box,
    members: members.map((m) => {
      const k = m.key ?? m.sid;
      return { ...m, k, bad: bad.has(m.ref), picked: st.picked?.has(k) ?? false, kicad: st.kicad?.has(k) ?? false };
    }),
    dim: handDimSet(meta, keys, view).slice(0, BIN_MAX_DIM),
    ratsnest: handRatsnest(nets),
    arrows: handExtArrows(nets, view),
    bin: handBin(members, st.outline),
    nets,
  };
}

/** The nets of a part for the side panel: {net, rail, others: [refs on the same net outside or inside]}. */
export function handPartNets(detail, ref) {
  const rows = (detail?.rows ?? []).filter((r) => r.t === "n");
  const out = [];
  for (const n of rows) {
    const mine = (n.inner ?? []).filter((p) => p[0] === ref).map((p) => p[1]);
    if (!mine.length && !n.rail) continue;
    const others = new Set([...(n.inner ?? []).filter((p) => p[0] !== ref).map((p) => p[0]), ...(n.ext ?? []).map((e) => e.ref)]);
    if (mine.length || others.size) out.push({ net: n.net, rail: !!n.rail, pads: mine, others: [...others] });
  }
  return out;
}

/** Local score now against the one when the pane opened: {hard, soft} differences. */
export function handDelta(base, now) {
  if (!base || !now) return null;
  return { hard: now.hard - base.hard, soft: Math.round((now.soft - base.soft) * 100) / 100 };
}

const signed = (n) => (n > 0 ? `+${n}` : String(n));

// ---- the pane ---------------------------------------------------------------------------------------------------

const GRID_KEY = "copperlint-hand-grid";
const DRAFT_KEY = "copperlint-hand-draft:";
const PREVIEW_MS = 300;
const JOB_MS = 400;
const DRAG_PX = 3;
const NM = 1e6;
const GAP_NM = 250000;

const refList = (refs) => (refs ?? []).slice(0, 12).join(", ");
const findingText = (f) => `${f.rule ?? f.id ?? ""} ${refList(f.refs)}`.trim();

/**
 * `opts`: idPrefix, api, sid() , info(), toast(text, bad), onPickPart(key), groupRow(cid) (the tree row of a group),
 * checkText(code), groupOf(key) (the group a KiCad-selected part opens), readOnly, storage (default sessionStorage),
 * win (default window), onDraft() (called when a draft appears or goes). Returns {open(cid), current(), hasDraft(),
 * pickPart(key), refresh(), kicadSelection(data), focusCanvas(), destroy()}.
 */
export function mountPane(container, opts) {
  const P = opts.idPrefix;
  const id = (n) => `${P}-${n}`;
  const editable = !opts.readOnly;
  const store = opts.storage ?? (typeof sessionStorage !== "undefined" ? sessionStorage : null);
  const win = opts.win ?? (typeof window !== "undefined" ? window : null);
  const S = {
    cid: null, detail: null, meta: null, shapes: [], picked: new Set(), marked: new Set(), kicad: new Set(), base: null,
    mode: "group", scale: 1, seq: 0, timer: null, lastAt: 0, error: "", side: "top", follow: true, sidKey: "",
    pan: { x: 0, y: 0 }, grid: HAND_GRID_DEFAULT, draft: null, draftSid: undefined, drag: null, band: null, space: false, suppress: false,
    map: null, mapBusy: false, pvTimer: null, pvSeq: 0, pvBusy: false, pvDirty: false, pv: null, bad: new Set(), busy: false, job: null, jobTimer: null,
    sug: null, vm: null, opening: null, unload: null, reconciling: null, binDrag: null,
  };
  try {
    const g = Number(store?.getItem(GRID_KEY));
    if (HAND_GRIDS_NM.includes(g)) S.grid = g;
  } catch { /* storage may be disabled */ }

  const button = (name, text, fn) => {
    const b = el("button", { id: id(name), type: "button", text });
    b.addEventListener("click", fn);
    return b;
  };
  const msg = el("p", { id: id("msg"), class: "muted", role: "status", "aria-live": "polite" });
  const acts = el("span", { id: id("msg-acts"), class: "row-actions" });
  const stateEl = el("p", { id: id("state"), class: "muted" });
  const head = el("h3", { id: id("title") });
  const follow = el("input", { id: id("follow"), type: "checkbox" });
  follow.checked = true;
  follow.addEventListener("change", () => {
    S.follow = follow.checked;
  });
  const viewbar = el("div", { id: id("viewbar"), class: "row-actions" },
    button("zoom-group", t("hand.view.zoom-group", "Zoom to group"), () => zoom("group")),
    button("zoom-board", t("hand.view.zoom-board", "Whole board"), () => zoom("board")),
    button("zoom-in", t("hand.view.zoom-in", "Zoom in"), () => scaleBy(ZOOM_STEP)),
    button("zoom-out", t("hand.view.zoom-out", "Zoom out"), () => scaleBy(1 / ZOOM_STEP)),
    el("label", { class: "chk" }, follow, " ", el("span", { text: t("hand.view.follow", "Follow the KiCad selection") })));
  const img = el("img", { id: id("img"), class: "hand-img", alt: "", draggable: "false" });
  const keys = el("p", { id: id("keys"), class: "hand-keys", text: t("hand.keys.list", "R and Shift+R turn the picked parts, arrows nudge by one grid step and Shift+arrows by ten, [ and ] pick the previous and next part, Ctrl+Z and Ctrl+Y undo and redo, Ctrl+Enter applies, Esc cancels a drag or clears the picks, F explains how to flip.") });
  const canvas = svg("svg", {
    id: id("canvas"), class: "hand-canvas", tabindex: "0", role: editable ? "application" : "group",
    "aria-label": t("hand.view.canvas", "Parts of the group"), "aria-describedby": editable ? id("keys") : null,
  });
  const stage = el("div", { id: id("stage"), class: "hand-stage" }, img, canvas);
  const empty = el("p", { class: "muted hand-empty", text: t("hand.view.empty", "Pick a group in the tree to see it here.") });
  const view = el("div", { id: id("view"), class: "hand-view" }, stage, empty);
  const bin = el("div", { id: id("bin"), class: "hand-bin", role: "listbox", "aria-label": t("hand.bin.title", "Parts off the board") });
  const score = el("p", { id: id("score") });
  const pvOut = el("div", { id: id("pv"), class: "muted" });
  const sugOut = el("div", { id: id("sug") });
  const findings = el("div", { id: id("findings") });
  const part = el("div", { id: id("part") });
  const note = el("div", { id: id("note"), class: "muted" });
  const mapOut = el("div", { id: id("map"), class: "muted hand-map" });
  const side = el("div", { id: id("side"), class: "hand-side" }, score, pvOut, mapOut, sugOut, findings, part, note);

  // the draft bar and the state bar (editing only)
  const B = {};
  const grid = el("select", { id: id("grid"), "aria-label": t("hand.bar.grid", "Grid") });
  for (const g of HAND_GRIDS_NM) grid.append(el("option", { value: String(g), text: `${g / NM} mm` }));
  grid.value = String(S.grid);
  grid.addEventListener("change", () => {
    const g = Math.round(Number(grid.value) * (Number(grid.value) < 1000 ? NM : 1));
    if (!HAND_GRIDS_NM.includes(g)) return;
    S.grid = g;
    try {
      store?.setItem(GRID_KEY, String(g));
    } catch { /* storage may be disabled */ }
  });
  const rot = el("input", { id: id("rot"), type: "number", step: "1", class: "hand-rot", "aria-label": t("hand.bar.rot", "Rotation of the picked parts, degrees") });
  rot.addEventListener("change", () => setRotation(Number(rot.value)));
  const mine = el("input", { id: id("mine"), type: "checkbox" });
  const seed = el("input", { id: id("seed"), type: "number", min: "0", step: "1", class: "hand-seed", "aria-label": t("hand.bar.seed", "Seed") });
  seed.value = "1";
  const count = el("span", { id: id("count"), class: "grow", role: "status" });
  const mk = (name, text, fn) => (B[name] = button(name, text, fn));
  const alignBtns = [
    ["left", t("hand.bar.align-left", "Align left")], ["right", t("hand.bar.align-right", "Align right")], ["top", t("hand.bar.align-top", "Align top")],
    ["bottom", t("hand.bar.align-bottom", "Align bottom")], ["hcentre", t("hand.bar.align-hcentre", "Centre horizontally")], ["vcentre", t("hand.bar.align-vcentre", "Centre vertically")],
  ].map(([m, text]) => mk(`align-${m}`, text, () => align(m)));
  const bar = el("div", { id: id("bar"), class: "hand-bar" },
    el("div", { class: "row-actions" }, count,
      mk("undo", t("hand.bar.undo", "Undo"), () => undo()), mk("redo", t("hand.bar.redo", "Redo"), () => redo()),
      mk("preview", t("hand.bar.preview", "Preview"), () => runPreview(true)),
      mk("map", t("map.show", "Where can it go?"), () => toggleMap()),
      mk("apply", t("hand.bar.apply", "Apply"), () => apply()), mk("discard", t("hand.bar.discard", "Discard"), () => discard())),
    el("div", { class: "row-actions" },
      el("label", { class: "chk" }, el("span", { text: t("hand.bar.grid", "Grid") }), " ", grid),
      el("label", { class: "chk" }, el("span", { text: t("hand.bar.rot-label", "Rotation") }), " ", rot),
      ...alignBtns,
      mk("dist-h", t("hand.bar.dist-h", "Spread horizontally"), () => distribute("h")), mk("dist-v", t("hand.bar.dist-v", "Spread vertically"), () => distribute("v")),
      mk("row", t("hand.bar.row", "Row"), () => rowcol("row")), mk("col", t("hand.bar.col", "Column"), () => rowcol("col"))),
    el("div", { class: "row-actions" },
      mk("suggest", t("hand.bar.suggest", "Suggest"), () => suggest("arrange")), mk("tidy", t("hand.bar.tidy", "Tidy"), () => suggest("tidy")),
      mk("stage", t("hand.bar.stage", "Stage beside the board"), () => suggest("stage")),
      el("label", { class: "chk" }, mine, " ", el("span", { text: t("hand.bar.mine", "May move my held parts") })),
      el("label", { class: "chk" }, el("span", { text: t("hand.bar.seed", "Seed") }), " ", seed),
      mk("suggest-cancel", t("hand.bar.cancel", "Cancel"), () => cancelSuggest())));
  const statebar = el("div", { id: id("statebar"), class: "row-actions" },
    mk("done", t("hand.bar.done", "Done"), () => done()), mk("kicad", t("hand.bar.kicad", "Edit in KiCad"), () => editInKicad()),
    mk("overlay", t("hand.bar.overlay", "Show the slot in KiCad"), () => showOverlay()),
    mk("takeover", t("hand.bar.takeover", "Take over"), () => setState("open")), mk("reopen", t("hand.bar.reopen", "Reopen"), () => setState("open")),
    mk("ai", t("hand.bar.ai", "Let the AI place this group"), () => letAi()));
  const dlgs = el("div", { id: id("dlgs") });
  const root = el("section", { id: id("pane"), class: "hand-pane", "aria-labelledby": id("title") },
    head, viewbar, editable ? bar : null, editable ? statebar : null, stateEl, el("div", { class: "row-actions" }, msg, acts), keys, view, bin, side, dlgs);
  container.append(root);

  img.onerror = () => {
    img.hidden = true;
    stateEl.textContent = t("hand.view.nopic", "The board picture is not available.");
  };
  img.onload = () => {
    img.hidden = false;
  };

  const vp = () => ({ w: view.clientWidth || 600, h: view.clientHeight || 400 });
  const members = () => (S.detail?.rows ?? []).filter((r) => r.t === "m");
  const keyOfRow = (m) => m.key ?? m.sid;
  const memberOf = (k) => members().find((m) => keyOfRow(m) === k);
  const refOf = (k) => memberOf(k)?.ref ?? k;
  const sid = () => opts.sid();
  const say = (text) => {
    msg.textContent = text ?? "";
    clear(acts);
  };
  const sayWith = (text, ...buttons) => {
    say(text);
    for (const b of buttons) acts.append(b);
  };
  const plainButton = (text, fn, name) => {
    const b = el("button", { type: "button", text, id: name ? id(name) : null });
    b.addEventListener("click", fn);
    return b;
  };

  // ---- the draft -------------------------------------------------------------------------------------------

  function readDraft() {
    S.draftSid = sid();
    S.draft = null;
    if (!S.draftSid || !store) return;
    let text = null;
    try {
      text = store.getItem(DRAFT_KEY + S.draftSid);
    } catch { /* storage may be disabled */ }
    const { draft, dropped } = handDraftParse(text);
    if (dropped) {
      try {
        store.removeItem(DRAFT_KEY + S.draftSid);
      } catch { /* storage may be disabled */ }
      opts.toast?.(t("hand.msg.draft-dropped", "A saved draft from another version was dropped."), true);
    }
    S.draft = draft;
  }
  const draftNow = () => {
    if (S.draftSid !== sid()) readDraft();
    return S.draft;
  };
  const steps = (d) => d?.steps?.length ?? 0;
  const hasDraft = () => steps(draftNow()) > 0;
  const mineDraft = () => {
    const d = draftNow();
    return d && d.cluster === S.cid ? d : null;
  };

  function unloadArm() {
    const want = !!win && hasDraft();
    if (want && !S.unload) {
      S.unload = (e) => {
        e?.preventDefault?.();
        if (e) e.returnValue = "";
        return "";
      };
      win.addEventListener("beforeunload", S.unload);
    } else if (!want && S.unload) {
      win?.removeEventListener("beforeunload", S.unload);
      S.unload = null;
    }
  }

  function setDraft(d) {
    S.draft = d;
    S.draftSid = sid();
    try {
      if (d && (d.steps.length || d.undone.length)) store?.setItem(DRAFT_KEY + S.draftSid, JSON.stringify(d));
      else store?.removeItem(DRAFT_KEY + S.draftSid);
    } catch { /* storage may be disabled */ }
    S.pvSeq++;
    S.pv = null;
    S.bad = new Set();
    unloadArm();
    opts.onDraft?.();
    schedulePreview();
    draw();
  }

  function ensureDraft() {
    const d = mineDraft();
    if (d) return d;
    if (!S.detail) return null;
    return handNewDraft(S.cid, handBaseOf(S.detail.rows), { state: S.detail.state_hash, plan: S.detail.plan_hash });
  }

  // poses now: the draft over the board, and a drag in progress over that
  const poses = () => {
    const d = mineDraft();
    const base = d ? handPoses(d) : handBaseOf(S.detail?.rows);
    return { ...base, ...(S.drag?.poses ?? {}) };
  };
  const nmBox = (m) => {
    const b = m?.box_mm;
    if (Array.isArray(b) && b.length === 4) return b.map((v) => Math.round(v * NM));
    const p = m ? handBaseOf([m])[keyOfRow(m)] : [0, 0, 0];
    return [p[0] - 500000, p[1] - 500000, p[0] + 500000, p[1] + 500000];
  };

  /** The member rows and nets as they stand with the draft (and a drag) laid over the board. */
  function effRows() {
    const rows = S.detail?.rows ?? [];
    const d = mineDraft();
    if (!d && !S.drag) return rows;
    const now = poses();
    const base = d?.base ?? handBaseOf(rows);
    const moved = new Map();
    const out = rows.map((r) => {
      if (r.t !== "m") return r;
      const k = keyOfRow(r);
      const p = now[k];
      if (!p || !base[k] || handSamePose(p, base[k])) return r;
      moved.set(r.ref, [base[k], p]);
      const box = Array.isArray(r.box_mm) ? handBoxAt(r.box_mm.map((v) => Math.round(v * NM)), base[k], p).map((v) => v / NM) : r.box_mm;
      return { ...r, pose: [p[0] / NM, p[1] / NM, p[2] / 1000], box_mm: box, moved: true };
    });
    if (!moved.size) return out;
    return out.map((r) => {
      if (r.t !== "n" || !r.inner) return r;
      return {
        ...r,
        inner: r.inner.map((q) => {
          const mv = moved.get(q[0]);
          if (!mv) return q;
          const c = handCarry([Math.round(q[2] * NM), Math.round(q[3] * NM)], mv[0], mv[1]);
          return [q[0], q[1], c[0] / NM, c[1] / NM, ...q.slice(4)];
        }),
      };
    });
  }
  const effMember = (k) => effRows().find((r) => r.t === "m" && keyOfRow(r) === k);

  const model = () => {
    if (!S.detail || !S.meta) return null;
    const vm = handViewModel({ ...S.detail, rows: effRows() }, S.meta, S.shapes, {
      vp: vp(), mode: S.mode, scale: S.scale, pan: S.pan, picked: new Set([...S.picked, ...S.marked]), kicad: S.kicad,
      outline: opts.info()?.board?.outline_bbox_mm, bad: S.bad,
    });
    S.vm = vm;
    return vm;
  };

  function zoom(mode) {
    S.mode = mode;
    S.scale = 1;
    S.pan = { x: 0, y: 0 };
    draw();
  }
  function scaleBy(k) {
    S.scale = Math.min(16, Math.max(0.25, S.scale * k));
    draw();
  }

  // ---- what may be edited ------------------------------------------------------------------------------------

  const canEdit = () => editable && !!S.detail && ["person", "person_inside"].includes(S.detail.eff) && S.detail.state !== "done"
    && opts.info()?.mode !== "report" && !S.busy;
  const isLocked = (k) => !!memberOf(k)?.locked;
  /** The keys a gesture may move; locked parts are left out and named. */
  function movable(ks) {
    const ok = [];
    const locked = [];
    for (const k of ks) (isLocked(k) ? locked : ok).push(k);
    if (locked.length) say(t("hand.gesture.locked", "{refs}: locked in KiCad, so it does not move.", { refs: locked.map(refOf).join(", ") }));
    return ok;
  }
  const pickedKeys = () => [...S.picked].filter((k) => memberOf(k)).sort();
  const needEdit = () => {
    if (!canEdit()) return false;
    say("");
    return true;
  };

  /** One gesture, one draft step. */
  function push(label, moves) {
    if (!canEdit() || !S.detail) return false;
    const base = ensureDraft();
    if (!base) return false;
    const next = handPushStep(base, label, moves);
    if (next === base) return false;
    setDraft(next);
    return true;
  }

  const itemsOf = (ks) => {
    const now = poses();
    return ks.filter((k) => now[k]).map((k) => ({ key: k, pose: now[k], box: nmBox(effMember(k)) }));
  };

  function nudge(dx, dy) {
    if (!needEdit()) return;
    const ks = movable(pickedKeys());
    const now = poses();
    const moves = {};
    for (const k of ks) moves[k] = [now[k][0] + dx, now[k][1] + dy, now[k][2]];
    push("nudge", moves);
  }
  function turnPicks(delta) {
    if (!needEdit()) return;
    const ks = movable(pickedKeys());
    if (ks.length) push("rotate", handRotate(itemsOf(ks), delta, S.grid));
  }
  function setRotation(deg) {
    if (!needEdit() || !Number.isFinite(deg)) return;
    const ks = movable(pickedKeys());
    const now = poses();
    const moves = {};
    for (const k of ks) moves[k] = [now[k][0], now[k][1], handNormRot(Math.round(deg * 1000))];
    push("rotate", moves);
  }
  function align(mode) {
    if (!needEdit()) return;
    const ks = movable(pickedKeys());
    if (ks.length < 2) return say(t("hand.gesture.pick-two", "Pick two or more parts first."));
    push("align", handAlign(itemsOf(ks), mode, S.grid));
  }
  function distribute(axis) {
    if (!needEdit()) return;
    const ks = movable(pickedKeys());
    if (ks.length < 3) return say(t("hand.gesture.pick-three", "Pick three or more parts first."));
    push("distribute", handDistribute(itemsOf(ks), axis, S.grid));
  }
  function rowcol(mode) {
    if (!needEdit()) return;
    const ks = movable(pickedKeys());
    if (ks.length < 2) return say(t("hand.gesture.pick-two", "Pick two or more parts first."));
    const gap = Math.round((S.detail?.gap_mm ?? GAP_NM / NM) * NM);
    push(mode, handRowCol(itemsOf(ks), mode, S.grid, gap));
  }
  function undo() {
    const d = mineDraft();
    if (d?.steps.length) setDraft(handUndo(d));
  }
  function redo() {
    const d = mineDraft();
    if (d?.undone.length) setDraft(handRedo(d));
  }
  function discard() {
    cancelDrag();
    if (S.draft) setDraft(null);
    say("");
  }

  // ---- picking -------------------------------------------------------------------------------------------------

  function blockKeys(m) {
    const ix = handIndex().get(m.in);
    if (!m.in || !ix || ix.eff !== "ai") return null;
    return members().filter((o) => o.in === m.in).map(keyOfRow);
  }

  function pick(key, { toTree = true, add = false, toggle = false, single = false } = {}) {
    if (!key) return;
    const m = memberOf(key);
    const group = !single && m ? blockKeys(m) : null;
    const ks = group ?? [key];
    if (toggle) {
      const on = ks.every((k) => S.picked.has(k));
      const next = new Set(S.picked);
      for (const k of ks) (on ? next.delete(k) : next.add(k));
      S.picked = next;
    } else if (add) {
      S.picked = new Set([...S.picked, ...ks]);
    } else {
      S.picked = new Set(ks);
    }
    S.marked = new Set();
    draw();
    if (toTree) opts.onPickPart?.(key);
  }

  function markFinding(f) {
    const refs = new Set(f.refs ?? []);
    S.marked = new Set(members().filter((m) => refs.has(m.ref)).map(keyOfRow));
    S.picked = new Set(S.marked);
    draw();
  }

  // ---- drawing ---------------------------------------------------------------------------------------------------

  const rect = (b, attrs, ...kids) => svg("rect", { x: b.left, y: b.top, width: b.width, height: b.height, ...attrs }, ...kids);

  function drawMember(m, vm, W) {
    const k = m.k;
    const cls = ["hand-part", m.picked ? "picked" : "", m.kicad ? "kicad" : "", m.bad ? "bad" : "", m.held ? "held" : "", m.locked ? "locked" : "", m.moved ? "moved" : ""].filter(Boolean).join(" ");
    const g = svg("g", { class: cls, tabindex: "0", role: "button", "aria-pressed": String(m.picked), "aria-label": `${m.ref} ${m.value ?? ""}`.trim(), "data-key": k });
    const pose = m.pose;
    const bottom = m.side === 1;
    if (m.geom?.court_mm?.length >= 3 && pose) {
      const pts = fpPolygon(pose, bottom, m.geom.court_mm).map((p) => pointOnPicture(S.meta, p, W));
      g.append(svg("polygon", { class: "hand-court", points: pts.map((p) => `${p[0].toFixed(2)},${p[1].toFixed(2)}`).join(" ") }));
      const nets = S.detail.rows.filter((r) => r.t === "n");
      for (const [num, x, y, w, h, , net] of m.geom.pads ?? []) {
        const c = fpPolygon(pose, bottom, [[x - w / 2, y - h / 2], [x + w / 2, y - h / 2], [x + w / 2, y + h / 2], [x - w / 2, y + h / 2]])
          .map((p) => pointOnPicture(S.meta, p, W));
        const rail = nets[net]?.rail ? " rail" : "";
        g.append(svg("polygon", { class: `hand-pad${rail}`, points: c.map((p) => `${p[0].toFixed(2)},${p[1].toFixed(2)}`).join(" ") }, rail ? title(`${nets[net].net} (${num})`) : null));
      }
    } else if (m.box_mm) {
      g.append(rect(boxOnPicture(S.meta, m.box_mm, W), { class: "hand-court" }));
    }
    if (m.box_mm) {
      const b = boxOnPicture(S.meta, m.box_mm, W);
      const fs = Math.max(6, Math.min(14, b.height / 2, b.width / Math.max(2, m.ref.length * 0.7)));
      const label = svg("text", { class: "hand-ref", x: b.left + b.width / 2, y: b.top + b.height / 2, "font-size": fs.toFixed(1), "text-anchor": "middle", "dominant-baseline": "middle" });
      label.textContent = m.locked ? `${m.ref} (L)` : m.ref;
      g.append(label);
    }
    g.append(title([m.ref, m.value, m.held ? t("hand.side.held", "held") : "", m.locked ? t("hand.side.locked", "locked") : ""].filter(Boolean).join(" ")));
    g.addEventListener("click", (e) => {
      if (S.suppress) {
        S.suppress = false;
        return;
      }
      pick(k, { add: !!e?.shiftKey, toggle: !!(e?.ctrlKey || e?.metaKey), single: !!(e?.ctrlKey && e?.altKey) });
    });
    g.addEventListener("keydown", (e) => {
      if ((e.key !== "Enter" && e.key !== " ") || e.ctrlKey) return;
      e.preventDefault();
      pick(k);
    });
    return g;
  }

  function drawGhosts(W) {
    for (const gh of S.sug?.ghosts ?? []) {
      if (gh.used) continue;
      const box = ghostBoxes(S.meta, [gh.move], W)[0];
      if (!box) continue;
      const r = rect(box.to, { class: "hand-ghost", tabindex: "0", role: "button", "aria-label": t("hand.sug.use-ref", "Use the suggested place of {ref}", { ref: gh.ref }), "data-ghost": gh.key }, title(gh.ref));
      r.addEventListener("click", () => useGhosts([gh.key]));
      r.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        e.preventDefault();
        useGhosts([gh.key]);
      });
      canvas.append(r);
    }
  }

  function drawCanvas(vm) {
    const W = vm.stage.width;
    clear(canvas);
    canvas.setAttribute("width", String(W));
    canvas.setAttribute("height", String(vm.stage.height));
    const defs = svg("defs", {}, svg("marker", { id: id("arrow"), markerWidth: 8, markerHeight: 8, refX: 7, refY: 4, orient: "auto" }, svg("path", { d: "M0,0 L8,4 L0,8 z", class: "hand-arrowhead" })));
    canvas.append(defs);
    for (const sh of S.shapes ?? []) {
      if (sh.kind !== "region" || !Array.isArray(sh.points_mm) || sh.points_mm.length < 3) continue;
      canvas.append(svg("polygon", { class: "hand-region", points: sh.points_mm.map((p) => pointOnPicture(S.meta, p, W).map((v) => v.toFixed(2)).join(",")).join(" ") }));
    }
    for (const f of vm.dim) {
      const b = boxOnPicture(S.meta, f.bbox_mm, W);
      canvas.append(rect(b, { class: "hand-dim" }, title([f.ref, f.value].filter(Boolean).join(" "))));
    }
    if (S.map && S.map.cid === S.cid && S.meta) {
      const g = svg("g", { class: "pm-layer", opacity: mapIsStale() ? "0.15" : "1" });
      for (const n of mapNodes(S.meta, W, S.map.view, { patId: id("pm-hatch"), onCell: (c, v) => mapPick(c, v) })) g.append(n);
      canvas.append(g);
    }
    for (const m of vm.members) canvas.append(drawMember(m, vm, W));
    for (const l of vm.ratsnest) {
      const a = pointOnPicture(S.meta, l.a, W);
      const b = pointOnPicture(S.meta, l.b, W);
      canvas.append(svg("line", { class: "hand-rat", x1: a[0], y1: a[1], x2: b[0], y2: b[1] }, title(l.net)));
    }
    for (const ar of vm.arrows) {
      const a = pointOnPicture(S.meta, ar.from, W);
      const b = pointOnPicture(S.meta, ar.to, W);
      canvas.append(svg("line", { class: "hand-ext", x1: a[0], y1: a[1], x2: b[0], y2: b[1], "marker-end": `url(#${id("arrow")})` }, title(`${ar.net} ${ar.label}`)));
      const text = svg("text", { class: "hand-ext-label", x: b[0], y: b[1] - 3, "font-size": 10 });
      text.textContent = ar.label;
      canvas.append(text);
    }
    drawGhosts(W);
    if (S.band) {
      const b = S.band;
      canvas.append(svg("rect", { class: "hand-band", x: Math.min(b.x0, b.x1), y: Math.min(b.y0, b.y1), width: Math.abs(b.x1 - b.x0), height: Math.abs(b.y1 - b.y0) }));
    }
  }

  function drawBin(vm) {
    clear(bin);
    bin.hidden = !vm.bin.length;
    if (!vm.bin.length) return;
    bin.append(el("h4", { text: t("hand.bin.title", "Parts off the board") }));
    const pkg = new Map((S.meta?.footprints ?? []).map((f) => [f.id, f.pkg]));
    for (const m of vm.bin) {
      const k = m.key ?? m.sid;
      const o = el("button", {
        type: "button", role: "option", class: "hand-bin-item", "aria-selected": String(S.picked.has(k)), "data-key": k,
        draggable: editable ? "true" : null,
        text: [m.ref, m.value, m.pkg ?? pkg.get(k)].filter(Boolean).join("  "),
      });
      o.addEventListener("click", () => pick(k));
      o.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" || !editable) return;
        e.preventDefault();
        e.stopPropagation();
        placeAtCentre(k);
      });
      o.addEventListener("dragstart", (e) => {
        S.binDrag = k;
        e?.dataTransfer?.setData?.("text/plain", k);
      });
      bin.append(o);
    }
  }

  function drawSide() {
    const d = S.detail;
    const l = d?.local;
    score.textContent = l ? t("hand.side.score", "HARD {hard}, SOFT {soft}", { hard: l.hard, soft: l.soft }) : "";
    const delta = handDelta(S.base, l);
    if (delta && (delta.hard || delta.soft)) {
      score.textContent += ` (${t("hand.side.delta", "since opening: HARD {hard}, SOFT {soft}", { hard: signed(delta.hard), soft: signed(delta.soft) })})`;
    }
    clear(findings);
    if (d) {
      const rules = Object.entries(l?.by_rule ?? {}).map(([r, v]) => `${r}: ${v[0]}`).join(", ");
      if (rules) findings.append(el("p", { class: "muted", text: `${t("hand.side.by-rule", "By rule")}: ${rules}` }));
      findings.append(el("h4", { text: t("hand.side.findings", "Findings") }));
      if (!(d.findings ?? []).length) findings.append(el("p", { class: "muted", text: t("hand.side.no-findings", "No findings.") }));
      const ul = el("ul", { class: "hand-findings" });
      for (const f of d.findings ?? []) {
        const b = el("button", { type: "button", class: "hand-finding", text: `${f.rule}  ${(f.refs ?? []).join(" ")}` });
        b.addEventListener("click", () => markFinding(f));
        ul.append(el("li", {}, b));
      }
      findings.append(ul);
      if (d.findings_more) findings.append(el("p", { class: "muted", text: t("hand.side.more", "{n} more findings are not shown.", { n: d.findings_more }) }));
    }
    clear(part);
    const one = effRows().find((m) => m.t === "m" && S.picked.has(keyOfRow(m)));
    part.append(el("h4", { text: t("hand.side.part", "Part") }));
    if (!one) {
      part.append(el("p", { class: "muted", text: t("hand.side.none-picked", "No part picked.") }));
    } else {
      const sideText = one.side === 1 ? t("hand.side.bottom", "bottom") : t("hand.side.top", "top");
      part.append(el("p", {}, el("strong", { text: one.ref }), ` ${one.value ?? ""}`));
      part.append(el("p", { class: "muted", text: [`${t("hand.side.rotation", "rotation")} ${one.pose?.[2] ?? 0}`, sideText, one.held ? t("hand.side.held", "held") : "", one.locked ? t("hand.side.locked", "locked") : ""].filter(Boolean).join(", ") }));
      const ul = el("ul", { class: "hand-nets" });
      for (const n of handPartNets(d, one.ref)) {
        ul.append(el("li", { text: n.rail ? n.net : `${n.net} -> ${n.others.join(" ")}`.trim() }));
      }
      part.append(ul);
    }
    clear(note);
    const row = opts.groupRow?.(S.cid);
    if (d) {
      const c = d.counts ?? {};
      note.append(el("p", { text: t("hand.side.counts", "{members} parts, {on_board} on the board, {held} held, {locked} locked", { members: c.members ?? 0, on_board: c.on_board ?? 0, held: c.held ?? 0, locked: c.locked ?? 0 }) }));
    }
    if (row?.note) note.append(el("p", { text: `${t("hand.side.note", "Note")}: ${row.note}` }));
    if ((row?.check ?? []).length) note.append(el("p", { text: `${t("hand.side.checks", "Checks")}: ${row.check.map((c) => opts.checkText?.(c) ?? c).join(", ")}` }));
    drawPreview();
    drawSuggest();
  }

  function drawPreview() {
    clear(mapOut);
    if (S.map && S.map.cid === S.cid) mapOut.append(mapLegendEl(S.map.view, mapIsStale()));
    clear(pvOut);
    const r = S.pv;
    if (!r) return;
    const dl = r.delta ?? {};
    pvOut.append(el("p", { text: t("hand.pv.delta", "Preview: HARD {hard}, SOFT {soft}", { hard: signed(dl.hard ?? 0), soft: signed(Math.round((dl.soft_cost ?? 0) * 100) / 100) }) }));
    const nw = r.violations?.new ?? [];
    const gone = r.violations?.resolved ?? r.violations?.fixed ?? [];
    if (Array.isArray(nw) && nw.length) pvOut.append(el("p", { class: "plan-warn", text: `${t("hand.pv.new", "New findings")}: ${nw.slice(0, 8).map(findingText).join("; ")}` }));
    if (Array.isArray(gone) && gone.length) pvOut.append(el("p", { text: `${t("hand.pv.gone", "Resolved")}: ${gone.slice(0, 8).map(findingText).join("; ")}` }));
    if (r.refused) pvOut.append(el("p", { class: "plan-warn", text: t("hand.pv.refused", "Refused: {refs}", { refs: `${r.refused.code ?? ""} ${refList(r.refused.refs)}`.trim() }) }));
    if (r.would_raise_hard) pvOut.append(el("p", { class: "plan-warn", text: t("hand.pv.raises", "This draft would raise the HARD count; Apply will refuse it.") }));
  }

  function drawSuggest() {
    clear(sugOut);
    if (S.job) sugOut.append(el("p", { text: t("hand.sug.running", "Suggesting ({mode})...", { mode: S.job.mode }) }));
    const s = S.sug;
    if (!s) return;
    const dl = s.result?.preview?.delta;
    sugOut.append(el("h4", { text: t("hand.sug.title", "Suggestion ({mode})", { mode: s.mode }) }));
    if (dl) sugOut.append(el("p", { class: "muted", text: t("hand.sug.delta", "Score change: HARD {hard}, SOFT {soft}", { hard: signed(dl.hard ?? 0), soft: signed(Math.round((dl.soft_cost ?? 0) * 100) / 100) }) }));
    const open = s.ghosts.filter((g) => !g.used);
    if (!s.ghosts.length) sugOut.append(el("p", { class: "muted", text: t("hand.sug.none", "The suggestion moves no part.") }));
    const ul = el("ul", { class: "hand-ghosts" });
    for (const g of open) ul.append(el("li", {}, plainButton(t("hand.sug.use", "Use {ref}", { ref: g.ref }), () => useGhosts([g.key]), `use-${g.ref}`)));
    sugOut.append(ul);
    const all = plainButton(t("hand.sug.use-all", "Use all"), () => useGhosts(open.map((g) => g.key)), "use-all");
    all.disabled = !open.length || !canEdit();
    sugOut.append(el("div", { class: "row-actions" }, all, plainButton(t("hand.sug.discard", "Dismiss"), () => {
      S.sug = null;
      draw();
    }, "sug-discard")));
  }

  function drawBar() {
    if (!editable) return;
    const d = mineDraft();
    const n = steps(d);
    const ok = canEdit();
    count.textContent = n ? t("hand.bar.count", "{n} changes not applied", { n }) : "";
    B.undo.disabled = !ok || !n;
    B.redo.disabled = !ok || !d?.undone.length;
    B.preview.disabled = !ok || !n;
    B.apply.disabled = !ok || !n;
    B.discard.disabled = !n || S.busy;
    for (const [name, btn] of Object.entries(B)) if (/^(align|dist|row$|col$)/.test(name)) btn.disabled = !ok || !S.picked.size;
    const st = S.detail?.state;
    const eff = S.detail?.eff;
    const mineGroup = ["person", "person_inside"].includes(eff);
    for (const name of ["suggest", "tidy", "stage"]) B[name].disabled = !ok || !!S.job;
    B["suggest-cancel"].hidden = !S.job;
    B.done.disabled = !S.detail || !mineGroup || st === "done" || S.busy;
    B.done.hidden = !S.detail || !mineGroup || st === "done";
    B.kicad.disabled = !S.cid || opts.info()?.mode !== "live";
    B.overlay.disabled = !S.cid || opts.info()?.mode !== "live";
    B.takeover.hidden = !(S.detail && eff === "ai" && st !== "done");
    B.reopen.hidden = !(S.detail && st === "done");
    B.ai.hidden = !(S.detail && mineGroup);
    if (S.picked.size === 1) {
      const p = poses()[[...S.picked][0]];
      if (p && rot.value !== String(p[2] / 1000) && document.activeElement !== rot) rot.value = String(p[2] / 1000);
    }
  }

  /** A redraw replaces the part nodes, which drops the focus of a part just clicked: the canvas takes it back, so keys (R, arrows) keep working. */
  function draw() {
    const had = !!canvas.contains?.(document.activeElement);
    drawNow();
    if (had && document.activeElement !== canvas && !canvas.contains?.(document.activeElement)) canvas.focus({ preventScroll: true });
  }

  function drawNow() {
    const d = S.detail;
    const ok = !!d && !!S.meta;
    empty.hidden = !!S.cid;
    stage.hidden = !ok;
    viewbar.hidden = !S.cid;
    bar.hidden = !S.cid;
    statebar.hidden = !S.cid;
    side.hidden = !S.cid;
    head.textContent = S.cid ? t("hand.view.title", "Group {id}", { id: S.cid }) : t("hand.view.none", "Placement");
    if (editable) canvas.setAttribute("aria-label", t("hand.view.canvas-edit", "Group {label}: placement editor", { label: opts.groupRow?.(S.cid)?.label || S.cid || "" }));
    if (!S.cid) {
      clear(bin);
      stateEl.textContent = "";
      return;
    }
    const eff = d?.eff;
    const state = d ? (d.state ? stateText(handRootState({ state: d.state })) : null) : null;
    stateEl.textContent = [
      S.error,
      d && eff === "ai" ? t("hand.view.ai", "This group is placed by the AI.") : "",
      d && state === stateText("done") ? t("hand.view.done", "This group is placed.") : "",
      d && !editable ? t("hand.view.readonly", "Read only: this view does not move parts.") : "",
    ].filter(Boolean).join(" ");
    drawBar();
    if (!ok) return;
    const vm = model();
    if (!vm) return;
    Object.assign(stage.style, { left: `${vm.stage.left}px`, top: `${vm.stage.top}px`, width: `${vm.stage.width}px`, height: `${vm.stage.height}px` });
    img.style.width = `${vm.stage.width}px`;
    img.style.height = `${vm.stage.height}px`;
    canvas.setAttribute("viewBox", `0 0 ${vm.stage.width} ${vm.stage.height}`);
    drawCanvas(vm);
    drawBin(vm);
    drawSide();
  }

  // ---- the pointer and the keyboard ----------------------------------------------------------------------------

  const keyOfTarget = (node) => {
    for (let n = node; n; n = n.parentNode) {
      const k = n.getAttribute?.("data-key");
      if (k) return k;
    }
    return null;
  };
  const canvasPoint = (e) => {
    const r = canvas.getBoundingClientRect?.() ?? { left: 0, top: 0 };
    return [(e.clientX ?? 0) - r.left, (e.clientY ?? 0) - r.top];
  };
  /** A pointer position as board nm: one Math.round each. */
  function toBoardNm(e) {
    const [px, py] = canvasPoint(e);
    const [x, y] = pictureToBoard(S.meta, px, py, S.vm.stage.width);
    return [Math.round(x * NM), Math.round(y * NM)];
  }
  const snapTo = (v, e) => (e?.altKey ? Math.round(v) : handSnap(v, S.grid));

  function cancelDrag() {
    const had = !!(S.drag || S.band || S.panDrag);
    S.drag = null;
    S.band = null;
    S.panDrag = null;
    if (had) draw();
  }

  canvas.addEventListener("pointerdown", (e) => {
    if (!S.cid || !S.meta || !S.vm) return;
    const key = keyOfTarget(e.target);
    canvas.setPointerCapture?.(e.pointerId);
    if (e.button === 1 || S.space) {
      S.panDrag = { x: e.clientX ?? 0, y: e.clientY ?? 0, from: { ...S.pan } };
      return;
    }
    if (key && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
      if (!canEdit()) return;
      if (isLocked(key)) {
        say(t("hand.gesture.locked", "{refs}: locked in KiCad, so it does not move.", { refs: refOf(key) }));
        return;
      }
      if (!S.picked.has(key)) {
        const m = memberOf(key);
        S.picked = new Set(blockKeys(m ?? {}) ?? [key]);
      }
      say("");
      const ks = movable(pickedKeys());
      const now = poses();
      S.drag = { anchor: key, start: toBoardNm(e), cx: e.clientX ?? 0, cy: e.clientY ?? 0, keys: ks, from: Object.fromEntries(ks.map((k) => [k, now[k]])), poses: {}, far: false };
      return;
    }
    if (!key) {
      const [x, y] = canvasPoint(e);
      S.band = { x0: x, y0: y, x1: x, y1: y, add: !!(e.shiftKey || e.ctrlKey || e.metaKey), toggle: !!(e.ctrlKey || e.metaKey) };
    }
  });

  canvas.addEventListener("pointermove", (e) => {
    if (S.panDrag) {
      S.pan = { x: S.panDrag.from.x + (e.clientX ?? 0) - S.panDrag.x, y: S.panDrag.from.y + (e.clientY ?? 0) - S.panDrag.y };
      draw();
    } else if (S.drag) {
      const dr = S.drag;
      const now = toBoardNm(e);
      const a = dr.from[dr.anchor];
      if (!a) return;
      const ox = snapTo(a[0] + now[0] - dr.start[0], e) - a[0];
      const oy = snapTo(a[1] + now[1] - dr.start[1], e) - a[1];
      dr.far = dr.far || Math.hypot((e.clientX ?? 0) - dr.cx, (e.clientY ?? 0) - dr.cy) > DRAG_PX;
      dr.poses = Object.fromEntries(dr.keys.map((k) => [k, [dr.from[k][0] + ox, dr.from[k][1] + oy, dr.from[k][2]]]));
      draw();
    } else if (S.band) {
      [S.band.x1, S.band.y1] = canvasPoint(e);
      draw();
    }
  });

  canvas.addEventListener("pointerup", () => {
    if (S.panDrag) {
      S.panDrag = null;
      return;
    }
    if (S.drag) {
      const { poses: moves, far } = S.drag;
      S.drag = null;
      S.suppress = far;
      if (Object.keys(moves).length && !push("move", moves)) draw();
      else if (!Object.keys(moves).length) draw();
      return;
    }
    if (S.band) {
      const b = S.band;
      S.band = null;
      const small = Math.hypot(b.x1 - b.x0, b.y1 - b.y0) <= DRAG_PX;
      if (small) {
        if (!b.add) {
          S.picked = new Set();
          S.marked = new Set();
        }
        draw();
        return;
      }
      const w = S.vm.stage.width;
      const p = pictureToBoard(S.meta, b.x0, b.y0, w);
      const q = pictureToBoard(S.meta, b.x1, b.y1, w);
      const box = [Math.min(p[0], q[0]), Math.min(p[1], q[1]), Math.max(p[0], q[0]), Math.max(p[1], q[1])];
      const hit = effRows().filter((m) => m.t === "m" && Array.isArray(m.box_mm)
        && m.box_mm[0] < box[2] && m.box_mm[2] > box[0] && m.box_mm[1] < box[3] && m.box_mm[3] > box[1]).map(keyOfRow);
      const next = b.toggle ? new Set(S.picked) : b.add ? new Set(S.picked) : new Set();
      for (const k of hit) (b.toggle && next.has(k) ? next.delete(k) : next.add(k));
      S.picked = next;
      draw();
    }
  });
  canvas.addEventListener("pointercancel", () => cancelDrag());
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault?.();
    scaleBy(e.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP);
  });
  canvas.addEventListener("dragover", (e) => e.preventDefault?.());
  canvas.addEventListener("drop", (e) => {
    e.preventDefault?.();
    const k = S.binDrag ?? e.dataTransfer?.getData?.("text/plain");
    S.binDrag = null;
    if (!k || !S.vm || !canEdit() || !memberOf(k)) return;
    const [x, y] = toBoardNm(e);
    placeAt(k, handSnap(x, S.grid), handSnap(y, S.grid));
  });

  // ---- placement colour map: it only shows; a click on a cell places the part as a drag would ----
  const mapSig = () => {
    const d = mineDraft();
    return `${S.detail?.state_hash ?? ""}|${JSON.stringify(d ? handActions(d) : [])}`;
  };
  const mapIsStale = () => !!S.map && (S.map.sig !== mapSig() || mapStale(S.map.view, S.map.view.state_hash, S.map.view.draft_hash ?? ""));
  function hideMap() {
    if (!S.map) return false;
    S.map = null;
    draw();
    return true;
  }
  function mapPick(c, v) {
    const key = S.map?.key;
    if (!key || !canEdit()) return;
    const [x, y] = mapCellCentre(v, c.col, c.row);
    placeAt(key, x, y);
  }
  async function toggleMap() {
    if (S.map && !mapIsStale()) return void hideMap();
    const ks = movable(pickedKeys());
    if (ks.length !== 1 || !S.cid || S.mapBusy) return say(t("map.hand.one", "Pick exactly one part to see where it can go."));
    const key = ks[0];
    const body = { ref: refOf(key), cluster: S.cid };
    const d = mineDraft();
    const actions = d ? handActions(d) : [];
    if (actions.length) {
      body.actions = actions;
      if (d.base_state_hash) body.expected_state_hash = d.base_state_hash;
    }
    if (S.vm?.bin?.some((m) => (m.key ?? m.sid) === key)) {
      const st = S.vm.stage;
      const [x, y] = pictureToBoard(S.meta, vp().w / 2 - st.left, vp().h / 2 - st.top, st.width);
      body.centre_nm = [Math.round(x * NM), Math.round(y * NM)];
    }
    const sig = mapSig();
    S.mapBusy = true;
    say("");
    const r = await fetchMap(opts.api, sid(), body);
    S.mapBusy = false;
    if (r.view) S.map = { view: r.view, key, cid: S.cid, sig };
    else {
      S.map = null;
      say(r.text);
    }
    draw();
  }

  function placeAt(key, x, y) {
    if (isLocked(key)) return say(t("hand.gesture.locked", "{refs}: locked in KiCad, so it does not move.", { refs: refOf(key) }));
    const rotNow = poses()[key]?.[2] ?? 0;
    S.picked = new Set([key]);
    say("");
    if (!push("place", { [key]: [x, y, rotNow] })) draw();
  }
  function placeAtCentre(key) {
    if (!canEdit() || !S.vm) return;
    const st = S.vm.stage;
    const [x, y] = pictureToBoard(S.meta, vp().w / 2 - st.left, vp().h / 2 - st.top, st.width);
    placeAt(key, handSnap(Math.round(x * NM), S.grid), handSnap(Math.round(y * NM), S.grid));
  }

  const ARROWS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  canvas.addEventListener("keydown", (e) => {
    const k = e.key;
    const mod = e.ctrlKey || e.metaKey;
    let handled = true;
    if (k === "Escape") {
      if (S.drag || S.band || S.panDrag) cancelDrag();
      else if (S.map) hideMap();
      else if (S.picked.size) {
        S.picked = new Set();
        draw();
      } else handled = false;
    } else if (mod && k === "Enter") {
      if (editable) apply();
    } else if (mod && (k === "z" || k === "Z")) {
      if (e.shiftKey) redo();
      else undo();
    } else if (mod && (k === "y" || k === "Y")) {
      redo();
    } else if (mod || e.altKey) {
      handled = false;
    } else if (k === "m" || k === "M") {
      toggleMap();
    } else if (!editable) {
      handled = false;
    } else if (k === "r" || k === "R") {
      turnPicks(e.shiftKey ? -90000 : 90000);
    } else if (ARROWS[k]) {
      const step = S.grid * (e.shiftKey ? 10 : 1);
      const mirror = S.meta?.frame?.mirror ? -1 : 1;
      nudge(ARROWS[k][0] * step * mirror, ARROWS[k][1] * step);
    } else if (k === "[" || k === "]") {
      const next = handStepPick(effRows().filter((r) => r.t === "m"), [...S.picked][0], k === "]" ? 1 : -1);
      if (next) pick(next);
    } else if (k === "f" || k === "F") {
      say(t("hand.gesture.flip", "Flip the part in KiCad (Edit in KiCad): copperlint cannot undo a side change in one step yet."));
    } else if (k === " " && e.target === canvas) {
      S.space = true;
    } else {
      handled = false;
    }
    if (handled) {
      e.preventDefault?.();
      e.stopPropagation?.();
    }
  });
  canvas.addEventListener("keyup", (e) => {
    if (e.key === " ") S.space = false;
  });

  // ---- dialogs -------------------------------------------------------------------------------------------------

  /** A dialog with buttons `{id, text, value, def}`; resolves with the value of the one chosen (Esc: `cancel`). */
  function dialog(name, heading, body, buttons, cancel) {
    return new Promise((resolve) => {
      const btns = buttons.map((b) => {
        const x = el("button", { id: id(b.id), type: "button", text: b.text });
        x.addEventListener("click", () => end(b.value));
        return [b, x];
      });
      const dlg = el("div", { id: id(name), class: "hand-dlg", role: "dialog", "aria-modal": "true", "aria-labelledby": id(`${name}-t`) },
        el("h4", { id: id(`${name}-t`), text: heading }), ...body, el("div", { class: "row-actions" }, ...btns.map(([, x]) => x)));
      function end(v) {
        dlg.remove?.();
        resolve(v);
      }
      dlg.addEventListener("keydown", (e) => {
        if (e.key !== "Escape") return;
        e.preventDefault?.();
        e.stopPropagation?.();
        end(cancel);
      });
      dlgs.append(dlg);
      btns.find(([b]) => b.def)?.[1].focus?.();
    });
  }
  const list = (items) => el("ul", {}, ...items.map((text) => el("li", { text })));

  // ---- preview -------------------------------------------------------------------------------------------------

  const tooMany = () => say(t("hand.err.too-many", "The draft moves {n} parts; at most {max} can be applied at once. Apply part of it first.", { n: handActions(mineDraft()).length, max: HAND_MAX_ACTIONS }));
  const errText = (e) => `${e?.message ?? e}`;

  function schedulePreview() {
    clearTimeout(S.pvTimer);
    S.pvTimer = null;
    if (!hasDraft() || !S.cid) return;
    S.pvTimer = setTimeout(() => {
      S.pvTimer = null;
      runPreview(false);
    }, PREVIEW_MS);
  }

  async function runPreview(force) {
    clearTimeout(S.pvTimer);
    S.pvTimer = null;
    const d = mineDraft();
    if (!d || !d.steps.length || !S.cid) return;
    if (force) S.retried = false;
    if (S.pvBusy) {
      S.pvDirty = true;
      return;
    }
    const actions = handActions(d);
    if (!actions.length) return;
    if (actions.length > HAND_MAX_ACTIONS) return tooMany();
    S.pvBusy = true;
    const seq = S.pvSeq;
    try {
      const r = await opts.api.handPreview(sid(), { cluster: d.cluster, actions, expected_state_hash: d.base_state_hash ?? undefined });
      if (seq === S.pvSeq) {
        S.retried = false;
        S.pv = r;
        S.bad = new Set((r.violations?.new ?? []).flatMap((v) => v.refs ?? []));
        draw();
      }
    } catch (e) {
      if (seq === S.pvSeq) await actionError(e, () => runPreview(true));
    } finally {
      S.pvBusy = false;
      if (S.pvDirty) {
        S.pvDirty = false;
        runPreview(false);
      }
    }
  }

  /** The error of a preview or an Apply: a stale draft is checked again once; a closed group offers Discard. */
  async function actionError(e, retry) {
    const code = e?.code;
    if (code === "stale_state") {
      const how = await reconcile();
      if (how === "quiet" && !S.retried) {
        S.retried = true;
        opts.toast?.(t("hand.msg.rechecked", "The board changed; your draft was checked again."), false);
        retry();
      } else if (how === "dialog") {
        say(t("hand.msg.rechecked-ask", "The draft was checked against the board. Look at it, then Apply again."));
      }
      return;
    }
    if (code === "would_raise_hard") {
      const found = e.details?.new_hard ?? e.details?.findings ?? [];
      S.bad = new Set(found.flatMap((f) => f.refs ?? []));
      say(t("hand.err.raise", "Apply refused: it would raise HARD from {before} to {after}: {list}. Fix them in the draft, or move the parts in KiCad.", {
        before: e.details?.hard_before ?? "?", after: e.details?.hard_after ?? "?", list: found.slice(0, 8).map(findingText).join("; ") || errText(e),
      }));
      draw();
      return;
    }
    if (code === "kicad_busy") {
      sayWith(t("hand.err.busy", "KiCad is busy. Nothing was changed."), plainButton(t("hand.err.retry", "Try again"), () => apply(), "retry"));
      return;
    }
    if (code === "hand_scope" || code === "hand_group" || code === "person_only") {
      sayWith(t("hand.err.scope", "The group can no longer be edited here: {reason}", { reason: errText(e) }), plainButton(t("hand.bar.discard", "Discard"), () => discard(), "scope-discard"));
      return;
    }
    say(errText(e));
  }

  // ---- apply ---------------------------------------------------------------------------------------------------

  async function apply() {
    const d = mineDraft();
    if (!d || !d.steps.length || !canEdit()) return;
    const actions = handActions(d);
    if (!actions.length) return say(t("hand.msg.nothing", "The draft moves nothing."));
    if (actions.length > HAND_MAX_ACTIONS) return tooMany();
    S.busy = true;
    S.pvSeq++;
    say("");
    draw();
    let ok = false;
    try {
      const out = await opts.api.handApply(sid(), { cluster: d.cluster, actions, expected_state_hash: d.base_state_hash ?? undefined });
      if (out?.applied === false) {
        say(t("hand.msg.not-applied", "Nothing was applied."));
      } else {
        ok = true;
        S.retried = false;
        S.busy = false;
        S.sug = null;
        setDraft(null);
        say("");
        opts.toast?.(t("hand.apply.done", "Applied {n} moves (one KiCad undo step)", { n: actions.length }), false);
        await load(true);
        loadHandIndex();
      }
    } catch (e) {
      S.busy = false;
      await actionError(e, () => apply());
    } finally {
      S.busy = false;
      if (!ok) draw();
    }
  }

  // ---- a stale draft ---------------------------------------------------------------------------------------------

  /** Read the group again and lay the draft on the board as it is now. "quiet", "dialog" (the person chose) or "none". */
  function reconcile() {
    if (S.reconciling) return S.reconciling;
    S.reconciling = (async () => {
      const d = mineDraft();
      if (!d || !d.steps.length) return "none";
      await load(false, true);
      if (!S.detail || d !== mineDraft()) return "none";
      const hashes = { state: S.detail.state_hash, plan: S.detail.plan_hash };
      const st = handStale(d, S.detail.rows);
      if (st.quiet) {
        setDraft(handRebase(d, st.base, [], hashes));
        return "quiet";
      }
      const body = [];
      if (st.changed.length) {
        body.push(el("p", { text: t("hand.stale.moved", "These parts moved on the board since you started:") }));
        body.push(list(st.changed.map((c) => refOf(c.key))));
      }
      if (st.left.length) {
        body.push(el("p", { text: t("hand.stale.left", "These parts left the group and are dropped from the draft:") }));
        body.push(list(st.left));
      }
      const take = await dialog("stale-dlg", t("hand.stale.title", "The board changed"), body, [
        { id: "stale-mine", text: t("hand.stale.keep", "Keep mine"), value: "mine", def: true },
        { id: "stale-board", text: t("hand.stale.take", "Take the board's"), value: "board" },
      ], "mine");
      const cur = mineDraft();
      if (!cur) return "dialog";
      setDraft(handRebase(cur, st.base, take === "board" ? [...st.left, ...st.changed.map((c) => c.key)] : st.left, hashes));
      return "dialog";
    })().finally(() => {
      S.reconciling = null;
    });
    return S.reconciling;
  }

  // ---- suggest, tidy, stage --------------------------------------------------------------------------------------

  async function suggest(mode) {
    if (!canEdit() || S.job) return;
    say("");
    const d = mineDraft();
    const body = {
      cluster: S.cid, mode, seed: Math.max(0, Math.round(Number(seed.value) || 0)), may_move_mine: !!mine.checked,
      expected_state_hash: d?.base_state_hash ?? S.detail.state_hash ?? undefined,
    };
    try {
      const r = await opts.api.handSuggest(sid(), body);
      S.job = { id: r.job, mode, cid: S.cid };
      S.sug = null;
      draw();
      pollJob(r.job);
    } catch (e) {
      if (e?.code === "stale_state") await reconcile();
      else say(errText(e));
    }
  }

  async function pollJob(job) {
    clearTimeout(S.jobTimer);
    S.jobTimer = null;
    if (!S.job || S.job.id !== job) return;
    try {
      const j = await opts.api.job(sid(), job);
      if (!S.job || S.job.id !== job) return;
      if (j.status === "queued" || j.status === "running") {
        S.jobTimer = setTimeout(() => pollJob(job), JOB_MS);
        return;
      }
      const { mode, cid } = S.job;
      S.job = null;
      if (j.status === "done" && cid === S.cid) await gotResult(mode, j.result);
      else if (j.status === "failed") say(t("hand.sug.failed", "The suggestion failed: {error}", { error: j.error?.message ?? "" }));
      else if (j.status === "cancelled") say(t("hand.sug.cancelled", "The suggestion was cancelled."));
    } catch (e) {
      S.job = null;
      say(errText(e));
    }
    draw();
  }

  async function gotResult(mode, result) {
    const d = mineDraft();
    const start = result?.start_state_hash;
    if (d?.steps.length && start && d.base_state_hash && start !== d.base_state_hash) await reconcile();
    if (!S.detail) return;
    const base = mineDraft()?.base ?? handBaseOf(S.detail.rows);
    S.sug = { mode, result, ghosts: handGhosts(result, S.detail.rows, base) };
  }

  async function cancelSuggest() {
    const job = S.job;
    if (!job) return;
    clearTimeout(S.jobTimer);
    S.job = null;
    draw();
    try {
      await opts.api.cancelJob(sid(), job.id);
    } catch (e) {
      say(errText(e));
    }
  }

  /** Copy ghosts into the draft: one step for the keys given (locked parts stay). */
  function useGhosts(ks) {
    const s = S.sug;
    if (!s || !canEdit()) return;
    const chosen = s.ghosts.filter((g) => ks.includes(g.key) && !g.used);
    const ok = new Set(movable(chosen.map((g) => g.key)));
    const moves = Object.fromEntries(chosen.filter((g) => ok.has(g.key)).map((g) => [g.key, g.pose]));
    for (const g of chosen) if (ok.has(g.key)) g.used = true;
    if (!push("suggest", moves)) draw();
  }

  // ---- Done, Edit in KiCad, hand over ------------------------------------------------------------------------------

  async function done(anyway = false) {
    if (!S.detail || S.busy) return;
    if (hasDraft()) return say(t("hand.done.pending", "Apply or discard your draft before Done."));
    S.busy = true;
    say("");
    draw();
    try {
      const out = await opts.api.handDone(sid(), { cluster: S.cid, anyway, expected_plan_hash: S.detail.plan_hash, expected_state_hash: S.detail.state_hash });
      const held = (out?.hold ?? []).length;
      const freed = (out?.release ?? []).length;
      const parts = [
        held ? t("hand.done.held", "{n} parts are now held", { n: held }) : "",
        freed ? t("hand.done.released", "{n} holds released", { n: freed }) : "",
      ].filter(Boolean);
      opts.toast?.(parts.length ? `${t("hand.done.ok", "Group done")}: ${parts.join(", ")}` : t("hand.done.ok", "Group done"), false);
      S.busy = false;
      S.sug = null;
      await load(true);
      loadHandIndex();
    } catch (e) {
      S.busy = false;
      if (e?.code === "hand_hard") {
        S.busy = false;
        const found = e.details?.findings ?? [];
        const go = await dialog("done-dlg", t("hand.done.hard-title", "HARD findings touch this group"), [
          list(found.slice(0, 20).map(findingText)),
          el("p", { class: "muted", text: t("hand.done.hard-note", "Done anyway keeps these findings in the report.") }),
        ], [
          { id: "done-anyway", text: t("hand.done.anyway", "Done anyway"), value: true },
          { id: "done-keep", text: t("hand.done.keep", "Keep working"), value: false, def: true },
        ], false);
        if (go) await done(true);
      } else if (e?.code === "hand_incomplete") {
        say(t("hand.done.incomplete", "Not every part is placed: {refs}. Place them first.", { refs: refList(e.details?.refs) }));
      } else if (["stale_state", "stale_plan"].includes(e?.code)) {
        await load(false, true);
        say(t("hand.done.stale", "The board or the plan changed meanwhile. Check the group, then press Done again."));
      } else {
        say(errText(e));
      }
    } finally {
      S.busy = false;
      draw();
    }
  }

  async function editInKicad() {
    if (!S.cid) return;
    try {
      await opts.api.select(sid(), { cluster: S.cid, zoom: true });
    } catch (e) {
      say(errText(e));
    }
  }
  async function showOverlay() {
    if (!S.cid) return;
    try {
      await opts.api.assemblyOverlays(sid(), { show: true, focus: S.cid });
    } catch (e) {
      say(errText(e));
    }
  }

  async function setState(to) {
    if (!S.cid) return;
    try {
      await opts.api.handState(sid(), { cluster: S.cid, to });
      opts.toast?.(to === "ai" ? t("hand.state.to-ai", "The AI places this group now.") : t("hand.state.to-open", "You place this group now."), false);
      await load(true);
      loadHandIndex();
    } catch (e) {
      say(errText(e));
    }
  }
  async function letAi() {
    if (!S.detail) return;
    const n = S.detail.counts?.held ?? 0;
    const yes = await dialog("ai-dlg", t("hand.ai.title", "Let the AI place this group?"), [
      el("p", { text: t("hand.ai.confirm", "Your holds on {n} parts stay; release them in Controls if the AI should move them.", { n }) }),
    ], [
      { id: "ai-yes", text: t("hand.ai.yes", "Let the AI place it"), value: true },
      { id: "ai-no", text: t("hand.ai.no", "Cancel"), value: false, def: true },
    ], false);
    if (yes) await setState("ai");
  }

  // ---- reading -----------------------------------------------------------------------------------------------------

  async function load(initial = false, noReconcile = false) {
    const cid = S.cid;
    const sidNow = sid();
    if (!cid || !sidNow) return;
    const seq = ++S.seq;
    try {
      const detail = await opts.api.assembly(sidNow, "hand", { cluster: cid });
      if (seq !== S.seq) return;
      const sideNow = (detail.rows ?? []).filter((r) => r.t === "m" && r.side === 1).length > (detail.counts?.members ?? 0) / 2 ? "bottom" : "top";
      const [meta, shapes] = await Promise.all([
        opts.api.boardMeta(sidNow, sideNow).catch(() => null),
        opts.api.assemblyShapes(sidNow, cid).then((s) => s.shapes ?? []).catch(() => []),
      ]);
      if (seq !== S.seq) return;
      S.error = "";
      S.detail = detail;
      S.meta = meta;
      S.shapes = shapes;
      if (initial || !S.base || S.base.cid !== cid) S.base = { cid, hard: detail.local?.hard ?? 0, soft: detail.local?.soft ?? 0 };
      const memberKeys = (detail.rows ?? []).filter((r) => r.t === "m").map((r) => r.key ?? r.sid ?? r.ref).sort().join(",");
      const key = `${sidNow}|${cid}|${sideNow}|${(detail.state_hash ?? "").slice(0, 12)}|${memberKeys}`;
      if (key !== S.sidKey) {
        S.sidKey = key;
        S.side = sideNow;
        img.src = opts.api.boardSvgUrl(sidNow, { side: sideNow, width: 1400, v: `${(detail.state_hash ?? "").slice(0, 12)}${(detail.plan_hash ?? "").slice(0, 12)}`, omit: cid });
      }
      S.lastAt = Date.now();
    } catch (e) {
      if (seq !== S.seq) return;
      S.error = t("hand.msg.error", "Could not read the group: {error}", { error: String(e?.message ?? e) });
      S.detail = null;
    }
    draw();
    const d = mineDraft();
    if (!noReconcile && S.detail && d?.steps.length && (d.base_state_hash !== S.detail.state_hash || d.base_plan_hash !== S.detail.plan_hash)) reconcile();
  }

  function refresh() {
    if (!S.cid) return;
    const wait = REFRESH_MS - (Date.now() - S.lastAt);
    if (wait > 0) {
      if (!S.timer) {
        S.timer = setTimeout(() => {
          S.timer = null;
          load();
        }, wait);
      }
      return;
    }
    load();
  }

  function openNow(cid) {
    S.cid = cid;
    S.detail = null;
    S.picked = new Set();
    S.marked = new Set();
    S.kicad = new Set();
    S.base = null;
    S.mode = "group";
    S.scale = 1;
    S.pan = { x: 0, y: 0 };
    S.lastAt = 0;
    S.sidKey = "";
    S.sug = null;
    S.pv = null;
    S.bad = new Set();
    S.drag = null;
    S.band = null;
    S.job = null;
    clearTimeout(S.jobTimer);
    clearTimeout(S.pvTimer);
    S.pvSeq++;
    say("");
    draw();
    return cid ? load(true) : Promise.resolve();
  }

  /**
   * Switch to a group; the promise settles once its first read has been drawn (a read error is shown, not thrown).
   * With a draft for another group, the person chooses first: Apply, Discard or Stay.
   */
  function open(cid) {
    if (cid === S.cid && !S.opening) return Promise.resolve();
    const run = async () => {
      if (cid === S.cid) return;
      const d = cid ? draftNow() : null;
      if (d && d.steps.length && d.cluster !== cid) {
        const pick_ = await dialog("switch-dlg", t("hand.switch.title", "You have a draft for {id}", { id: opts.groupRow?.(d.cluster)?.label || d.cluster }), [
          el("p", { text: t("hand.switch.text", "{n} changes are not applied. Apply them, discard them, or stay on that group.", { n: d.steps.length }) }),
        ], [
          { id: "switch-apply", text: t("hand.bar.apply", "Apply"), value: "apply" },
          { id: "switch-discard", text: t("hand.bar.discard", "Discard"), value: "discard" },
          { id: "switch-stay", text: t("hand.switch.stay", "Stay"), value: "stay", def: true },
        ], "stay");
        if (pick_ === "stay") return;
        if (pick_ === "discard") {
          if (S.cid === d.cluster) setDraft(null);
          else {
            S.draft = null;
            try {
              store?.removeItem(DRAFT_KEY + sid());
            } catch { /* storage may be disabled */ }
            unloadArm();
            opts.onDraft?.();
          }
        } else {
          if (S.cid !== d.cluster) await openNow(d.cluster);
          await apply();
          if (hasDraft()) return;
        }
      }
      await openNow(cid);
    };
    const p = (S.opening ?? Promise.resolve()).then(run).finally(() => {
      if (S.opening === p) S.opening = null;
    });
    S.opening = p;
    return p;
  }

  function kicadSelection(data) {
    const ids = data?.ids ?? [];
    const mineKeys = handSelected(members(), ids, data?.refs ?? []);
    S.kicad = new Set(mineKeys);
    if (!mineKeys.length && S.follow && ids.length && !hasDraft()) {
      const cid = opts.groupOf?.(ids[0]);
      if (cid && cid !== S.cid) {
        open(cid);
        return;
      }
    }
    draw();
  }

  const api = {
    open,
    current: () => S.cid,
    hasDraft,
    pickPart(key) {
      if (S.opening) {
        S.opening.then(() => {
          if (memberOf(key)) pick(key, { toTree: false });
        });
        return;
      }
      pick(key, { toTree: false });
    },
    refresh,
    kicadSelection,
    focusCanvas: () => canvas.focus?.(),
    detail: () => S.detail,
    destroy() {
      clearTimeout(S.timer);
      clearTimeout(S.pvTimer);
      clearTimeout(S.jobTimer);
      S.seq++;
      S.pvSeq++;
      if (S.unload) win?.removeEventListener("beforeunload", S.unload);
      S.unload = null;
      X.panes.delete(api);
      root.remove?.();
    },
  };
  X.panes.add(api);
  readDraft();
  unloadArm();
  draw();
  return api;
}

// ---- the Hand tab ------------------------------------------------------------------------------------------------

/** `deps`: api, sid(), info(), toast, setTab, tree: {mountTree, fetchTree}, checkText. Called once. */
export function initHand(deps) {
  X.deps = deps;
  const groupRow = (cid) => X.rows.find((r) => r.t === "c" && r.id === cid);
  const groupOf = (key) => {
    const p = X.rows.find((r) => r.t === "p" && (r.key ?? r.sid) === key);
    return p?.in ? handTarget(X.byId, p).cid : null;
  };
  X.tree = deps.tree.mountTree($("hand-tree"), {
    idPrefix: "handt", label: t("hand.tree.label", "Groups and parts"), rows: () => handTreeOrder(X.rows, X.head?.rows ?? []),
    collapsed: X.collapsed, showParts: true, pickable: false, draggable: false, columns: handColumns(),
    onRowClick: (row) => rowOpen(row, false),
    onRowActivate: (row) => rowOpen(row, true),
  });
  X.pane = mountPane($("hand-host"), {
    idPrefix: "hand", api: deps.api, sid: deps.sid, info: deps.info, toast: deps.toast, groupRow, groupOf, checkText: deps.checkText,
    onPickPart: (key) => markRow(key), onDraft: () => drawTab(),
  });
  function markRow(key) {
    const row = X.rows.find((r) => r.t === "p" && (r.key ?? r.sid) === key);
    if (!row) return;
    X.collapsed.delete(row.in);
    X.tree.setPicks({ parts: [key] });
    X.tree.focus(key);
  }
  async function rowOpen(row, focus) {
    const target = row.t === "h" ? null : handTarget(X.byId, row);
    if (!target) return;
    await X.pane.open(target.cid);
    if (X.pane.current() !== target.cid) return; // the person chose to stay on the group with a draft
    if (target.part) X.pane.pickPart(target.part);
    if (focus) X.pane.focusCanvas();
  }
  onHandIndex(() => {
    drawTab();
    X.tree.update();
  });
}

async function loadTreeRows() {
  const id = X.deps.sid();
  if (!id || X.deps.info()?.mode === "report") return;
  try {
    const doc = await X.deps.tree.fetchTree(X.deps.api, id);
    if (id !== X.deps.sid()) return;
    X.rows = doc.rows ?? [];
    X.treeHead = doc.head;
  } catch {
    X.rows = [];
  }
  X.tree.update();
  drawTab();
}

/** The labels, the count and the waiting line of the Hand tab and its tab button. */
function drawTab() {
  if (!X.deps) return;
  const info = X.deps.info();
  const report = !info || info.mode === "report";
  $("tab-hand").hidden = report;
  const open = handOpenRoots();
  const base = t("tabs.hand", "Hand placement");
  const mark = [...X.panes].some((p) => p.hasDraft()) ? " \u2022" : "";
  $("tab-hand").textContent = `${open.length ? `${base} ${open.length}` : base}${mark}`;
  $("hand-nosession").hidden = !report;
  $("hand-loading").hidden = report || X.settled || !!X.head; // not read yet: say so, do not claim there is no plan
  $("hand-none").hidden = report || !X.settled || !!X.head;
  $("hand-none").textContent = X.error && X.error !== "no_plan" ? t("hand.msg.error", "Could not read the group: {error}", { error: X.error })
    : t("hand.msg.no-plan", "There is no assembly plan yet. Make one in the Plan tab first.");
  $("hand-body").hidden = report || !X.head;
  $("hand-head").hidden = report || !X.head;
  $("hand-count").textContent = open.length === 0 ? t("hand.head.none", "No group waits for you.")
    : open.length === 1 ? t("hand.head.one", "1 group to place") : t("hand.head.many", "{n} groups to place", { n: open.length });
  const waiting = !!X.head?.waiting;
  const first = open[0];
  const label = first ? (X.rows.find((r) => r.t === "c" && r.id === first.id)?.label || first.id) : "";
  $("hand-wait").hidden = !waiting;
  $("hand-wait").textContent = waiting ? t("hand.head.wait", "The run waits for you: place {label} in Hand placement", { label }) : "";
  if (waiting && !X.wasWaiting) X.deps.toast(t("hand.head.wait", "The run waits for you: place {label} in Hand placement", { label }), false);
  X.wasWaiting = waiting;
}

/** Called by the window after a tab change and after every redraw. */
export function renderHand() {
  if (!X.deps) return;
  const id = X.deps.sid();
  if (id !== X.sid) {
    X.sid = id;
    X.rows = [];
    X.head = null;
    X.byId = new Map();
    X.settled = false;
    X.error = "";
    X.wasWaiting = false;
    X.pane.open(null);
    loadHandIndex();
    loadTreeRows();
  }
  drawTab();
  if ($("p-hand").hidden) return;
  loadHandIndex();
  loadTreeRows();
  X.pane.refresh();
}

/** Window events: a change of the board or the plan reads the index and the open groups again. */
export function handEvent(type, data) {
  if (!X.deps) return;
  if (type === "selection" && data.session === X.deps.sid() && data.origin !== "ui") {
    for (const p of X.panes) p.kicadSelection(data);
    return;
  }
  const mine = data?.session === X.deps.sid();
  if (type === "resync" || (mine && ["state", "txn", "assembly", "user_changes"].includes(type))) {
    clearTimeout(X.timer);
    X.timer = setTimeout(() => {
      loadHandIndex();
      for (const p of X.panes) p.refresh();
      if (type === "assembly" || type === "resync") loadTreeRows();
    }, 50);
  }
}

export { handTreeOrder };
