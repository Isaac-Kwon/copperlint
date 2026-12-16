// The placement pane (read only) and the Hand tab. The pane shows one group of the assembly plan on the board picture:
// zoomed to the group, the other parts dimmed, the group's ratsnest and arrows to pads outside it, its findings and
// local score. The pane lives beside the Plan tab's tree (toggle "Placement") and in the Hand tab; both use the tree
// component of plan.js (`mountTree`, handed in by `initHand`), so this module does not import plan.js. Pure parts
// are in pure.js (handTreeOrder, handZoomBox, handDimSet, handRatsnest, handExtArrows ...).
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import {
  boxOnPicture, handBin, handBoardBox, handDimSet, handExtArrows, handRatsnest, handRootState, handSelected,
  handTreeOrder, handZoomBox, handZoomStage, fpPolygon, pictureToBoard, pointOnPicture,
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
  try {
    const doc = id && X.deps.info()?.mode !== "report" ? await X.deps.api.assembly(id, "hand") : null;
    if (id !== X.deps.sid()) return;
    X.error = "";
    setIndex(doc);
  } catch (e) {
    if (id !== X.deps.sid()) return;
    setIndex(null);
    X.error = e?.code === "no_plan" ? "no_plan" : String(e?.message ?? e);
  } finally {
    X.loading = false;
  }
  for (const fn of [...X.listeners]) fn();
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
  const stage = { width, left: st.vp.w / 2 - (st.vp.w / 2 - base.left) * s, top: st.vp.h / 2 - (st.vp.h / 2 - base.top) * s };
  const [, , vw, vh] = meta.frame.view_box;
  stage.height = (width * vh) / vw;
  const a = pictureToBoard(meta, -stage.left, -stage.top, width);
  const b = pictureToBoard(meta, st.vp.w - stage.left, st.vp.h - stage.top, width);
  const view = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])];
  const keys = new Set(members.map((m) => m.key ?? m.sid));
  const bad = new Set((detail.findings ?? []).flatMap((f) => f.refs ?? []));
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

/**
 * `opts`: idPrefix, api, sid() , info(), toast(text, bad), onPickPart(key), groupRow(cid) (the tree row of a group),
 * checkText(code), groupOf(key) (the group a KiCad-selected part opens), readOnly. Returns
 * {open(cid), current(), hasDraft(), pickPart(key), refresh(), kicadSelection(data), focusCanvas(), destroy()}.
 */
