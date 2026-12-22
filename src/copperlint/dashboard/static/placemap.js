// The placement colour map in the board view: for the one picked part, how the lint key would change if its origin
// moved to each grid point around it. Read only: it never moves anything and cells are not clickable here. The
// numbers come from the daemon (ints, nm); the numbers-to-picture rules are in pure.js. DOM code only.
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
};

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

/** Ask the daemon for the map of `ref` (no draft: the board as it is). 404 and 501 mean the daemon has none. */
export async function requestMap(ref, body = {}) {
  const d = M.deps;
  const sid = d?.sid();
  if (!d || !sid || !ref || M.busy) return;
  M.busy = true;
  M.note = "";
  d.redraw();
  try {
    const doc = await d.api().placementMap(sid, { ref, ...body });
    if (!mapValid(doc)) throw Object.assign(new Error("bad map"), { status: 502 });
    M.view = doc;
    M.ref = ref;
    M.unavailable = false;
  } catch (e) {
    if (mapUnavailable(e?.status)) {
      M.unavailable = true;
      M.note = t("map.unavailable", "This daemon cannot make a colour map.");
    } else {
      M.note = e?.code === "locked" ? t("map.locked", "This part is locked, so it has no map.") : t("map.failed", "The colour map could not be made.");
      d.toast?.(M.note, true);
    }
    M.view = null;
  }
  M.busy = false;
  d.redraw();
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

function hatchDefs() {
  const defs = svgEl("defs");
  const pat = svgEl("pattern", { id: HATCH, width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" });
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
  svg.append(hatchDefs());
  for (const c of mapCells(v)) {
    if (c.state < MAP_STATE.predicted) continue;
    const b = boxOnPicture(meta, mapCellBox(v, c.col, c.row), width);
    const exact = c.state === MAP_STATE.exact;
    const attrs = { x: b.left, y: b.top, width: b.width, height: b.height, class: `pm-cell ${exact ? "exact" : "predicted"}${c.here ? " here" : ""}` };
    let r;
    if (c.up) {
      r = svgEl("rect", { ...attrs, fill: `url(#${HATCH})`, opacity: exact ? MAP_OPACITY.hatchExact : MAP_OPACITY.hatchPredicted });
    } else {
      const col = c.down ? MAP_PALETTE[0] : MAP_PALETTE[c.colour];
      if (!col && !c.here) continue; // no change: unfilled
      r = svgEl("rect", col ? { ...attrs, fill: col, "fill-opacity": exact ? MAP_OPACITY.exact : MAP_OPACITY.predicted, stroke: exact ? col : "none", "stroke-width": 1 } : { ...attrs, fill: "none" });
    }
    const title = svgEl("title");
    title.textContent = tipText(v, c);
    r.append(title);
    svg.append(r);
    if (c.down) {
      const [x, y] = [b.left + b.width / 2, b.top + b.height / 2];
      const s = Math.min(b.width, b.height) / 4;
      svg.append(svgEl("path", { d: `M${x - s},${y} L${x - s / 3},${y + s * 0.8} L${x + s},${y - s * 0.8}`, class: "pm-check", fill: "none" }));
    }
  }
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
