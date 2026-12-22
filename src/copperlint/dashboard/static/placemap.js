// The placement colour map in the board view: for the one picked part, how the lint key would change if its origin
// moved to each grid point around it. Read only: it never moves anything and cells are not clickable here. The
// numbers come from the daemon (ints, nm); the numbers-to-picture rules are in pure.js. DOM code only.
//
// Response fields read (the daemon's placement-map answer is the engine body in int nm, plus session and draft_hash):
//   state_hash, draft_hash?, ref, pitch_nm, i0, j0, nx, ny (cell (col,row) has centre ((i0+col)*pitch_nm, (j0+row)*pitch_nm)),
//   state[] (0 none, 1 off, 2 predicted, 3 exact), colour[] (0..8; -1 = HARD up), dc[], dm[], ds[], dh[] (ints, row-major),
//   hard_down[] (cell indexes), here (cell index | null), clip, exact[] ([cell, [[rule, ds], ...]]), not_repriced[],
//   pitch_raised_from (nm, optional). A compact `rows` (one char per cell) may replace state and colour.
// Request body: {ref, rot_mdeg?, pitch_nm?, radius_nm?, centre_nm?, exact_cells?, cluster?, actions?, expected_state_hash?}.
import { $, clear, el } from "./dom.js";
import { t } from "./i18n.js";
import { MAP_OPACITY, MAP_PALETTE, MAP_STATE, boxOnPicture, mapCellBox, mapCellFacts, mapCells, mapLegend, mapStale, mapUnavailable, mapValid } from "./pure.js";

const NS = "http://www.w3.org/2000/svg";
const HATCH = "pm-hatch";

const M = {
  deps: null, // {api, sid, hash, partRef, meta, width, height, redraw, toast}
  view: null,
  ref: "",
  busy: false,
  unavailable: false,
  note: "",
  svg: null,
  bar: null,
  job: "", // the running large-map job id
  progress: "",
};

const FULL_CELLS = 4225; // the whole 65 x 65 grid: the daemon runs a request this big as a job
const POLL_MS = 1000;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const svgEl = (tag, attrs = {}) => {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
  return n;
};

/** `deps`: {api(), sid(), hash(), toast(text, bad), redraw()}; functions so the live session can change. */
export function initPlaceMap(deps) {
  M.deps = deps;
}

/** Forget the map (session change, Esc, another part). */
export function clearMap() {
  M.view = null;
  M.ref = "";
  M.note = "";
  M.busy = false;
}

export const mapShown = () => !!M.view;

/** One request: {view} on success, {unavailable: true} for a daemon without the route (404, 501), else {error, text}. */
export async function fetchMap(api, sid, body, { onJob = null, onProgress = null, stop = null } = {}) {
  try {
    let doc = await api.placementMap(sid, body);
    if (doc && typeof doc.job === "string" && !mapValid(doc)) {
      // a large map: the daemon runs it as a job; poll it until it ends
      const id = doc.job;
      onJob?.(id);
      for (;;) {
        await sleep(POLL_MS);
        if (stop?.()) return { cancelled: true, text: "" };
        const j = await api.job(sid, id);
        if (j.status === "done") {
          doc = j.result;
          break;
        }
        if (j.status === "cancelled") return { cancelled: true, text: "" };
        if (j.status === "failed") throw Object.assign(new Error("map job failed"), { code: j.error?.code, status: 500 });
        onProgress?.(j.progress ?? null);
      }
    }
    if (!mapValid(doc)) throw Object.assign(new Error("bad map"), { status: 502 });
    return { view: doc };
  } catch (e) {
    if (mapUnavailable(e?.status)) return { unavailable: true, text: t("map.unavailable", "This daemon cannot make a colour map.") };
    return { error: true, text: e?.code === "locked" ? t("map.locked", "This part is locked, so it has no map.") : t("map.failed", "The colour map could not be made.") };
  }
}

/** Ask the daemon for the map of `ref` in the board view (the board as it is, no draft). */
export async function requestMap(ref, body = {}) {
  const d = M.deps;
  const sid = d?.sid();
  if (!d || !sid || !ref || M.busy) return;
  M.busy = true;
  M.note = "";
  M.progress = "";
  d.redraw();
  const mine = {};
  const r = await fetchMap(d.api(), sid, { ref, ...body }, {
    onJob: (id) => {
      M.job = id;
      mine.id = id;
    },
    onProgress: (p) => {
      M.progress = p ? t("map.progress", "Working out {cells} cells, {s} s so far", { cells: p.cells ?? "", s: p.elapsed_s ?? 0 }) : "";
      d.redraw();
    },
    stop: () => M.job !== mine.id, // cancelled, or another request took over
  });
  if (!r.cancelled || M.job === mine.id || !mine.id) {
    M.view = r.view ?? null;
    M.ref = r.view ? ref : "";
    M.unavailable = !!r.unavailable;
    M.note = r.text ?? "";
    if (r.error) d.toast?.(M.note, true);
  }
  if (M.job === mine.id) M.job = "";
  M.progress = "";
  M.busy = false;
  d.redraw();
}