export function mountPane(container, opts) {
  const P = opts.idPrefix;
  const id = (n) => `${P}-${n}`;
  const S = {
    cid: null, detail: null, meta: null, shapes: [], picked: new Set(), marked: new Set(), kicad: new Set(), base: null,
    mode: "group", scale: 1, seq: 0, timer: null, lastAt: 0, error: "", side: "top", follow: true, sidKey: "",
  };
  const button = (name, text, fn) => {
    const b = el("button", { id: id(name), type: "button", text });
    b.addEventListener("click", fn);
    return b;
  };
  const msg = el("p", { id: id("msg"), class: "muted", role: "status", "aria-live": "polite" });
  const head = el("h3", { id: id("title") });
  const follow = el("input", { id: id("follow"), type: "checkbox" });
  follow.checked = true;
  follow.addEventListener("change", () => {
    S.follow = follow.checked;
  });
  const bar = el("div", { id: id("bar"), class: "row-actions" },
    button("zoom-group", t("hand.view.zoom-group", "Zoom to group"), () => zoom("group")),
    button("zoom-board", t("hand.view.zoom-board", "Whole board"), () => zoom("board")),
    button("zoom-in", t("hand.view.zoom-in", "Zoom in"), () => scaleBy(ZOOM_STEP)),
    button("zoom-out", t("hand.view.zoom-out", "Zoom out"), () => scaleBy(1 / ZOOM_STEP)),
    el("label", { class: "chk" }, follow, " ", el("span", { text: t("hand.view.follow", "Follow the KiCad selection") })));
  const img = el("img", { id: id("img"), class: "hand-img", alt: "", draggable: "false" });
  const canvas = svg("svg", { id: id("canvas"), class: "hand-canvas", tabindex: "0", role: "group", "aria-label": t("hand.view.canvas", "Parts of the group") });
  const stage = el("div", { id: id("stage"), class: "hand-stage" }, img, canvas);
  const empty = el("p", { class: "muted hand-empty", text: t("hand.view.empty", "Pick a group in the tree to see it here.") });
  const view = el("div", { id: id("view"), class: "hand-view" }, stage, empty);
  const bin = el("div", { id: id("bin"), class: "hand-bin", role: "listbox", "aria-label": t("hand.bin.title", "Parts off the board") });
  const score = el("p", { id: id("score") });
  const findings = el("div", { id: id("findings") });
  const part = el("div", { id: id("part") });
  const note = el("div", { id: id("note"), class: "muted" });
  const side = el("div", { id: id("side"), class: "hand-side" }, score, findings, part, note);
  const root = el("section", { id: id("pane"), class: "hand-pane", "aria-labelledby": id("title") }, head, bar, msg, view, bin, side);
  container.append(root);

  img.onerror = () => {
    img.hidden = true;
    msg.textContent = t("hand.view.nopic", "The board picture is not available.");
  };
  img.onload = () => {
    img.hidden = false;
  };

  const vp = () => ({ w: view.clientWidth || 600, h: view.clientHeight || 400 });
  const model = () => (S.detail && S.meta ? handViewModel(S.detail, S.meta, S.shapes, {
    vp: vp(), mode: S.mode, scale: S.scale, picked: new Set([...S.picked, ...S.marked]), kicad: S.kicad, outline: opts.info()?.board?.outline_bbox_mm,
  }) : null);

  function zoom(mode) {
    S.mode = mode;
    S.scale = 1;
    draw();
  }
  function scaleBy(k) {
    S.scale = Math.min(16, Math.max(0.25, S.scale * k));
    draw();
  }

  function say(text) {
    msg.textContent = text ?? "";
  }

  function members() {
    return (S.detail?.rows ?? []).filter((r) => r.t === "m");
  }

  function pick(key, { toTree = true } = {}) {
    if (!key) return;
    S.picked = new Set([key]);
    S.marked = new Set();
    draw();
    if (toTree) opts.onPickPart?.(key);
  }

  function markFinding(f) {
    const refs = new Set(f.refs ?? []);
    S.marked = new Set(members().filter((m) => refs.has(m.ref)).map((m) => m.key ?? m.sid));
    S.picked = new Set(S.marked);
    draw();
  }

  const rect = (b, attrs, ...kids) => svg("rect", { x: b.left, y: b.top, width: b.width, height: b.height, ...attrs }, ...kids);

  function drawMember(m, vm, W) {
    const k = m.k;
    const cls = ["hand-part", m.picked ? "picked" : "", m.kicad ? "kicad" : "", m.bad ? "bad" : "", m.held ? "held" : "", m.locked ? "locked" : ""].filter(Boolean).join(" ");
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
      label.textContent = m.ref;
      g.append(label);
    }
    g.append(title([m.ref, m.value, m.held ? t("hand.side.held", "held") : "", m.locked ? t("hand.side.locked", "locked") : ""].filter(Boolean).join(" ")));
    g.addEventListener("click", () => pick(k));
    g.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      e.preventDefault();
      pick(k);
    });
    return g;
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
        type: "button", role: "option", class: "hand-bin-item", "aria-selected": String(S.picked.has(k)),
        text: [m.ref, m.value, m.pkg ?? pkg.get(k)].filter(Boolean).join("  "),
      });
      o.addEventListener("click", () => pick(k));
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
    const one = members().find((m) => S.picked.has(m.key ?? m.sid));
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
  }

  function draw() {
    const d = S.detail;
    const ok = !!d && !!S.meta;
    empty.hidden = !!S.cid;
    stage.hidden = !ok;
    bar.hidden = !S.cid;
    side.hidden = !S.cid;
    head.textContent = S.cid ? t("hand.view.title", "Group {id}", { id: S.cid }) : t("hand.view.none", "Placement");
    if (!S.cid) {
      clear(bin);
      say("");
      return;
    }
    const eff = d?.eff;
    const state = d ? (d.state ? stateText(handRootState({ state: d.state })) : null) : null;
    const text = [
      S.error,
      d && eff === "ai" ? t("hand.view.ai", "This group is placed by the AI.") : "",
      d && state === stateText("done") ? t("hand.view.done", "This group is placed.") : "",
      d ? t("hand.view.readonly", "Read only: this view does not move parts.") : "",
    ].filter(Boolean).join(" ");
    say(text);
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

  async function load(initial = false) {
    const cid = S.cid;
    const sid = opts.sid();
    if (!cid || !sid) return;
    const seq = ++S.seq;
    try {
      const detail = await opts.api.assembly(sid, "hand", { cluster: cid });
      if (seq !== S.seq) return;
      const sideNow = (detail.rows ?? []).filter((r) => r.t === "m" && r.side === 1).length > (detail.counts?.members ?? 0) / 2 ? "bottom" : "top";
      const [meta, shapes] = await Promise.all([
        opts.api.boardMeta(sid, sideNow).catch(() => null),
        opts.api.assemblyShapes(sid, cid).then((s) => s.shapes ?? []).catch(() => []),
      ]);
      if (seq !== S.seq) return;
      S.error = "";
      S.detail = detail;
      S.meta = meta;
      S.shapes = shapes;
      if (initial || !S.base || S.base.cid !== cid) S.base = { cid, hard: detail.local?.hard ?? 0, soft: detail.local?.soft ?? 0 };
      const memberKeys = (detail.rows ?? []).filter((r) => r.t === "m").map((r) => r.key ?? r.sid ?? r.ref).sort().join(",");
      const key = `${sid}|${cid}|${sideNow}|${(detail.state_hash ?? "").slice(0, 12)}|${memberKeys}`;
      if (key !== S.sidKey) {
        S.sidKey = key;
        S.side = sideNow;
        img.src = opts.api.boardSvgUrl(sid, { side: sideNow, width: 1400, v: `${(detail.state_hash ?? "").slice(0, 12)}${(detail.plan_hash ?? "").slice(0, 12)}`, omit: cid });
      }
      S.lastAt = Date.now();
    } catch (e) {
      if (seq !== S.seq) return;
      S.error = t("hand.msg.error", "Could not read the group: {error}", { error: String(e?.message ?? e) });
      S.detail = null;
    }
    draw();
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

  /** Switch to a group; the promise settles once its first read has been drawn (a read error is shown, not thrown). */
  function open(cid) {
    if (cid === S.cid) return Promise.resolve();
    S.cid = cid;
    S.detail = null;
    S.picked = new Set();
    S.marked = new Set();
    S.kicad = new Set();
    S.base = null;
    S.mode = "group";
    S.scale = 1;
    S.lastAt = 0;
    S.sidKey = "";
    draw();
    return cid ? load(true) : Promise.resolve();
  }

  function kicadSelection(data) {
    const ids = data?.ids ?? [];
    const mine = handSelected(members(), ids, data?.refs ?? []);
    S.kicad = new Set(mine);
    if (!mine.length && S.follow && ids.length) {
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
    hasDraft: () => false,
    pickPart(key) {
      pick(key, { toTree: false });
    },
    refresh,
    kicadSelection,
    focusCanvas: () => canvas.focus?.(),
    detail: () => S.detail,
    destroy() {
      clearTimeout(S.timer);
      S.seq++;
      X.panes.delete(api);
      root.remove?.();
    },
  };
  X.panes.add(api);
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
    onPickPart: (key) => markRow(key), readOnly: true,
  });
  function markRow(key) {
    const row = X.rows.find((r) => r.t === "p" && (r.key ?? r.sid) === key);
    if (!row) return;
    X.collapsed.delete(row.in);
    X.tree.setPicks({ parts: [key] });
    X.tree.focus(key);
  }
  function rowOpen(row, focus) {
    const target = row.t === "h" ? null : handTarget(X.byId, row);
    if (!target) return;
    X.pane.open(target.cid);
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
  $("tab-hand").textContent = open.length ? `${base} ${open.length}` : base;
  $("hand-nosession").hidden = !report;
  $("hand-none").hidden = report || !!X.head;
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