/** Stop a running large-map job: the daemon drops its answer and the polling loop ends. */
export async function cancelMapJob() {
  const d = M.deps;
  const id = M.job;
  if (!d || !id) return;
  M.job = "";
  M.note = t("map.cancelled", "Map cancelled.");
  try {
    await d.api().cancelJob(d.sid(), id);
  } catch {
    /* the job may have ended already */
  }
}

function ensureLayer() {
  if (M.svg && M.svg.isConnected) return M.svg;
  const stage = $("pic-stage");
  if (!stage) return null;
  M.svg = svgEl("svg", { id: "pic-map", "aria-hidden": "true", focusable: "false" });
  const hits = $("pic-hits");
  stage.insertBefore(M.svg, hits);
  return M.svg;
}

function hatchDefs(patId) {
  const defs = svgEl("defs");
  const pat = svgEl("pattern", { id: patId, width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
  pat.append(svgEl("line", { x1: 0, y1: 0, x2: 0, y2: 6, class: "pm-hatch-line", "stroke-width": 1.5 }));
  defs.append(pat);
  return defs;
}

function tipText(v, c) {
  const f = mapCellFacts(v, c);
  const verdict = c.up ? t("map.tip.hard-up", "raises HARD: Hand would refuse it") : c.down ? t("map.tip.hard-down", "lowers HARD") : c.colour < 4 ? t("map.tip.better", "better") : c.colour > 4 ? t("map.tip.worse", "worse") : t("map.tip.same", "no change");
  const kind = c.state === MAP_STATE.exact ? t("map.tip.exact", "verified") : t("map.tip.predicted", "predicted");
  const lines = [
    `${f.x}, ${f.y} mm: ${verdict} (${kind})`,
    t("map.tip.hard", "HARD {dc}, {dm} mm", { dc: f.dc, dm: f.dm }),
    t("map.tip.soft", "SOFT {ds}, shaping {dh}", { ds: f.ds, dh: f.dh }),
  ];
  if (c.why.length) lines.push(c.why.map((w) => `${w[0]} ${(w[1] / 1e6).toFixed(6)}`).join(", "));
  return lines.join("\n");
}

/**
 * The nodes of a map on a stage `width` pixels wide. `patId` names the hatch pattern (unique in the document).
 * With `onCell(cell, view)` every cell that is not off board is a click target (the Hand tab); without it the
 * layer is only a picture.
 */
export function mapNodes(meta, width, v, { stale = false, patId = HATCH, onCell = null } = {}) {
  const out = [hatchDefs(patId)];
  for (const c of mapCells(v)) {
    if (c.state === MAP_STATE.off) continue;
    const b = boxOnPicture(meta, mapCellBox(v, c.col, c.row), width);
    const exact = c.state === MAP_STATE.exact;
    const attrs = { x: b.left, y: b.top, width: b.width, height: b.height, class: `pm-cell ${exact ? "exact" : "predicted"}${c.here ? " here" : ""}${onCell ? " pick" : ""}` };
    const col = c.down ? MAP_PALETTE[0] : MAP_PALETTE[c.colour];
    let r;
    if (c.state === MAP_STATE.none) r = svgEl("rect", { ...attrs, fill: "none" });
    else if (c.up) r = svgEl("rect", { ...attrs, fill: `url(#${patId})`, opacity: exact ? MAP_OPACITY.hatchExact : MAP_OPACITY.hatchPredicted });
    else if (col) r = svgEl("rect", { ...attrs, fill: col, "fill-opacity": exact ? MAP_OPACITY.exact : MAP_OPACITY.predicted, stroke: exact ? col : "none", "stroke-width": 1 });
    else r = svgEl("rect", { ...attrs, fill: "none" });
    if (!onCell && c.state === MAP_STATE.none) continue;
    if (!onCell && r.getAttribute("fill") === "none" && !c.here) continue;
    const title = svgEl("title");
    title.textContent = tipText(v, c);
    r.append(title);
    if (onCell) {
      r.addEventListener("pointerdown", (e) => e.stopPropagation());
      r.addEventListener("click", (e) => {
        e.stopPropagation();
        onCell(c, v);
      });
    }
    out.push(r);
    if (c.down) {
      const [x, y] = [b.left + b.width / 2, b.top + b.height / 2];
      const s = Math.min(b.width, b.height) / 4;
      out.push(svgEl("path", { d: `M${x - s},${y} L${x - s / 3},${y + s * 0.8} L${x + s},${y - s * 0.8}`, class: "pm-check", fill: "none" }));
    }
  }
  return out;
}

/** The legend lines of a view (shared with the Hand tab). */
export const mapLegendEl = (v, stale) => legend(v, stale);

/** Draw the layer for the stage of `width` x `height` pixels; whole layer fades when the map is stale. */
export function renderMapLayer(meta, width, height) {
  const svg = ensureLayer();
  if (!svg) return;
  clear(svg);
  const v = M.view;
  svg.hidden = !v || !meta || !width;
  if (svg.hidden) return;
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  const stale = mapStale(v, M.deps.hash(), v.draft_hash ?? "");
  svg.setAttribute("class", stale ? "pm-stale" : "");
  svg.setAttribute("opacity", stale ? String(MAP_OPACITY.stale) : "1");
  svg.append(...mapNodes(meta, width, v, { stale }));
}

/** The bar on the picture: the button for the one picked part, and the legend while a map shows. */
export function renderMapBar(partRef) {
  let bar = M.bar;
  if (!bar || !bar.isConnected) {
    bar = el("div", { id: "pic-mapbar" });
    $("pic")?.append(bar);
    M.bar = bar;
  }
  clear(bar);
  const v = M.view;
  if (M.busy && M.job) {
    bar.hidden = false;
    const stop = el("button", { type: "button", class: "pm-go", text: t("map.cancel", "Cancel") });
    stop.addEventListener("click", cancelMapJob);
    bar.append(stop, el("span", { class: "muted", text: M.progress || t("map.working", "Working out the full map...") }));
    return;
  }
  if (v && partRef !== M.ref) clearMap();
  bar.hidden = !partRef && !M.view;
  if (bar.hidden || M.unavailable) {
    bar.hidden = true;
    return;
  }
  const stale = M.view ? mapStale(M.view, M.deps.hash(), M.view.draft_hash ?? "") : false;
  const go = el("button", { type: "button", class: "pm-go", text: M.view ? (stale ? t("map.refresh", "Refresh") : t("map.hide", "Hide map")) : t("map.show", "Where can it go?"), title: t("map.show.title", "Read only: colours the grid around the picked part by how the lint score would change. Nothing moves.") });
  go.disabled = M.busy;
  go.addEventListener("click", () => {
    if (M.view && !stale) {
      clearMap();
      M.deps.redraw();
    } else requestMap(partRef);
  });
  bar.append(go);
  if (!M.view && partRef) {
    const full = el("button", { type: "button", class: "pm-go", text: t("map.full", "Full map"), title: t("map.full.title", "Prices every cell of the grid. It runs in the background and can take about half a minute; Cancel stops it.") });
    full.disabled = M.busy;
    full.addEventListener("click", () => requestMap(partRef, { predict_cells: FULL_CELLS }));
    bar.append(full);
  }
  if (M.note) bar.append(el("span", { class: "muted", text: M.note }));
  if (!M.view) return;
  bar.append(legend(M.view, stale));
}

function legend(v, stale) {
  const L = mapLegend(v);
  const box = el("div", { class: "pm-legend" });
  const sw = el("span", { class: "pm-swatches", role: "img", "aria-label": t("map.legend.aria", "Colour scale from better to worse") });
  sw.append(el("span", { class: "muted", text: t("map.legend.better", "better") }));
  MAP_PALETTE.forEach((c, i) => {
    sw.append(el("i", { class: `pm-sw c${i}${c ? "" : " none"}` }));
  });
  sw.append(el("span", { class: "muted", text: t("map.legend.worse", "worse") }));
  box.append(sw, el("span", { class: "muted", text: t("map.legend.clip", "SOFT change shown up to +-{clip}", { clip: L.clipText }) }));
  box.append(el("span", { class: "muted", text: t("map.legend.counts", "{exact} verified, {predicted} predicted, {hard} raise HARD (hatched), {none} not computed", { exact: L.counts.exact, predicted: L.counts.predicted, hard: L.counts.hard, none: L.counts.none }) }));
  if (L.notRepriced.length) box.append(el("span", { class: "muted", text: t("map.legend.copper", "Copper not re-priced: {ids}", { ids: L.notRepriced.join(", ") }) }));
  if (L.raisedFromMm !== null) box.append(el("span", { class: "muted", text: t("map.legend.pitch", "Grid coarsened from {from} mm to {to} mm to fit the cell cap", { from: L.raisedFromMm, to: L.pitchMm }) }));
  if (stale) box.append(el("span", { class: "pm-stale-note", text: t("map.stale", "The board changed since this map was made.") }));
  return box;
}
